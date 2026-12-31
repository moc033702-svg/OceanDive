import ctypes
import importlib.util
import os
import sys

# Starlette's TestClient sends "Host: testserver". The local API guard (skydive_agent.api.security)
# only accepts localhost / IP literals by default, so allow that test-only name here.
os.environ.setdefault("SKYDIVE_ALLOWED_HOSTS", "testserver")

# `WindowsExecutor` defaults to UIA click snapping, click verification and an Invoke() fallback.
# Those talk to the real desktop through comtypes, so faking `ctypes.windll` in a test does not
# cover them: a click on a constant fake screen fails verification and then really invokes whatever
# element sits under that point. Read before `windows_executor` is imported by any test module.
for _flag in ("MINISKYDIVE_UIA_SNAP", "MINISKYDIVE_CLICK_VERIFY", "MINISKYDIVE_CLICK_INVOKE_FALLBACK"):
    os.environ[_flag] = "0"

import pytest  # noqa: E402

# A test that simulates Windows swaps `ctypes.windll` for a fake. Anything that reaches the real
# loader is about to click, type or read pixels on the user's actual desktop.
_REAL_WINDLL = getattr(ctypes, "windll", None)


@pytest.fixture(autouse=True)
def _never_touch_the_real_desktop(monkeypatch):
    """No test may snap to, verify against, invoke, launch, click or read the user's desktop."""
    from skydive_agent.actions import uia_snap
    from skydive_agent.actions import windows_executor as wxe

    violations: list[str] = []

    def _simulated() -> bool:
        return getattr(ctypes, "windll", None) is not _REAL_WINDLL

    def _blocked(*_a, **_kw):
        violations.append("os.startfile")
        raise AssertionError("a test must never launch anything on the real desktop")

    def _invoke(*_a, **_kw):
        # The click path wraps this in `except Exception`, so raising here would be swallowed and
        # a real Invoke() would follow. Record it instead and fail the test at teardown.
        violations.append("uia_snap.invoke_element")
        return None

    real_send_inputs = wxe.WindowsExecutor._send_inputs
    real_grab = wxe._grab_region_bgra
    real_capture = wxe.capture_windows_screen

    def _send_inputs(self, items):
        if _simulated():
            return real_send_inputs(self, items)
        violations.append("WindowsExecutor._send_inputs")
        return None

    def _grab_region_bgra(x, y, w, h):
        if _simulated():
            return real_grab(x, y, w, h)
        violations.append("windows_executor._grab_region_bgra")
        return None

    def _capture_windows_screen(**kwargs):
        mss_mod = sys.modules.get("mss", "missing")
        mss_live = mss_mod not in (None, "missing") or (
            mss_mod == "missing" and importlib.util.find_spec("mss") is not None
        )
        if _simulated() and not mss_live:
            return real_capture(**kwargs)
        # A fake `ctypes.windll` does not make `mss` safe: it grabs the real screen on its own.
        violations.append("windows_executor.capture_windows_screen")
        raise RuntimeError("a test must never read the real desktop")

    # Never play real sound or open the real microphone in tests. Tests that exercise voice code
    # either inject fake `sounddevice` modules / fake `VoiceOutput` or use the silent stand-ins below.
    def _silent_play_sound(*_a, **_kw):
        return None

    try:
        import winsound

        monkeypatch.setattr(winsound, "PlaySound", _silent_play_sound, raising=False)
    except Exception:
        pass

    try:
        import comtypes.client

        real_create_object = comtypes.client.CreateObject

        class _SilentVoiceStatus:
            RunningState = 1  # SRSEDone (real SAPI idle value; SRSEIsSpeaking is 2)

        class _SilentSpVoice:
            Volume = 100
            Status = _SilentVoiceStatus()

            def Speak(self, *_a, **_kw):
                return 0

        def _guarded_create_object(progid, *args, **kwargs):
            if str(progid).upper() == "SAPI.SPVoice":
                return _SilentSpVoice()
            return real_create_object(progid, *args, **kwargs)

        monkeypatch.setattr(comtypes.client, "CreateObject", _guarded_create_object)
    except Exception:
        pass

    def _forbid_real_mic(*_a, **_kw):
        violations.append("sounddevice.RawInputStream")
        raise RuntimeError("a test must never open the real microphone")

    try:
        import sounddevice as sd

        monkeypatch.setattr(sd, "RawInputStream", _forbid_real_mic, raising=False)
        monkeypatch.setattr(sd, "InputStream", _forbid_real_mic, raising=False)
        monkeypatch.setattr(sd, "rec", _forbid_real_mic, raising=False)
    except Exception:
        pass

    for name in ("snap_point", "probe_point", "probe_focused"):
        monkeypatch.setattr(uia_snap, name, lambda *_a, **_kw: None, raising=False)
    monkeypatch.setattr(uia_snap, "element_has_invoke", lambda *_a, **_kw: False, raising=False)
    monkeypatch.setattr(uia_snap, "invoke_element", _invoke, raising=False)
    monkeypatch.setattr(os, "startfile", _blocked, raising=False)
    monkeypatch.setattr(wxe.WindowsExecutor, "_send_inputs", _send_inputs)
    monkeypatch.setattr(wxe, "_grab_region_bgra", _grab_region_bgra)
    monkeypatch.setattr(wxe, "capture_windows_screen", _capture_windows_screen)
    for module in list(sys.modules.values()):
        # Modules that did `from ... import capture_windows_screen` keep their own reference.
        try:
            same = getattr(module, "capture_windows_screen", None) is real_capture
        except Exception:
            continue
        if same:
            monkeypatch.setattr(module, "capture_windows_screen", _capture_windows_screen, raising=False)

    yield

    assert not violations, f"a test reached the real desktop: {sorted(set(violations))}"
