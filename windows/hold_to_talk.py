"""Global hold-to-talk for OceanDive.

Polls one virtual key with `GetAsyncKeyState` instead of installing a low-level keyboard hook:
no administrator rights, no injected DLL, and it keeps working while another window has focus.
The key is never consumed, so the same press still reaches whatever app the user is in.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Callable

# name -> (virtual-key code, English label)
KEYS: dict[str, tuple[int, str]] = {
    "rctrl": (0xA3, "Right Ctrl"),
    "ralt": (0xA5, "Right Alt"),
    "f8": (0x77, "F8"),
    "f9": (0x78, "F9"),
    "off": (0, "Off"),
}
DEFAULT_KEY = "rctrl"
_POLL_S = 0.02


def normalize_key(name: str | None) -> str:
    key = str(name or "").strip().lower()
    return key if key in KEYS else DEFAULT_KEY


class HoldToTalk:
    """Calls `on_press` when the key goes down and `on_release` when it comes back up."""

    def __init__(
        self,
        key: str = DEFAULT_KEY,
        *,
        on_press: Callable[[], None] | None = None,
        on_release: Callable[[], None] | None = None,
        poll_s: float = _POLL_S,
    ) -> None:
        self._on_press = on_press
        self._on_release = on_release
        self._poll_s = max(0.005, float(poll_s))
        self._lock = threading.Lock()
        self._key = normalize_key(key)
        self._held = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def key(self) -> str:
        with self._lock:
            return self._key

    @property
    def held(self) -> bool:
        return self._held

    def set_key(self, key: str) -> None:
        with self._lock:
            self._key = normalize_key(key)
            release = self._key == "off" and self._held
            if release:
                self._held = False
        if release and self._on_release is not None:
            self._on_release()

    def start(self) -> None:
        if sys.platform != "win32" or self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="oceandive-ptt", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=0.5)
        if self._held:
            self._held = False
            if self._on_release is not None:
                self._on_release()

    def _is_down(self) -> bool:
        vk = KEYS[self.key][0]
        if not vk:
            return False
        return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)  # type: ignore[attr-defined]

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                down = self._is_down()
            except Exception:
                down = False
            if down != self._held:
                self._held = down
                callback = self._on_press if down else self._on_release
                if callback is not None:
                    try:
                        callback()
                    except Exception:
                        pass
            time.sleep(self._poll_s)
