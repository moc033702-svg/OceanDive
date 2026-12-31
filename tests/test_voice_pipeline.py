"""Voice pipeline regressions: pynput hook survival, wake word state machine + ASR fallback,
push-to-talk ordering / tail ownership / echo guard / mic privacy, TTS gating and resampling.

Nothing in this file opens a real microphone, starts OS hooks/listeners, plays sound or touches
the desktop. KWS/ASR/VAD are scripted for unit tests; `sounddevice` is replaced via `sys.modules`
so `_mic_stream_loop` runs its real logic against synthetic PCM blocks.
"""
from __future__ import annotations

import asyncio
import json
import queue
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from skydive_agent.agent.runtime import SkyDiveRuntime
from skydive_agent.api.skydive_session import MEDIA_HEADER, SkydiveAppSession, resample_pcm16
from skydive_agent.audio.vad import _locate_silero_onnx, rms_dbfs
from skydive_agent.config import AgentConfig, AppConfig, VADConfig, WakeWordConfig
from skydive_agent.context.history_store import HistoryStore
from windows import miniskydive_win as win_mod
from windows.miniskydive_win import MiniSkydiveWindowsClient
from windows.user_activity import UserActivity
from windows.voice_output import _STOP_TOKEN, VoiceOutput, play_chime


async def _wait_until(pred, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.01)
    return bool(pred())


# ---------------------------------------------------------------------------------------------
# 1. pynput callback wrapper contract (construct Listeners WITHOUT .start() -> no OS hooks)
# ---------------------------------------------------------------------------------------------
def test_real_pynput_wrapped_callbacks_never_return_false_or_raise_stop_exception():
    pytest.importorskip("pynput")
    from pynput import keyboard as pk, mouse as pm

    act = UserActivity(on_mouse=lambda: None, on_key=lambda: None)
    act.note_mouse(500, 500, False)
    ml = pm.Listener(on_move=act._hook_move, on_click=act._hook_click, on_scroll=act._hook_scroll)
    kl = pk.Listener(on_press=act._hook_press)
    try:
        assert ml.is_alive() is False and kl.is_alive() is False
        calls = [
            lambda: ml.on_move(500, 500, False),
            lambda: ml.on_move(800, 800, False),
            lambda: ml.on_move(801, 801, True),
            lambda: ml.on_click(10, 10, 1, True, False),
            lambda: ml.on_click(10, 10, 1, False, False),
            lambda: ml.on_scroll(10, 10, 0, -1, False),
            lambda: ml.on_scroll(10, 10, 0, -1, True),
            lambda: kl.on_press("ctrl_r", False),
            lambda: kl.on_press("a", True),
            lambda: kl.on_press("a", False),
        ]
        for call in calls:
            assert call() is None
    finally:
        for listener in (ml, kl):
            try:
                listener.stop()
            except Exception:
                pass


# ---------------------------------------------------------------------------------------------
# 2. Bundled Silero VAD model & band-limited resampler
# ---------------------------------------------------------------------------------------------
def test_bundled_silero_onnx_found_without_silero_vad_pip_package(monkeypatch, tmp_path):
    import importlib.util

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    found = _locate_silero_onnx("")
    assert found.name == "silero_vad.onnx" and found.is_file()
    assert found.parent.name == "models" and "skydive_agent" in str(found)
    lic = found.parent / "LICENSE.silero.txt"
    assert lic.is_file() and "MIT License" in lic.read_text(encoding="utf-8")


def test_resample_pcm16_suppresses_aliasing_and_keeps_speech_band():
    t = np.arange(24000, dtype=np.float64) / 24000.0
    tone10k = (np.sin(2 * np.pi * 10000.0 * t) * 20000.0).astype(np.int16).tobytes()
    out16 = np.frombuffer(resample_pcm16(tone10k, 24000, 16000), dtype=np.int16).astype(np.float64)
    t_out = np.arange(len(out16), dtype=np.float64) / 16000.0
    # A 10 kHz tone sampled at 16 kHz folds to 6 kHz (16 - 10 = 6).
    alias6k_amp = 2.0 * abs(np.mean(out16 * np.exp(-2j * np.pi * 6000.0 * t_out))) / 20000.0
    assert alias6k_amp < 0.05, f"10 kHz alias folded into 6 kHz band with relative amplitude {alias6k_amp:.3f}"

    tone1k = (np.sin(2 * np.pi * 1000.0 * t) * 20000.0).astype(np.int16).tobytes()
    out1k = np.frombuffer(resample_pcm16(tone1k, 24000, 16000), dtype=np.int16).astype(np.float64)
    assert abs(len(out1k) - 16000) <= 1
    t16 = np.arange(len(out1k), dtype=np.float64) / 16000.0
    amp1k = 2.0 * abs(np.mean(out1k[160:] * np.exp(-2j * np.pi * 1000.0 * t16[160:]))) / 20000.0
    assert amp1k > 0.90, f"1 kHz speech-band signal attenuated: {amp1k:.3f}"
    assert rms_dbfs(resample_pcm16(b"\x00\x00" * 960, 24000, 16000)) < -80.0


def test_vad_default_energy_floor_allows_quiet_speech():
    assert VADConfig().speech_dbfs <= -45.0


# ---------------------------------------------------------------------------------------------
# Helpers for brain session tests (session-scoped runtime: session.runtime!)
# ---------------------------------------------------------------------------------------------
class _ScriptASR:
    name = "script-asr"

    def __init__(self):
        self.responses: list[str] = []
        self.calls: list[bytes] = []
        self.fallback = "打开记事本"

    async def transcribe(self, pcm: bytes, sr: int):
        self.calls.append(bytes(pcm))
        text = self.responses.pop(0) if self.responses else self.fallback
        await asyncio.sleep(0)
        return SimpleNamespace(text=text, elapsed_ms=12.0)


class _FakeKWS:
    available = True
    error = None
    name = "fake-kws"

    def __init__(self):
        self.events_per_feed: list[list] = []
        self.reset_calls = 0

    def feed(self, pcm16k: bytes, sr: int):
        return self.events_per_feed.pop(0) if self.events_per_feed else []

    def reset(self) -> None:
        self.reset_calls += 1


class _FakeVAD:
    backend_name = "fake"

    def __init__(self):
        self.in_speech = False
        self.current_ms = 0.0
        self.ms_per_feed: list[float] = []
        self.events_per_feed: list[list[SimpleNamespace]] = []
        self.reset_calls = 0

    def feed(self, pcm: bytes):
        events = self.events_per_feed.pop(0) if self.events_per_feed else []
        for ev in events:
            if ev.kind == "speech_start":
                self.in_speech = True
            elif ev.kind == "speech_end":
                self.in_speech = False
        if self.ms_per_feed:
            self.current_ms = self.ms_per_feed.pop(0)
        elif not self.in_speech and events and events[-1].kind == "speech_end":
            self.current_ms = 0.0
        return events

    def reset(self) -> None:
        self.in_speech = False
        self.current_ms = 0.0
        self.events_per_feed.clear()
        self.ms_per_feed.clear()
        self.reset_calls += 1


def _ev(kind: str, dur_ms: float = 100.0, pcm: bytes | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        kind=kind,
        pcm=pcm if pcm is not None else (b"\x11\x00" * int(16 * dur_ms)),
        duration_ms=dur_ms,
        speech_prob=0.95,
    )


def _kws_hit() -> SimpleNamespace:
    return SimpleNamespace(keyword="小助手", offset_s=0.2, elapsed_ms=5.0)


def _make_voice_session(tmp_path, *, hold_s: float = 0.1):
    cfg = AppConfig(
        vad=VADConfig(backend="energy"),
        agent=AgentConfig(dry_run=True, device_target="windows", proactive_screen_watch=False),
        wake=WakeWordConfig(enabled=True, keywords=["小助手"], hold_s=hold_s, window_s=10.0, gate_dbfs=0.0),
    )
    cfg.context.runs_dir = str(tmp_path)
    base_asr = _ScriptASR()
    rt = SkyDiveRuntime(cfg, llm=object(), asr=base_asr, history=HistoryStore(tmp_path, session_id="voice-test"))
    session = SkydiveAppSession(None, rt)
    srt = session.runtime  # session-scoped runtime actually used by handle_binary/handle_json
    asr = _ScriptASR()
    srt.asr = asr  # type: ignore[assignment]
    vad = _FakeVAD()
    srt.vad = vad  # type: ignore[assignment]
    session.live_on = True
    kws = _FakeKWS()
    session._wake = kws  # type: ignore[assignment]
    emitted: list[tuple[str, dict]] = []

    async def emit(etype: str, **kwargs):
        emitted.append((etype, kwargs))

    session.emit = emit  # type: ignore[assignment]
    session._start_task = AsyncMock()  # type: ignore[method-assign]
    return session, srt, asr, kws, vad, emitted


async def _push24(session: SkydiveAppSession, blocks: int = 1, pcm24: bytes | None = None) -> None:
    blob = pcm24 if pcm24 is not None else (b"\x20\x00" * 960)  # 40 ms @ 24 kHz
    seq = getattr(session, "_t_seq", 0)
    for _ in range(blocks):
        seq += 1
        await session.handle_binary(MEDIA_HEADER.pack(2, time.monotonic(), seq) + blob)
    session._t_seq = seq


def _tasks(session) -> list:
    return session._start_task.await_args_list  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------------------------
# 3. Wake state machine: KWS, ASR fallback, window follow-up, negative controls
# ---------------------------------------------------------------------------------------------
def test_wake_only_chimes_and_arms_then_followup_command_needs_no_wake_word(tmp_path):
    async def run():
        session, _rt, asr, kws, vad, emitted = _make_voice_session(tmp_path)
        asr.responses = ["小助手。"]
        kws.events_per_feed = [[_kws_hit()]]
        vad.events_per_feed = [
            [_ev("speech_start", 64.0)],
            [_ev("speech_end", 500.0, b"\x11\x00" * 8000)],
        ]
        await _push24(session, 2)
        assert await _wait_until(lambda: any(e[0] == "wake.detected" for e in emitted))
        await asyncio.sleep(0.05)
        assert _tasks(session) == []
        assert session._wake_armed()

        kws.events_per_feed = [[], []]
        vad.events_per_feed = [
            [_ev("speech_start", 64.0)],
            [_ev("speech_end", 900.0, b"\x11\x00" * 14400)],
        ]
        asr.responses = ["打开记事本。"]
        await _push24(session, 2)
        assert await _wait_until(lambda: len(_tasks(session)) == 1)
        assert _tasks(session)[0].args[0] == "打开记事本。"
        assert _tasks(session)[0].kwargs["source"] == "voice"

    asyncio.run(run())


def test_kws_miss_is_rescued_by_local_asr_wake_verification(tmp_path):
    async def run():
        session, rt, asr, kws, vad, emitted = _make_voice_session(tmp_path)
        soft: list[bool] = []
        rt.set_soft_pause = lambda flag: soft.append(flag)  # type: ignore[method-assign]
        asr.responses = ["小助手，打开记事本。"]
        vad.events_per_feed = [
            [_ev("speech_start", 64.0)],
            [_ev("speech_end", 1200.0, b"\x11\x00" * 19200)],
        ]
        await _push24(session, 2)
        assert _tasks(session) == []  # still in hold grace period
        assert await _wait_until(lambda: len(_tasks(session)) == 1, timeout=2.0)
        assert _tasks(session)[0].args[0] == "打开记事本。"
        assert session._wake_armed()
        assert any(e[0] == "wake.detected" for e in emitted), "ASR-verified wake must also give audible wake feedback"
        assert soft and soft[-1] is False

    asyncio.run(run())


def test_hold_expiry_without_wake_word_does_not_start_task_and_resets_soft_pause(tmp_path):
    async def run():
        session, rt, asr, kws, vad, emitted = _make_voice_session(tmp_path)
        soft: list[bool] = []
        rt.set_soft_pause = lambda flag: soft.append(flag)  # type: ignore[method-assign]
        asr.responses = ["今天天气真不错。"]
        vad.events_per_feed = [
            [_ev("speech_start", 64.0)],
            [_ev("speech_end", 900.0, b"\x11\x00" * 14400)],
        ]
        await _push24(session, 2)
        assert await _wait_until(lambda: len(asr.calls) >= 1 and bool(soft), timeout=2.0)
        await asyncio.sleep(0.1)
        assert _tasks(session) == []
        assert not any(e[0] == "wake.detected" for e in emitted)
        assert not session._wake_armed()
        assert soft and soft[-1] is False

    asyncio.run(run())


def test_held_wake_segment_and_following_command_neither_overwritten_nor_double_executed(tmp_path):
    async def run():
        session, _rt, asr, kws, vad, _emitted = _make_voice_session(tmp_path)
        asr.responses = ["小助手。", "打开记事本。"]
        kws.events_per_feed = [[], [], [_kws_hit()], []]
        vad.events_per_feed = [
            [_ev("speech_start", 64.0)],
            [_ev("speech_end", 500.0, b"\x11\x00" * 8000)],
            [_ev("speech_start", 64.0)],
            [_ev("speech_end", 700.0, b"\x11\x00" * 11200)],
        ]
        await _push24(session, 4)
        assert await _wait_until(lambda: len(_tasks(session)) == 1, timeout=2.0)
        await asyncio.sleep(0.25)
        assert len(asr.calls) == 2, f"both segments must be transcribed once, got {len(asr.calls)}"
        assert len(_tasks(session)) == 1, f"expected one task, got {_tasks(session)}"
        assert _tasks(session)[0].args[0] == "打开记事本。"

    asyncio.run(run())


def test_mid_sentence_keyword_mention_does_not_execute_but_arms_followup(tmp_path):
    async def run():
        session, _rt, asr, kws, vad, _emitted = _make_voice_session(tmp_path)
        asr.responses = ["帮我搜索小助手这个词。"]
        kws.events_per_feed = [[], [_kws_hit()]]
        vad.events_per_feed = [
            [_ev("speech_start", 64.0)],
            [],
            [_ev("speech_end", 2000.0)],
        ]
        vad.ms_per_feed = [1200.0, 1200.0, 0.0]  # KWS fired 1200 ms into speech (mid-sentence)
        await _push24(session, 3)
        assert await _wait_until(lambda: len(asr.calls) >= 1)
        await asyncio.sleep(0.1)
        assert session._wake_kws_early is False
        assert _tasks(session) == [], f"mid-sentence mention must not start a task: {_tasks(session)}"
        assert session._wake_armed()

        asr.responses = ["打开记事本"]
        vad.ms_per_feed = [64.0, 0.0]
        vad.events_per_feed = [
            [_ev("speech_start", 64.0)],
            [_ev("speech_end", 600.0)],
        ]
        await _push24(session, 2)
        assert await _wait_until(lambda: len(_tasks(session)) == 1)
        assert _tasks(session)[0].args[0] == "打开记事本"

    asyncio.run(run())


def test_slow_spoken_leading_wake_word_still_executes_even_if_kws_fires_late(tmp_path):
    async def run():
        session, _rt, asr, kws, vad, _emitted = _make_voice_session(tmp_path)
        asr.responses = ["小助手打开记事本"]
        vad.events_per_feed = [
            [_ev("speech_start", 64.0)],
            [],
            [_ev("speech_end", 1800.0)],
        ]
        vad.ms_per_feed = [64.0, 1150.0, 0.0]
        kws.events_per_feed = [[], [_kws_hit()]]
        await _push24(session, 3)
        assert await _wait_until(lambda: len(_tasks(session)) == 1)
        assert _tasks(session)[0].args[0] == "打开记事本"

    asyncio.run(run())


def test_early_kws_hit_with_asr_dropping_wake_prefix_still_executes(tmp_path):
    async def run():
        session, _rt, asr, kws, vad, _emitted = _make_voice_session(tmp_path)
        asr.responses = ["打开记事本"]
        vad.events_per_feed = [
            [_ev("speech_start", 64.0)],
            [],
            [_ev("speech_end", 1200.0)],
        ]
        vad.ms_per_feed = [64.0, 350.0, 0.0]  # KWS fired 350 ms into speech (leading)
        kws.events_per_feed = [[], [_kws_hit()]]
        await _push24(session, 3)
        assert await _wait_until(lambda: len(_tasks(session)) == 1)
        assert _tasks(session)[0].args[0] == "打开记事本"

    asyncio.run(run())


def test_strip_wake_keyword_is_prefix_only_and_handles_repeats(tmp_path):
    session, _rt, *_ = _make_voice_session(tmp_path)
    assert session._strip_wake_keyword("搜索小助手这个词") == "搜索小助手这个词"
    assert session._strip_wake_keyword("小助手小助手，打开记事本") == "打开记事本"
    assert session._strip_wake_keyword(" 小助手！帮我开灯") == "帮我开灯"
    assert session._has_leading_wake("小助手") is True
    assert session._has_leading_wake("帮我找小助手") is False


def test_partial_early_action_ignores_gibberish_latin_but_runs_plausible_phrase(tmp_path):
    async def run():
        session, rt, asr, _kws, vad, _emitted = _make_voice_session(tmp_path)
        vad.in_speech = True
        rt.submit_partial_speech = AsyncMock(return_value={"status": "early_acted"})  # type: ignore[method-assign]
        session._resolved_target = lambda: "windows"  # type: ignore[method-assign]

        asr.responses = ["Dauck."]
        session._spawn_partial_asr_job(b"\x01\x00" * 2000, session._utterance_gen)
        assert await _wait_until(lambda: session._partial_asr_task is not None and session._partial_asr_task.done())
        await asyncio.sleep(0.03)
        rt.submit_partial_speech.assert_not_awaited()

        session._last_partial_text = ""
        asr.responses = ["Open the browser now"]
        session._spawn_partial_asr_job(b"\x01\x00" * 2000, session._utterance_gen)
        assert await _wait_until(lambda: rt.submit_partial_speech.await_count >= 1)
        assert rt.submit_partial_speech.await_count == 1

    asyncio.run(run())


# ---------------------------------------------------------------------------------------------
# 4. PTT isolation from takeover / Esc / Live toggles
# ---------------------------------------------------------------------------------------------
def test_mouse_takeover_nack_stops_agent_but_never_kills_held_or_inflight_ptt(tmp_path):
    async def run():
        session, rt, asr, _kws, _vad, _emitted = _make_voice_session(tmp_path)
        rt._state = "running"
        rt.stop_current = AsyncMock()  # type: ignore[method-assign]
        await session.handle_json(json.dumps({"type": "input.audio.begin", "data": {}}))
        assert session._ptt_active
        await session.handle_binary(MEDIA_HEADER.pack(2, 0.1, 1) + b"\x30\x00" * 4800)

        await session.handle_json(json.dumps({"type": "computer.input.nack", "data": {"scope": "user_takeover"}}))
        assert session._ptt_active, "user_takeover must not cancel a press the user is still holding"
        assert len(session._ptt_audio) > 0
        rt.stop_current.assert_awaited()

        asr.responses = ["帮我把窗口关掉"]
        await session.handle_json(json.dumps({"type": "input.audio.end", "data": {}}))
        await session.handle_json(json.dumps({"type": "computer.input.nack", "data": {"scope": "user_takeover"}}))
        assert await _wait_until(lambda: len(_tasks(session)) == 1)
        assert _tasks(session)[0].args[0] == "帮我把窗口关掉"

    asyncio.run(run())


def test_stop_button_nack_still_cancels_active_press_and_pauses_watch(tmp_path):
    async def run():
        session, rt, *_ = _make_voice_session(tmp_path)
        rt.stop_current = AsyncMock()  # type: ignore[method-assign]
        await session.handle_json(json.dumps({"type": "input.audio.begin", "data": {}}))
        await session.handle_json(json.dumps({"type": "computer.input.nack", "data": {"scope": "user"}}))
        assert not session._ptt_active
        assert session._watch_paused_by_escape is True  # screen watch must not resurrect a stopped task

    asyncio.run(run())


def test_single_physical_esc_while_idle_never_eats_speech_or_disarms_wake(tmp_path):
    async def run():
        session, _rt, *_ = _make_voice_session(tmp_path)
        session._wake_armed_until = time.monotonic() + 10.0
        gen_before = session._speech_cancel_gen
        session._on_global_esc(False)
        await asyncio.sleep(0.05)
        assert session._speech_cancel_gen == gen_before
        assert session._wake_armed(), "single Esc while idle must not disarm wake word"

        session._on_global_esc(True)
        assert await _wait_until(lambda: not session.live_on)
        assert not session._wake_armed()

    asyncio.run(run())


# ---------------------------------------------------------------------------------------------
# 5. Client voice event handling, TTS gating, VoiceOutput queue contract (no real sound)
# ---------------------------------------------------------------------------------------------
class _FakeVoiceOut:
    def __init__(self, speaking: bool = False):
        self.spoken: list[str] = []
        self.stops = 0
        self.is_speaking = speaking

    def speak(self, text: str) -> bool:
        self.spoken.append(text)
        return True

    def stop(self) -> None:
        self.stops += 1
        self.is_speaking = False


def _client_shell() -> MiniSkydiveWindowsClient:
    c = MiniSkydiveWindowsClient.__new__(MiniSkydiveWindowsClient)
    c._ptt_lock = threading.Lock()
    c._ptt_held = False
    c._ptt_gen = 1
    c._ptt_sent_begin = False
    c._ptt_sent_end = False
    c._ptt_begin_queued = False
    c._ptt_begin_queued_gen = -1
    c._ptt_end_posted = False
    c._ptt_no_signal_warned = False
    c._ptt_started_at = 0.0
    c._ptt_key = "rctrl"
    c._user_stopped = False
    c._user_stopped_task = None
    c._current_task_key = None
    c._task_running = False
    c._burst_until = 0.0
    c._confirm = None
    c._confirm_deadline = 0.0
    c._confirm_answered_at = 0.0
    c._confirm_answered_via = "keyboard"
    c._user_activity = None
    c.stop_flag = threading.Event()
    c.ui_queue = queue.Queue()
    c.ui_language_pref = "zh-CN"
    c.tts_enabled = True
    c.live_on = True
    c._voice_out = _FakeVoiceOut()
    c._mic_wake_event = None
    c._mic_level = 0.0
    c._mic_last_audio_at = 0.0
    c._mic_error_shown_at = 0.0
    c._live_partial_text = ""
    c.net_loop = None
    c.out_queue = None
    c._mic_resolved = (None, "FakeMic")
    c.mic_device_spec = ""
    return c


def test_client_partial_transcript_does_not_clobber_reply_and_final_does():
    c = _client_shell()
    assert c._handle_voice_event("live.transcript", {"text": "打", "final": False}) is True
    assert c.ui_queue.empty()
    assert c._live_partial_text == "打"
    c._handle_voice_event("live.transcript", {"text": "打开记事本", "final": True})
    assert c.ui_queue.get_nowait() == ("say", "🎙 打开记事本")
    assert c._live_partial_text == ""


def test_client_say_speaks_only_when_speak_flag_and_tts_enabled():
    c = _client_shell()
    c._handle_voice_event("say", {"text": "已打开记事本", "speak": True})
    assert c._voice_out.spoken == ["已打开记事本"]
    c.tts_enabled = False
    c._handle_voice_event("say", {"text": "第二条", "speak": True})
    assert c._voice_out.spoken == ["已打开记事本"]
    c.tts_enabled = True
    c._handle_voice_event("say", {"text": "请确认", "speak": True, "confirm": True})
    assert c._voice_out.spoken == ["已打开记事本"]


def test_client_wake_event_plays_chime_and_sets_armed_status(monkeypatch):
    chimes: list[int] = []
    monkeypatch.setattr(win_mod, "play_chime", lambda *a, **k: chimes.append(1) or True)
    c = _client_shell()
    c._handle_voice_event("wake.detected", {"keyword": "小助手"})
    kind, payload = c.ui_queue.get_nowait()
    assert kind == "wake_hit" and payload == "小助手"
    c._apply_wake_hit(payload)
    assert len(chimes) == 1, "wake must produce an audible chime"
    items = [c.ui_queue.get_nowait() for _ in range(2)]
    assert items[0][0] == "say" and "15" in items[0][1]
    assert items[1] == ("status", ("Listening", "已唤醒"))


def test_ptt_press_and_user_takeover_stop_tts_playback():
    c = _client_shell()
    c.net_loop = None
    c.out_queue = None
    c._ptt_gen = 1
    c._on_ptt_press()
    assert c._voice_out.stops >= 1
    vo_stops_before = c._voice_out.stops
    c._ptt_held = False
    c._task_running = True
    c._user_stopped = False
    c._post_net = lambda *a, **k: True  # type: ignore[method-assign]
    c._user_took_over("mouse")
    assert c._voice_out.stops == vo_stops_before + 1


def test_voice_output_queue_orders_purge_before_speech_and_stop_never_blocks():
    vo = VoiceOutput(max_chars=20)
    vo._ensure_thread = lambda: None  # type: ignore[method-assign]  # no COM thread, no sound
    vo._thread = SimpleNamespace()  # pretend worker exists so stop() enqueues purge token
    assert vo.speak("你好") is True
    assert vo.is_speaking is True, "speak() must arm echo guard synchronously before returning"
    t1 = vo._queue.get_nowait()
    t2 = vo._queue.get_nowait()
    assert t1 == _STOP_TOKEN and t2 == "你好"
    assert vo.speak("x" * 50) is True
    vo._queue.get_nowait()
    long_item = vo._queue.get_nowait()
    assert long_item.startswith("x" * 20) and long_item.endswith("…") and len(long_item) == 21
    vo._speaking_until = time.monotonic() + 5.0
    vo.stop()
    assert vo._speaking_until == 0.0 and vo.is_speaking is False
    assert vo._queue.get_nowait() == _STOP_TOKEN
    assert play_chime(path=r"Z:\nonexistent\missing.wav") is False


# ---------------------------------------------------------------------------------------------
# 6. Real `_mic_stream_loop` driven by fake `sounddevice` (no hardware, no real mic)
# ---------------------------------------------------------------------------------------------
class _FakeStream:
    instances: list["_FakeStream"] = []

    def __init__(self, *, samplerate, blocksize, device, channels, dtype, callback):
        self.callback = callback
        self.samplerate = samplerate
        self.blocksize = blocksize
        self.exited = False
        _FakeStream.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.exited = True
        return False


def _install_fake_sounddevice(monkeypatch) -> None:
    _FakeStream.instances = []

    def query_devices(*args, **kwargs):
        if not args and "kind" not in kwargs:
            return [{"name": "FakeMic", "max_input_channels": 1, "default_samplerate": 24000}]
        return {"name": "FakeMic", "max_input_channels": 1, "default_samplerate": 24000}

    fake_sd = SimpleNamespace(RawInputStream=_FakeStream, query_devices=query_devices)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)


def _block_of(value: int) -> bytes:
    return int(value).to_bytes(2, "little", signed=True) * 960  # 40 ms at 24 kHz


async def _drain_out_until_end(out_queue: asyncio.Queue, timeout: float = 2.0) -> list:
    items = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            item = await asyncio.wait_for(out_queue.get(), timeout=max(0.01, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            break
        items.append(item)
        if item[0] == "json" and item[1].get("type") == "input.audio.end":
            break
    return items


def _received_pcm_blocks(items: list) -> list[int]:
    out: list[int] = []
    for kind, payload in items:
        if kind == "bytes":
            arr = np.frombuffer(payload[MEDIA_HEADER.size :], dtype=np.int16)
            for i in range(0, len(arr) - 959, 960):
                chunk = arr[i : i + 960]
                out.append(int(round(float(np.mean(chunk)))))
    return out


def test_mic_loop_with_live_off_opens_on_press_delivers_tail_and_closes_mic_after(monkeypatch):
    _install_fake_sounddevice(monkeypatch)

    async def run():
        c = _client_shell()
        c.live_on = False
        loop = asyncio.get_running_loop()
        out_queue: asyncio.Queue = asyncio.Queue()
        c.net_loop = loop
        c.out_queue = out_queue
        c._mic_wake_event = asyncio.Event()

        task = asyncio.create_task(c._mic_stream_loop(out_queue, loop, time.monotonic()))
        try:
            # Privacy contract: microphone stays closed while Live is paused and key is up.
            await asyncio.sleep(0.12)
            assert _FakeStream.instances == [], "mic must stay closed while Live is paused and key is not held"

            c._on_ptt_press()
            assert await _wait_until(lambda: len(_FakeStream.instances) == 1)
            stream = _FakeStream.instances[0]
            cb = stream.callback
            await asyncio.sleep(0.02)
            for _ in range(4):
                cb(_block_of(2222), 960, None, None)
                await asyncio.sleep(0.005)

            c._on_ptt_release()
            await asyncio.sleep(0.02)  # inside close_press's 80 ms tail window
            for _ in range(2):
                cb(_block_of(3333), 960, None, None)
                await asyncio.sleep(0.005)

            items = await _drain_out_until_end(out_queue, timeout=2.0)
            types = [p.get("type") for k, p in items if k == "json"]
            assert types == ["input.audio.begin", "input.audio.end"], f"wire JSON order wrong: {types}"
            assert items[0][0] == "json" and items[0][1]["type"] == "input.audio.begin"
            assert items[-1][0] == "json" and items[-1][1]["type"] == "input.audio.end"

            blocks_received = _received_pcm_blocks(items)
            assert blocks_received == [2222] * 4 + [3333] * 2, (
                f"press body + 80 ms tail must all arrive once in order, got {blocks_received}"
            )
            assert await _wait_until(lambda: stream.exited, timeout=2.0), "mic must be released after press when Live is off"

            c.stop_flag.set()
            await asyncio.wait_for(task, timeout=2.0)
        finally:
            c.stop_flag.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_mic_loop_echo_guard_blocks_live_tts_audio_but_allows_ptt_barge_in(monkeypatch):
    _install_fake_sounddevice(monkeypatch)

    async def run():
        c = _client_shell()
        c.live_on = True
        loop = asyncio.get_running_loop()
        out_queue: asyncio.Queue = asyncio.Queue()
        c.net_loop = loop
        c.out_queue = out_queue
        c._mic_wake_event = asyncio.Event()
        c._voice_out = _FakeVoiceOut(speaking=True)

        task = asyncio.create_task(c._mic_stream_loop(out_queue, loop, time.monotonic()))
        try:
            assert await _wait_until(lambda: len(_FakeStream.instances) == 1)
            stream = _FakeStream.instances[0]
            cb = stream.callback

            for _ in range(5):
                cb(_block_of(4444), 960, None, None)
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            assert out_queue.empty(), "speaker echo from our own TTS must not reach Live VAD"

            c._on_ptt_press()
            for _ in range(3):
                cb(_block_of(5555), 960, None, None)
                await asyncio.sleep(0.01)
            c._on_ptt_release()
            items = await _drain_out_until_end(out_queue, timeout=2.0)
            types = [p.get("type") for k, p in items if k == "json"]
            assert types == ["input.audio.begin", "input.audio.end"]
            blocks_received = _received_pcm_blocks(items)
            assert blocks_received and all(v == 5555 for v in blocks_received), (
                f"barge-in press audio blocked or mixed with echo: {blocks_received}"
            )
            assert not stream.exited, "Live mic stays open across presses while Live is on"

            c.stop_flag.set()
            await asyncio.wait_for(task, timeout=2.0)
        finally:
            c.stop_flag.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_ui_i18n_voice_keys_have_locale_parity():
    from windows.ui_i18n import STRINGS

    zh_key = "zh-CN" if "zh-CN" in STRINGS else next(k for k in STRINGS if k.startswith("zh"))
    en_key = "en-US" if "en-US" in STRINGS else next(k for k in STRINGS if k.startswith("en"))
    zh = STRINGS[zh_key]
    en = STRINGS[en_key]
    assert set(en.keys()) == set(zh.keys())
    for key in ("st_armed", "msg_wake_listening", "sw_tts"):
        assert key in zh and zh[key] and en[key]


def test_ptt_short_filler_word_command_is_not_dropped_by_live_filler_filter(tmp_path):
    async def run():
        session, _rt, asr, _kws, _vad, _emitted = _make_voice_session(tmp_path)
        asr.responses = ["yes"]
        await session.handle_json(json.dumps({"type": "input.audio.begin", "data": {}}))
        await session.handle_binary(MEDIA_HEADER.pack(2, 0.1, 1) + b"\x30\x00" * 4800)
        await session.handle_json(json.dumps({"type": "input.audio.end", "data": {}}))
        assert await _wait_until(lambda: len(_tasks(session)) == 1)
        assert _tasks(session)[0].args[0] == "yes"

    asyncio.run(run())


def test_late_begin_enqueue_from_replaced_press_cannot_mark_new_press_ready():
    c = _client_shell()
    c._ptt_held = True
    c._ptt_gen = 10
    scheduled: list = []
    c.net_loop = SimpleNamespace(is_closed=lambda: False, call_soon_threadsafe=lambda fn, *a: scheduled.append(fn))
    out_q = SimpleNamespace(items=[], put_nowait=lambda item: out_q.items.append(item))
    c.out_queue = out_q

    assert c._post_ptt_begin(10) is True
    # Before the loop runs `fn`, a newer press replaces this one (gen 11):
    c._ptt_gen = 11
    c._ptt_begin_queued_gen = -1
    scheduled.pop(0)()  # run old press's _enqueue callback late

    assert c._ptt_begin_queued_gen != 10, "stale press's begin must not mark readiness for gen 10"
    assert c._ptt_begin_queued_gen != 11, "stale press's begin must never mark gen 11 as ready"
    assert c._ptt_begin_queued is False

    # A current, still-held press's enqueue DOES mark readiness:
    c._ptt_gen = 12
    c._ptt_begin_queued = False
    scheduled.clear()
    assert c._post_ptt_begin(12) is True
    scheduled.pop(0)()
    assert c._ptt_begin_queued_gen == 12 and c._ptt_begin_queued is True


def test_hold_expiry_releases_soft_pause_when_live_turned_off_while_holding(tmp_path):
    async def run():
        session, rt, asr, _kws, vad, _emitted = _make_voice_session(tmp_path, hold_s=0.12)
        soft: list[bool] = [True]  # pretend runtime was soft-paused before hold expired
        rt.set_soft_pause = lambda flag: soft.append(flag)  # type: ignore[method-assign]
        vad.events_per_feed = [
            [_ev("speech_start", 64.0)],
            [_ev("speech_end", 900.0, b"\x11\x00" * 14400)],
        ]
        await _push24(session, 2)
        assert session._wake_held_pcm is not None
        session.live_on = False  # Live turns off before hold_s elapses -> _expire early-returns
        await asyncio.sleep(0.35)
        assert soft[-1] is False, f"hold expiry must release soft_pause even when Live is off, got {soft}"
        assert asr.calls == [], "Live-off hold expiry must not transcribe stale audio"

    asyncio.run(run())


# ---------------------------------------------------------------------------------------------
# 8. Real `VoiceOutput._worker` loop against a scripted SAPI (never touches real COM or sound)
# ---------------------------------------------------------------------------------------------
def _install_scripted_sapi(monkeypatch, *, start_latency: float = 0.06):
    import types

    voices: list["_ScriptedSpVoice"] = []

    class _ScriptedSpVoice:
        def __init__(self) -> None:
            self.Volume = 100
            self.calls: list[tuple[str, int]] = []
            self._lock = threading.Lock()
            self._started_at: float | None = None
            self._duration = 0.0
            self._purged_at = time.monotonic()
            outer = self

            class _Status:
                @property
                def RunningState(inner_self) -> int:
                    with outer._lock:
                        now = time.monotonic()
                        if outer._started_at is not None:
                            el = now - outer._started_at
                            if el < start_latency:
                                return 0
                            if el < start_latency + outer._duration:
                                return 2  # SRSEIsSpeaking
                            outer._started_at = None
                            return 1  # SRSEDone
                        return 1

            self.Status = _Status()

        def Speak(self, text: str, flags: int) -> int:
            with self._lock:
                self.calls.append((str(text), int(flags)))
                if flags & 2:  # SVSFPurgeBeforeSpeak
                    self._started_at = None
                    self._purged_at = time.monotonic()
                if text:
                    self._started_at = time.monotonic()
                    self._duration = self.next_duration
            return 0

        next_duration = 0.4

    def create_object(name: str):
        assert name == "SAPI.SpVoice"
        v = _ScriptedSpVoice()
        voices.append(v)
        return v

    com_pkg = types.ModuleType("comtypes")
    com_pkg.__path__ = []  # type: ignore[attr-defined]
    com_pkg.CoInitialize = lambda: 1  # type: ignore[attr-defined]
    com_pkg.CoUninitialize = lambda: None  # type: ignore[attr-defined]
    client_mod = types.ModuleType("comtypes.client")
    client_mod.CreateObject = create_object  # type: ignore[attr-defined]
    com_pkg.client = client_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "comtypes", com_pkg)
    monkeypatch.setitem(sys.modules, "comtypes.client", client_mod)
    return voices


def _sample_is_speaking(vo: VoiceOutput, duration_s: float, step: float = 0.005) -> list[tuple[float, bool]]:
    t0 = time.monotonic()
    out: list[tuple[float, bool]] = []
    while time.monotonic() - t0 < duration_s:
        out.append((time.monotonic() - t0, vo.is_speaking))
        time.sleep(step)
    return out


def test_voice_output_worker_idle_not_speaking_and_speech_guard_continuous_with_tail(monkeypatch):
    voices = _install_scripted_sapi(monkeypatch, start_latency=0.06)
    vo = VoiceOutput(volume=50)
    try:
        vo.prewarm()
        deadline = time.monotonic() + 2.0
        while vo.available is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert vo.available is True and len(voices) == 1
        time.sleep(0.12)
        # Idle RunningState is 1 (SRSEDone): echo guard must be OFF at idle.
        assert vo.is_speaking is False

        voices[0].next_duration = 0.4
        assert vo.speak("打开记事本") is True
        samples = _sample_is_speaking(vo, 1.1)
        # Synthesis end is at 0.06 + 0.40 = 0.46 s; tail must cover up to >= 0.46 + 0.20.
        upto_end = [v for t, v in samples if t <= 0.46 + 0.2]
        assert all(v for v in upto_end), "echo guard dropped during active speech or startup grace"
        # Tail must finish cleanly (between ~0.46+0.2 and 0.46+0.45) and never bounce back on.
        after = [t for t, v in samples if not v and t > 0.5]
        assert after, "is_speaking never cleared after speech finished"
        first_false = after[0]
        assert 0.46 + 0.15 <= first_false <= 0.46 + 0.45, f"unexpected tail length: {first_false:.3f}s"
        assert all(not v for t, v in samples if t >= first_false), "is_speaking bounced back after ending"
    finally:
        vo.close()
        time.sleep(0.05)


def test_voice_output_worker_replacement_has_no_gap_and_stop_cuts_echo_guard_immediately(monkeypatch):
    voices = _install_scripted_sapi(monkeypatch, start_latency=0.06)
    vo = VoiceOutput()
    try:
        vo.prewarm()
        deadline = time.monotonic() + 2.0
        while vo.available is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert vo.available is True

        voices[0].next_duration = 1.2
        vo.speak("第一句很长还没说完")
        time.sleep(0.25)
        assert vo.is_speaking is True
        t_switch = time.monotonic()
        voices[0].next_duration = 0.5
        vo.speak("第二句短回复")
        samples = _sample_is_speaking(vo, 1.1)
        rel = [(t + (t_switch - t_switch), v) for t, v in samples]
        # Second phrase ends ~0.06+0.5=0.56s after switch; guard must stay True through 0.56+0.2.
        assert all(v for t, v in rel if t <= 0.56 + 0.2), "A->B replacement created an echo-guard gap"
        assert any(not v for t, v in rel if t > 0.56 + 0.2), "guard stayed stuck True forever after B ended"

        # Now stop() mid-speech must release mic immediately and purge SAPI with flag 3.
        voices[0].next_duration = 1.5
        vo.speak("这句话要测试说到一半按停止键")
        time.sleep(0.2)
        assert vo.is_speaking is True
        before_calls = len(voices[0].calls)
        vo.stop()
        assert vo.is_speaking is False
        time.sleep(0.35)  # older utterance would still be mid-speech here
        assert vo.is_speaking is False
        new_calls = voices[0].calls[before_calls:]
        assert ("", 3) in new_calls, f"stop() did not issue SAPI purge flag 3: {new_calls}"
        assert all(txt == "" for txt, _ in new_calls), "worker spoke a stale utterance after stop()"
    finally:
        vo.close()
        time.sleep(0.05)


def test_live_on_choice_persists_across_restarts_and_first_zip_launch_stays_paused(tmp_path, monkeypatch):
    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(win_mod, "_win_settings_path", lambda: settings_file)

    def make_client_from_saved() -> MiniSkydiveWindowsClient:
        saved = win_mod._load_saved_win_settings()
        c = _client_shell()
        c._live_on_user_set = "live_on" in saved
        c.live_on = bool(saved.get("live_on", True))
        c._persisted_live_on = c.live_on if c._live_on_user_set else None
        c._rich_ui = True
        c.task_active = False
        c._save_settings_fn = win_mod._save_win_settings
        c._redraw_rich_bar = lambda: None  # type: ignore[method-assign]
        c._wake_live_event = lambda: None  # type: ignore[method-assign]
        posted: list = []
        c._post_net = lambda kind, payload=None: posted.append((kind, payload)) or True  # type: ignore[method-assign]
        c._posted = posted  # type: ignore[attr-defined]
        return c

    # First launch from release zip (`launch.args` -> --start-paused) and never touched Mic:
    c1 = make_client_from_saved()
    c1._apply_start_paused_override(True)
    assert c1.live_on is False
    assert not settings_file.exists(), "merely applying default paused must not record a fake user choice"

    # Server confirms live.state(off); then user clicks Mic ON once:
    c1._remember_live_on(False)
    assert win_mod._load_saved_win_settings().get("live_on") is False
    c1._toggle_mic()
    assert c1.live_on is True and win_mod._load_saved_win_settings().get("live_on") is True

    # Second launch with `--start-paused` still present in launch.args: remembered opt-in wins.
    c2 = make_client_from_saved()
    c2._apply_start_paused_override(True)
    assert c2.live_on is True, "user's explicit Mic ON choice must survive restart and --start-paused"

    # User turns Mic OFF -> remembered OFF across restarts (and non-start-paused source launch).
    c2._toggle_mic()
    assert c2.live_on is False and win_mod._load_saved_win_settings().get("live_on") is False
    c3 = make_client_from_saved()
    c3._apply_start_paused_override(True)
    assert c3.live_on is False
    c4 = make_client_from_saved()
    c4._apply_start_paused_override(False)
    assert c4.live_on is False


def test_silero_vad_preroll_preserves_initial_consonants_before_start_threshold():
    from skydive_agent.audio.vad import SileroVAD

    cfg = VADConfig(sample_rate=16000, start_ms=90.0, speech_dbfs=-50.0, streaming_partial=False)
    vad = SileroVAD(cfg, prob_fn=lambda w: 0.95 if int.from_bytes(w[:2], "little", signed=True) > 1000 else 0.0)
    # Feed 480 ms of unvoiced frames then voiced frames (512-sample / 32 ms Silero windows).
    quiet = (np.ones(512, dtype=np.int16) * 50).tobytes()
    loud = (np.ones(512, dtype=np.int16) * 9000).tobytes()
    events = []
    for _ in range(15):
        events.extend(vad.feed(quiet))
    for _ in range(4):
        events.extend(vad.feed(loud))
    starts = [e for e in events if e.kind == "speech_start"]
    assert len(starts) == 1
    # speech_start carries pre-roll + start_ms voiced context: >= 250 ms of word-initial protection.
    assert starts[0].duration_ms >= 250.0, f"pre-roll too short: {starts[0].duration_ms:.1f} ms"
    # Before speech_start (32ms windows, start_ms=90 -> 3 voiced windows = 96ms), ~6.5+ windows are pre-roll.
    assert len(starts[0].pcm) > int(16000 * 2 * 0.24)


# ---------------------------------------------------------------------------------------------
# 9. Qwen round-2 verified fixes: wake-arm race, late-KWS held mention, gen guards, non-blocking
#    command execution, restart-safe activity hooks, instant spoken replies, off-loop UIA probes.
# ---------------------------------------------------------------------------------------------
class _DelayScriptASR(_ScriptASR):
    def __init__(self, delays: list[float]):
        super().__init__()
        self._delays = list(delays)

    async def transcribe(self, pcm: bytes, sr: int):
        self.calls.append(bytes(pcm))
        text = self.responses.pop(0) if self.responses else self.fallback
        d = self._delays.pop(0) if self._delays else 0.0
        await asyncio.sleep(d)
        return SimpleNamespace(text=text, elapsed_ms=d * 1000.0)


def test_kws_miss_natural_pause_command_runs_when_arm_lands_mid_utterance(tmp_path):
    async def scenario():
        session, srt, _asr, kws, vad, emitted = _make_voice_session(tmp_path, hold_s=0.15)
        slow_asr = _DelayScriptASR([0.15])
        slow_asr.responses = ["小助手。"]
        slow_asr.fallback = "打开记事本"
        srt.asr = slow_asr  # type: ignore[assignment]

        # Segment 1: "小助手" with KWS miss -> speech_end holds for verification.
        vad.events_per_feed.append([_ev("speech_start", 40.0)])
        await _push24(session, 1)
        vad.events_per_feed.append([_ev("speech_end", 650.0)])
        await _push24(session, 1)
        assert session._wake_held_pcm is not None

        # User pauses ~0.2s then starts command BEFORE the held-segment ASR verify returns (0.15s delay).
        await asyncio.sleep(0.05)
        vad.events_per_feed.append([_ev("speech_start", 40.0)])
        await _push24(session, 1)
        assert session._utterance_armed is False, "window must not be armed yet at segment-2 speech_start"
        # While user is speaking command 2, verify ASR finishes and arms the window mid-utterance.
        await asyncio.sleep(0.22)
        assert session._wake_armed() is True
        assert session._utterance_armed is True, "arm landing during speech must latch current utterance armed"
        assert any(t == "wake.detected" for t, _ in emitted), "user must get chime confirmation of wake"

        # Segment 2 ends: must execute as follow-up command (not get dropped as an unaddressed wake verify).
        vad.events_per_feed.append([_ev("speech_end", 700.0)])
        await _push24(session, 1)
        assert await _wait_until(lambda: len(_tasks(session)) == 1, timeout=2.0)
        await asyncio.sleep(0.2)
        assert len(_tasks(session)) == 1, f"command executed {len(_tasks(session))} times"
        assert _tasks(session)[0].args[0] == "打开记事本"

    asyncio.run(scenario())


def test_late_kws_held_segment_mention_not_executed_but_slow_leading_wake_still_runs(tmp_path):
    async def scenario():
        session, _srt, asr, kws, vad, _em = _make_voice_session(tmp_path, hold_s=0.5)
        # Utterance A (unaddressed) enters hold; KWS fires LATE at 1.3 s on mention "我刚才跟小助手说过话".
        vad.in_speech = False
        session._hold_utterance_for_wake(b"\x11\x00" * 8000)
        vad.in_speech = True
        kws.events_per_feed.append([_kws_hit()])
        vad.ms_per_feed.append(1300.0)
        asr.responses.append("我刚才跟小助手说过话")
        await _push24(session, 1)
        await asyncio.sleep(0.15)
        assert _tasks(session) == [], f"mid-sentence mention executed via held PCM: {_tasks(session)}"

        # Late KWS on a TRUE leading wake word ("小助手...打开记事本" spoken slowly) must still work.
        session._wake_held_pcm = None
        session._cancel_wake_hold()
        session._hold_utterance_for_wake(b"\x22\x00" * 8000)
        kws.events_per_feed.append([_kws_hit()])
        vad.ms_per_feed.append(1350.0)
        asr.responses.append("小助手打开记事本")
        await _push24(session, 1)
        assert await _wait_until(lambda: len(_tasks(session)) == 1, timeout=2.0)
        assert _tasks(session)[0].args[0] == "打开记事本"

    asyncio.run(scenario())


def test_discard_pending_speech_resets_wake_seen_in_utterance(tmp_path):
    session, *_ = _make_voice_session(tmp_path)
    session._wake_seen_in_utterance = True
    session._discard_pending_speech()
    assert session._wake_seen_in_utterance is False


def test_start_task_never_revives_voice_task_cancelled_during_early_action_wait(tmp_path):
    async def scenario():
        # Case A1/A2: cancel arrives during the 0.6 s early-action wait -> must not even call stop_current.
        for mode in ("cancel_gen", "utterance_gen"):
            sub = tmp_path / mode
            sub.mkdir(parents=True, exist_ok=True)
            session, srt, _a, _k, _v, _e = _make_voice_session(sub)
            real_start = SkydiveAppSession._start_task.__get__(session)
            srt._state = "early_acting"
            srt._active_task = asyncio.create_task(asyncio.sleep(0.2))
            srt.submit_text = AsyncMock()  # type: ignore[method-assign]
            srt.stop_current = AsyncMock()  # type: ignore[method-assign]
            session._frame_ready.set()

            t = asyncio.create_task(real_start("打开浏览器", source="voice"))
            await asyncio.sleep(0.04)
            if mode == "cancel_gen":
                session._discard_pending_speech()
            else:
                session._utterance_gen += 1  # user started speaking a new utterance mid-wait
            await asyncio.sleep(0.25)
            await asyncio.wait_for(t, timeout=2.0)
            assert srt.stop_current.await_count == 0, f"{mode}: stale start_task called stop_current"
            assert srt.submit_text.await_count == 0, f"{mode}: stale start_task submitted task"
            assert session._task_serial == 0

        # Case B: cancel arrives AFTER the first guard (e.g. while stop_current awaits) -> still never submits.
        session, srt, _a, _k, _v, _e = _make_voice_session(tmp_path / "late_cancel" if (tmp_path / "late_cancel").mkdir() is None else tmp_path)
        real_start = SkydiveAppSession._start_task.__get__(session)
        srt._state = "running"
        srt.submit_text = AsyncMock()  # type: ignore[method-assign]

        async def stop_and_user_cancels(**_kw):
            session._discard_pending_speech()  # user hits Stop while previous task teardown is awaiting

        srt.stop_current = stop_and_user_cancels  # type: ignore[method-assign]
        await asyncio.wait_for(real_start("打开浏览器", source="voice"), timeout=2.0)
        assert srt.submit_text.await_count == 0, "cancel during teardown still submitted stale task"

        # Positive control: no cancellation -> submits normally once.
        srt.stop_current = AsyncMock()  # type: ignore[method-assign]
        srt._state = "idle"
        await asyncio.wait_for(real_start("打开浏览器", source="voice"), timeout=2.0)
        assert srt.submit_text.await_count == 1

    asyncio.run(scenario())


def test_user_activity_stop_then_start_and_mid_spawn_stop_never_leak_hooks(monkeypatch):
    import windows.user_activity as ua_mod

    created: list = []

    class _FakeListener:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.daemon = False
            self.started = False
            self.on_start_hook = None
            created.append(self)

        def start(self):
            self.started = True
            if self.on_start_hook is not None:
                self.on_start_hook()

        def stop(self):
            self.started = False

        def is_alive(self):
            return self.started

    monkeypatch.setattr(
        ua_mod,
        "_import_pynput",
        lambda: (SimpleNamespace(Listener=_FakeListener), SimpleNamespace(Listener=_FakeListener)),
    )
    act = UserActivity()
    assert act.start() is True
    first_pair = list(created)
    act.stop()
    assert all(not l.started for l in first_pair) and act.available is False

    # Restart after stop(): must clear _stopping first and create fresh live Listener instances.
    assert act.start() is True
    assert len(created) == 4 and act.available is True
    assert all(l.started for l in created[2:]) and all(not l.started for l in first_pair)
    act.stop()

    # Simulate concurrent stop() arriving mid-spawn: already-started listeners must be stopped & dropped.
    act2 = UserActivity()
    act2._stopping.set()
    monkeypatch.setattr(act2, "_stopping", act2._stopping)

    class _StopDuringStart(_FakeListener):
        def start(self):
            self.started = True
            act2._stopping.set()

    monkeypatch.setattr(ua_mod, "Listener", _FakeListener, raising=False)
    act2._mouse_mod, act2._key_mod = (
        SimpleNamespace(Listener=_StopDuringStart),
        SimpleNamespace(Listener=_StopDuringStart),
    )
    assert act2._spawn_listeners() is False
    assert act2._listeners == [] and act2.available is False
    assert all(not l.started for l in created), "a listener was left running with no supervisor after abort"


def test_instant_open_app_speaks_confirmation_and_wire_open_app_bubble_is_chinese(tmp_path):
    from skydive_agent.types import ActionCommand
    from skydive_agent.agent.runtime import ActionResult

    async def scenario():
        session, srt, *_ = _make_voice_session(tmp_path)
        session.mode = "dry-run"

        class _StubExec:
            async def execute(self, cmd, frame):
                return ActionResult(command=cmd, ok=True, elapsed_ms=5.0, simulated=True)

        srt.executor = _StubExec()  # type: ignore[assignment]
        srt.history.log_actions = lambda *a, **k: None  # type: ignore[method-assign]
        srt.history.log_safety = lambda *a, **k: None  # type: ignore[method-assign]

        # Full path: runtime._run_instant_command emits task.completed(reply=...) -> session _on_runtime_event speaks.
        cmd = ActionCommand(verb="open_app", args={"text": "记事本"}, raw='open_app "记事本"')
        await srt._run_instant_command("打开记事本", cmd, source="voice")
        say_events = [(kw["text"], kw.get("speak")) for et, kw in session.emit.call_args_list] if hasattr(session.emit, "call_args_list") else []
        emitted_now = [
            (kw.get("text"), kw.get("speak"))
            for et, kw in _emitted_from_session(session)
            if et == "say"
        ]
        assert ("已打开记事本", True) in emitted_now, f"instant spoken reply missing: {emitted_now} {say_events}"

        # Wire executor open_app bubble: Chinese and routed through _emit_say (never raw English emit).
        from skydive_agent.api.skydive_session import _SkydiveWireExecutor

        wex = _SkydiveWireExecutor(session)
        before = len(_emitted_from_session(session))
        await wex.execute(cmd, None)
        new_events = _emitted_from_session(session)[before:]
        say_bubbles = [(kw.get("text"), kw.get("speak")) for et, kw in new_events if et == "say"]
        assert ("正在打开 记事本", False) in say_bubbles, f"unexpected open_app bubbles: {say_bubbles}"

    asyncio.run(scenario())


def _emitted_from_session(session) -> list[tuple[str, dict]]:
    # _make_voice_session installs a closure recorder; reach its `emitted` list via closure cells.
    for cell in session.emit.__closure__ or ():
        if isinstance(cell.cell_contents, list):
            return cell.cell_contents
    return []


def test_computer_commands_worker_serializes_batches_and_frees_ui_control_events():
    async def scenario():
        c = _client_shell()
        order: list[str] = []

        async def fake_item(item, _frames):
            cid = item["cmd_id"]
            order.append(f"start:{cid}")
            await asyncio.sleep(0.25 if cid == "1" else 0.01)
            order.append(f"end:{cid}")
            return {"cmd_id": cid, "ok": True}

        c._run_wire_item = fake_item  # type: ignore[method-assign]

        class _WS:
            def __init__(self):
                self.sent = []

            async def send(self, raw):
                self.sent.append(json.loads(raw))

        ws = _WS()
        cmd_q = asyncio.Queue()
        t0 = time.monotonic()
        cmd_q.put_nowait([{"cmd_id": "1", "line": "wait 250"}])
        cmd_q.put_nowait([{"cmd_id": "2", "line": "click 10 10"}])
        enqueue_ms = (time.monotonic() - t0) * 1000.0
        assert enqueue_ms < 15.0, f"enqueueing computer.commands took {enqueue_ms:.1f}ms"

        worker = asyncio.create_task(c._computer_commands_worker(cmd_q, ws, None))
        try:
            await asyncio.sleep(0.05)  # batch 1 is mid-`wait`
            # Control messages (say / wake / ptt) are handled directly on receive loop without waiting 250ms.
            t_ui = time.monotonic()
            c._handle_voice_event("say", {"text": "收到", "speak": False})
            ui_ms = (time.monotonic() - t_ui) * 1000.0
            assert ui_ms < 20.0
            assert ("say", "收到") in [c.ui_queue.get_nowait() for _ in range(1)]
            assert ws.sent == [], "batch 1 should still be running at t=50ms"
            assert order == ["start:1"], f"batches overlapped or started out of order: {order}"

            assert await _wait_until(lambda: len(ws.sent) == 2, timeout=2.0)
            assert order == ["start:1", "end:1", "start:2", "end:2"], f"order broken: {order}"
            r0 = ws.sent[0]["data"]["results"][0]["cmd_id"]
            r1 = ws.sent[1]["data"]["results"][0]["cmd_id"]
            assert (r0, r1) == ("1", "2")
            assert ws.sent[0]["type"] == "computer.command.results"
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(scenario())


def test_uia_probe_runs_off_event_loop_without_stalling_heartbeats(tmp_path):
    from skydive_agent.actions.parser import parse_action_line
    from skydive_agent.types import ActionResult

    async def scenario():
        cfg = AppConfig(
            vad=VADConfig(backend="energy"),
            agent=AgentConfig(dry_run=True, device_target="windows", proactive_screen_watch=False),
        )
        cfg.context.runs_dir = str(tmp_path)
        rt = SkyDiveRuntime(cfg, llm=object(), history=HistoryStore(tmp_path, session_id="uia-probe-test"))
        main_tid = threading.get_ident()
        probe_tids: list[int] = []

        class _ProbeExec:
            def probe_element(self, cmd, frame):
                probe_tids.append(threading.get_ident())
                time.sleep(0.15)  # simulate slow UIA probe / spin wait
                return None

            async def execute(self, cmd, frame):
                return ActionResult(command=cmd, ok=True, elapsed_ms=1.0, simulated=True)

        rt.executor = _ProbeExec()  # type: ignore[assignment]
        rt.history.log_safety = lambda *a, **k: None  # type: ignore[method-assign]
        rt.request_confirmation = AsyncMock(return_value=True)  # type: ignore[method-assign]

        ticks = [0]
        stop_tick = False

        async def heartbeat():
            while not stop_tick:
                ticks.append(1)
                await asyncio.sleep(0.015)

        hb = asyncio.create_task(heartbeat())
        try:
            cmd = parse_action_line("click 100 100")
            res = await asyncio.wait_for(rt._execute_gated(cmd), timeout=2.0)
        finally:
            stop_tick = True
            await hb
        assert res.ok is True
        assert probe_tids and all(tid != main_tid for tid in probe_tids), f"probe ran on loop thread: {probe_tids} vs {main_tid}"
        # During a >=150 ms blocking probe, a 15 ms heartbeat must have ticked several times if loop is free.
        assert len(ticks) >= 4, f"event loop stalled during UIA probe (only {len(ticks)} ticks in 150 ms)"

    asyncio.run(scenario())
