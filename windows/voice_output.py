"""Local Windows audio feedback for OceanDive: instant wake chime + offline SAPI spoken replies.

Both are non-blocking and never raise:
- `play_chime` uses stdlib `winsound.PlaySound` on a pre-generated WAV (~5-10 ms to start, no TTS warm-up).
- `VoiceOutput` owns one COM apartment thread with a persistent `SAPI.SpVoice` object. The first
  `Speak` warms the engine; later `speak()` calls queue in a few milliseconds and purge stale speech
  so two replies never talk over each other. `stop()` only drops a token into the thread's queue, so
  calling it from the hotkey thread never blocks on cross-apartment COM marshaling.

No network calls, no API keys, no extra Python packages (`comtypes` and `winsound` are local/stdlib).
"""
from __future__ import annotations

import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any

_SOUNDS_DIR = Path(__file__).resolve().parent / "sounds"
WAKE_CHIME_WAV = _SOUNDS_DIR / "wake_chime.wav"

# Keep spoken replies short enough that they never talk over the next user command for long.
MAX_SPOKEN_CHARS = 90
_STOP_TOKEN = "\x00__stop__"


def play_chime(path: str | Path | None = None) -> bool:
    """Play the wake chime asynchronously via `winsound`. Returns True when queued."""
    if sys.platform != "win32":
        return False
    target = Path(path) if path is not None else WAKE_CHIME_WAV
    if not target.is_file():
        return False
    try:
        import winsound

        winsound.PlaySound(
            str(target),
            winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
        )
        return True
    except Exception:
        return False


class VoiceOutput:
    """Speak short assistant replies aloud through Windows SAPI on a dedicated worker thread."""

    def __init__(self, *, volume: int = 100, max_chars: int = MAX_SPOKEN_CHARS) -> None:
        self.volume = max(0, min(100, int(volume)))
        self.max_chars = max(16, int(max_chars))
        self._queue: queue.Queue[str] = queue.Queue(maxsize=8)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._speaking_until = 0.0
        self._closed = False
        self.available: bool | None = None

    @property
    def is_speaking(self) -> bool:
        """True while SAPI is speaking (plus a short 250 ms speaker-echo tail)."""
        return time.monotonic() < self._speaking_until

    def prewarm(self) -> None:
        self._ensure_thread()

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._closed or sys.platform != "win32":
                return
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._worker, name="oceandive-tts", daemon=True)
            self._thread.start()

    def _put_token(self, token: str) -> bool:
        for _ in range(4):
            try:
                self._queue.put_nowait(token)
                return True
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    return False
        return False

    def speak(self, text: str) -> bool:
        """Queue one short utterance. Stale queued replies are replaced by the newest one."""
        clean = " ".join(str(text or "").split()).strip()
        if not clean or self._closed:
            return False
        if len(clean) > self.max_chars:
            clean = clean[: self.max_chars].rstrip("，。、, ") + "…"
        self._ensure_thread()
        with self._lock:
            if self._closed:
                return False
        # Prepend a purge token so whatever is playing right now yields to the new reply promptly.
        # Arm echo guard immediately on the caller thread so mic pauses from t=0 (no queue lag gap).
        self._speaking_until = time.monotonic() + 0.5
        self._put_token(_STOP_TOKEN)
        return self._put_token(clean)

    def stop(self) -> None:
        """Cut off current speech promptly. Safe from any thread (key poller, hook callback)."""
        with self._lock:
            self._speaking_until = 0.0
            if self._closed or self._thread is None:
                return
        self._put_token(_STOP_TOKEN)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._speaking_until = 0.0
        self._put_token(_STOP_TOKEN)

    def _worker(self) -> None:
        if sys.platform != "win32":
            self.available = False
            return
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
        except Exception as exc:
            print(f"[WIN-VOICE] COM init failed: {exc}", flush=True)
            self.available = False
            return
        try:
            voice: Any = comtypes.client.CreateObject("SAPI.SpVoice")
            voice.Volume = self.volume
            try:
                voice.Speak("", 1)  # warm engine once so real replies start in a few ms
            except Exception:
                pass
            self.available = True
            print("[WIN-VOICE] Windows SAPI voice output ready", flush=True)

            # SAPI SpeechRunState: SRSEIsSpeaking = 2; idle/done reports 1 (before start) or 0 (purged).
            _SPEAKING = 2
            utterance_active = False
            seen_busy = False
            started_at = 0.0
            while True:
                try:
                    item = self._queue.get(timeout=0.025)
                except queue.Empty:
                    item = None
                with self._lock:
                    closed = self._closed
                if closed:
                    utterance_active = False
                    seen_busy = False
                    try:
                        voice.Speak("", 3)
                    except Exception:
                        pass
                    break
                now = time.monotonic()
                if item == _STOP_TOKEN:
                    utterance_active = False
                    seen_busy = False
                    try:
                        voice.Speak("", 3)  # SVSFlagsAsync | SVSFPurgeBeforeSpeak
                    except Exception:
                        pass
                    # An internal purge right before the next phrase keeps the pre-armed grace window;
                    # an explicit stop() (nothing queued behind) drops the guard immediately.
                    if self._queue.empty():
                        self._speaking_until = 0.0
                    continue
                if item:
                    utterance_active = True
                    seen_busy = False
                    started_at = now
                    self._speaking_until = max(self._speaking_until, now + 0.5)
                    try:
                        voice.Speak(item, 1)  # SVSFlagsAsync (already purged by the stop token above)
                    except Exception as exc:
                        utterance_active = False
                        self._speaking_until = 0.0
                        print(f"[WIN-VOICE] Speak failed: {exc}", flush=True)

                try:
                    busy = int(voice.Status.RunningState) == _SPEAKING
                except Exception:
                    busy = False
                now = time.monotonic()
                if busy:
                    seen_busy = True
                    self._speaking_until = now + 0.25
                elif utterance_active and seen_busy:
                    # Engine finished this phrase: hold a 300 ms speaker-echo tail.
                    utterance_active = False
                    seen_busy = False
                    self._speaking_until = now + 0.3
                elif utterance_active:
                    # Dispatched, waiting for SAPI RunningState to reach 2 (startup ~10-150 ms).
                    # Cap startup grace at 1.5 s so a stuck engine never mutes the mic forever.
                    if now - started_at > 1.5:
                        utterance_active = False
                        self._speaking_until = now + 0.05
                    else:
                        self._speaking_until = now + 0.15
        except Exception as exc:
            print(f"[WIN-VOICE] voice thread stopped: {exc}", flush=True)
            self.available = False
        finally:
            self._speaking_until = 0.0
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass
