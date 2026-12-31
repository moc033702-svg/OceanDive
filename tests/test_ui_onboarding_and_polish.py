"""Unit tests for public-release onboarding, microphone switching and license credits."""

from __future__ import annotations

import asyncio
import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from windows import miniskydive_win
from windows.ui_i18n import STRINGS

ROOT = Path(__file__).resolve().parents[1]


def _shell() -> miniskydive_win.MiniSkydiveWindowsClient:
    return miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)


def _tick_client() -> miniskydive_win.MiniSkydiveWindowsClient:
    c = _shell()
    c.ui_queue = queue.Queue()
    c.stop_flag = threading.Event()
    c.stop_flag.set()
    c.ui_language_pref = "zh-CN"
    c._rich_ui = True
    c._first_run_prompted = False
    c._onboarded = False
    c._ink_items = []
    c._cursor_item_ids = []
    c._caption_ids = []
    c._caption_win = None
    c._caption_expiry = 0.0
    c._last_exclusion_sweep = None
    c.canvas = Mock()
    c.root = Mock()
    c._open_settings_dialog = Mock()
    c._save_settings_fn = Mock()
    c._tick_rich_waveform = Mock()
    c._refresh_overlay_platform_mask = Mock()
    c._reply_win = None
    return c


def test_is_local_endpoint_recognizes_loopback_and_remote_urls() -> None:
    f = miniskydive_win._is_local_endpoint
    assert f("http://127.0.0.1:8000/v1") is True
    assert f("https://localhost/v1") is True
    assert f("http://[::1]:11434/v1") is True
    assert f("WS://127.0.0.1:8790/v1") is True
    assert f("http://user:pw@localhost:8000/v1") is True
    assert f("https://api.deepseek.com/v1") is False
    assert f("http://192.168.1.10:8000/v1") is False
    assert f("") is False


def test_first_run_opens_settings_once_for_remote_missing_key_and_persists_onboarded() -> None:
    c = _tick_client()
    c._resolved_config = {"has_token": False, "url": "https://api.deepseek.com/v1"}

    c._ui_tick()
    c._open_settings_dialog.assert_called_once_with()
    c._save_settings_fn.assert_called_once_with({"onboarded": True})
    assert c._onboarded is True and c._first_run_prompted is True

    c._open_settings_dialog.reset_mock()
    c._save_settings_fn.reset_mock()
    c._first_run_prompted = False  # simulate app restart where only `onboarded` was persisted
    c._ui_tick()
    c._open_settings_dialog.assert_not_called()
    c._save_settings_fn.assert_not_called()


def test_first_run_skips_auto_open_for_local_keyless_server_or_has_token_or_flag() -> None:
    local_c = _tick_client()
    local_c._resolved_config = {"has_token": False, "url": "http://127.0.0.1:11434/v1"}
    local_c._ui_tick()
    local_c._open_settings_dialog.assert_not_called()
    assert local_c._onboarded is False

    keyed_c = _tick_client()
    keyed_c._resolved_config = {"has_token": True, "url": "https://api.deepseek.com/v1"}
    keyed_c._ui_tick()
    keyed_c._open_settings_dialog.assert_not_called()

    prompted_c = _tick_client()
    prompted_c._first_run_prompted = True
    prompted_c._resolved_config = {"has_token": False, "url": "https://api.deepseek.com/v1"}
    prompted_c._ui_tick()
    prompted_c._open_settings_dialog.assert_not_called()

    # has_token must be strictly False (unknown/not-yet-fetched config is None or missing).
    unknown_c = _tick_client()
    unknown_c._resolved_config = {"has_token": None, "url": "https://api.deepseek.com/v1"}
    unknown_c._ui_tick()
    unknown_c._open_settings_dialog.assert_not_called()


def test_set_mic_device_invalidates_cache_bumps_generation_saves_and_wakes() -> None:
    c = _shell()
    c.mic_device_spec = ""
    c._mic_resolved = (None, "system default")
    c._mic_device_gen = 4
    c._save_settings_fn = Mock()
    c._wake_mic_event = Mock()
    c._probe_input_devices = lambda: [
        {"index": 0, "name": "Built-in Mic", "channels": 2, "samplerate": 48000},
        {"index": 3, "name": "USB Headset Mic", "channels": 1, "samplerate": 16000},
    ]

    c.set_mic_device("3")

    assert c.mic_device_spec == "3"
    assert c._mic_resolved is None, "cached device resolution must be invalidated on switch"
    assert c._mic_device_gen == 5
    c._save_settings_fn.assert_called_once_with({"mic_device": "3"})
    c._wake_mic_event.assert_called_once()
    arg, label = c._resolve_mic_device()
    assert arg == 3 and "USB Headset" in label

    c.set_mic_device("")
    assert c.mic_device_spec == "" and c._mic_device_gen == 6
    arg_default, _ = c._resolve_mic_device()
    assert arg_default is None


class _SwitchFakeStream:
    instances: list["_SwitchFakeStream"] = []
    fail_open: bool = False

    def __init__(self, *, samplerate, blocksize, device, channels, dtype, callback):
        self.callback = callback
        self.samplerate = samplerate
        self.device = device
        self.exited = False
        _SwitchFakeStream.instances.append(self)

    def __enter__(self):
        if _SwitchFakeStream.fail_open:
            raise OSError("simulated device open failure")
        return self

    def __exit__(self, *exc):
        self.exited = True
        return False


def _install_switch_fake_sd(monkeypatch) -> None:
    _SwitchFakeStream.instances = []
    _SwitchFakeStream.fail_open = False

    def query_devices(*args, **kwargs):
        if not args and "kind" not in kwargs:
            return [
                {"name": "Default Mic", "max_input_channels": 1, "default_samplerate": 24000},
                {"name": "USB Mic", "max_input_channels": 1, "default_samplerate": 16000},
            ]
        return {"name": "Default Mic", "max_input_channels": 1, "default_samplerate": 24000}

    fake_sd = SimpleNamespace(RawInputStream=_SwitchFakeStream, query_devices=query_devices)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)


def _mic_loop_shell() -> miniskydive_win.MiniSkydiveWindowsClient:
    c = _shell()
    c.ui_language_pref = "en"
    c.ui_queue = queue.Queue()
    c.stop_flag = threading.Event()
    c.live_on = True
    c._ptt_held = False
    c._ptt_gen = 0
    c._ptt_lock = threading.Lock()
    c._ptt_sent_begin = False
    c._ptt_sent_end = False
    c._ptt_begin_queued_gen = -1
    c._voice_test_active = False
    c.mic_device_spec = ""
    c._mic_resolved = None
    c._mic_device_gen = 0
    c._mic_level = 0.0
    c._ptt_begin_queued = False
    c._ptt_end_posted = False
    c._report_mic_error = Mock()
    c._post_ptt_end = Mock()
    c._send_ptt_end = Mock()
    c._ptt_close_tail_s = 0.08
    c.net_loop = None
    return c


async def _wait_cond(pred, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.01)
    return bool(pred())


def test_mic_stream_loop_reopens_immediately_on_selected_device_switch(monkeypatch) -> None:
    _install_switch_fake_sd(monkeypatch)

    async def run():
        c = _mic_loop_shell()
        loop = asyncio.get_running_loop()
        out_q: asyncio.Queue = asyncio.Queue()
        c.net_loop = loop
        c._mic_wake_event = asyncio.Event()
        c._save_settings_fn = Mock()

        task = asyncio.create_task(c._mic_stream_loop(out_q, loop, time.monotonic()))
        try:
            assert await _wait_cond(lambda: len(_SwitchFakeStream.instances) == 1)
            s1 = _SwitchFakeStream.instances[0]
            assert s1.device is None

            t0 = time.monotonic()
            c.set_mic_device("1")
            assert await _wait_cond(lambda: len(_SwitchFakeStream.instances) >= 2 and s1.exited)
            assert time.monotonic() - t0 < 1.5, "switching microphone must not stall for seconds"
            s2 = _SwitchFakeStream.instances[1]
            assert s2.device == 1

            # Live-off privacy contract still holds after switching devices.
            c.live_on = False
            assert await _wait_cond(lambda: s2.exited)
            n_streams = len(_SwitchFakeStream.instances)
            await asyncio.sleep(0.3)
            assert len(_SwitchFakeStream.instances) == n_streams, "mic must stay closed while Live is OFF"

            c.stop_flag.set()
            await asyncio.wait_for(task, timeout=2.0)
        finally:
            c.stop_flag.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_mic_stream_loop_failed_open_retries_new_device_without_2s_stall(monkeypatch) -> None:
    _install_switch_fake_sd(monkeypatch)
    _SwitchFakeStream.fail_open = True

    async def run():
        c = _mic_loop_shell()
        loop = asyncio.get_running_loop()
        out_q: asyncio.Queue = asyncio.Queue()
        c.net_loop = loop
        c._mic_wake_event = asyncio.Event()
        c._save_settings_fn = Mock()

        task = asyncio.create_task(c._mic_stream_loop(out_q, loop, time.monotonic()))
        try:
            assert await _wait_cond(lambda: len(_SwitchFakeStream.instances) >= 2)
            await asyncio.sleep(0.1)
            before = len(_SwitchFakeStream.instances)

            _SwitchFakeStream.fail_open = False
            t0 = time.monotonic()
            c.set_mic_device("1")
            assert await _wait_cond(
                lambda: any(s.device == 1 and not s.exited for s in _SwitchFakeStream.instances)
            )
            elapsed = time.monotonic() - t0
            assert elapsed < 1.2, f"device switch after failed open stalled {elapsed:.2f}s (expected <1.2s)"
            assert before > 0

            c.stop_flag.set()
            await asyncio.wait_for(task, timeout=2.0)
        finally:
            c.stop_flag.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_toggle_entry_visibility_flips_mask_and_button_label() -> None:
    c = _shell()
    c.ui_language_pref = "zh-CN"
    entry = Mock()
    btn = Mock()
    state = {"visible": False}

    c._toggle_entry_visibility(entry, btn, state)
    assert state["visible"] is True
    entry.configure.assert_called_with(show="")
    btn.configure.assert_called_with(text="隐藏")

    c._toggle_entry_visibility(entry, btn, state)
    assert state["visible"] is False
    entry.configure.assert_called_with(show="•")
    btn.configure.assert_called_with(text="显示")


def test_open_rich_settings_dialog_keeps_current_tab_unless_explicitly_requested() -> None:
    c = _shell()
    c.ui_language_pref = "en"
    c._tool_hover = Mock()
    c._close_drawer = Mock()
    c._start_form = Mock()
    c._draw_settings = Mock()

    existing_win = Mock()
    c._settings_win = existing_win
    c._settings_tab = "general"
    c._open_rich_settings_dialog()
    assert c._settings_tab == "general"
    existing_win.deiconify.assert_called_once()

    c._open_rich_settings_dialog(active_tab="api")
    assert c._settings_tab == "api"

    # Brand-new dialog with no explicit tab opens on the default "api" tab.
    c2 = _shell()
    c2.ui_language_pref = "en"
    c2._tool_hover = Mock()
    c2._close_drawer = Mock()
    c2._start_form = Mock()
    c2._draw_settings = Mock()
    new_win = Mock()
    c2._window = Mock(return_value=new_win)
    c2._settings_win = None
    c2._settings_tab = "shortcuts"
    c2._open_rich_settings_dialog(active_tab=None)
    assert c2._settings_tab == "api"
    assert c2._settings_win is new_win


def test_open_settings_dialog_routes_active_tab_to_rich_dialog() -> None:
    c = _shell()
    c._rich_ui = True
    c._open_rich_settings_dialog = Mock()
    c._open_settings_dialog(active_tab="general")
    c._open_rich_settings_dialog.assert_called_once_with(active_tab="general")

    c._open_settings_dialog()
    c._open_rich_settings_dialog.assert_called_with(active_tab=None)


def test_license_credits_attributions_and_locale_parity() -> None:
    en, zh = STRINGS["en"], STRINGS["zh-CN"]
    assert set(en) == set(zh)
    for loc in (en, zh):
        for key in ("about_line_sensevoice", "about_licenses_full"):
            assert "SenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group." in loc[key]
        assert "MODEL_LICENSE.md" in loc["about_licenses_full"]
        assert "FunAudioLLM/SenseVoiceSmall" in loc["about_licenses_full"]
        assert "MiniSkydive" in loc["about_line_app"]
        assert "LGPL" in loc["about_licenses_full"]
        assert "Apache" in loc["about_licenses_full"]
        assert "MIT" in loc["about_licenses_full"]
    assert "小助手" in zh["bar_placeholder"] and "Right Ctrl" in zh["bar_placeholder"]
    assert "小助手" in zh["bar_placeholder_paused"]


@pytest.mark.parametrize("rel", [
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    "licenses/SenseVoiceSmall-MODEL_LICENSE.md",
    "licenses/LICENSE.silero.txt",
    "src/skydive_agent/models/silero_vad.onnx",
    "src/skydive_agent/models/LICENSE.silero.txt",
])
def test_license_artifacts_and_bundled_model_files_exist(rel: str) -> None:
    assert (ROOT / rel).is_file(), f"missing release/license file: {rel}"


def test_gitignore_does_not_ignore_bundled_silero_model_or_license(tmp_path: Path) -> None:
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
    check_paths = (
        "src/skydive_agent/models/silero_vad.onnx",
        "src/skydive_agent/models/LICENSE.silero.txt",
        ".env.local",
        "settings.json",
        "models/kws-cache.tar.bz2",
    )
    for rel in check_paths:
        full = tmp_path / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(b"test")

    def is_ignored(rel: str) -> bool:
        r = subprocess.run(["git", "check-ignore", "-q", rel], cwd=str(tmp_path), capture_output=True)
        assert r.returncode in (0, 1), f"git check-ignore failed with rc={r.returncode} (not a git repo?)"
        return r.returncode == 0

    assert not is_ignored("src/skydive_agent/models/silero_vad.onnx")
    assert not is_ignored("src/skydive_agent/models/LICENSE.silero.txt")
    assert is_ignored("models/kws-cache.tar.bz2"), "root-level downloaded model cache should still be ignored"
    assert is_ignored(".env.local")
    assert is_ignored("settings.json")
def test_mic_stream_loop_retry_sleep_clears_stale_wake_event(monkeypatch) -> None:
    """A wake event set *before* retry begins must not cause a zero-delay busy spin on a broken mic."""
    _install_switch_fake_sd(monkeypatch)
    _SwitchFakeStream.fail_open = True

    async def run():
        c = _mic_loop_shell()
        loop = asyncio.get_running_loop()
        out_q: asyncio.Queue = asyncio.Queue()
        c.net_loop = loop
        c._mic_wake_event = asyncio.Event()
        c._mic_wake_event.set()  # stale wake signal already latched
        c._save_settings_fn = Mock()

        task = asyncio.create_task(c._mic_stream_loop(out_q, loop, time.monotonic()))
        try:
            # If ev.clear() is missing, wait_for(ev.wait()) returns immediately and the loop spins
            # opening hundreds of failing streams in 0.4s. With ev.clear(), attempts stay sparse.
            await asyncio.sleep(0.4)
            assert len(_SwitchFakeStream.instances) < 12, (
                f"retry loop busy-spun on stale wake event: {len(_SwitchFakeStream.instances)} attempts in 0.4s"
            )
            c.stop_flag.set()
            await asyncio.wait_for(task, timeout=2.0)
        finally:
            c.stop_flag.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
def _installer_bootstrap_block() -> str:
    bat = (ROOT / "windows" / "install_windows.bat").read_text(encoding="utf-8")
    a = bat.index("rem OD_BOOTSTRAP_BEGIN")
    b = bat.index("rem OD_BOOTSTRAP_END", a) + len("rem OD_BOOTSTRAP_END")
    return bat[a:b]


def test_installer_references_only_existing_i18n_files() -> None:
    import re

    bat = (ROOT / "windows" / "install_windows.bat").read_text(encoding="utf-8")
    names = set(re.findall(r'%OD_I18N%\\([^"%]+\.txt)', bat))
    assert "installer_python_missing.txt" in names and "installer_next_steps.txt" in names
    for name in names:
        assert (ROOT / "windows" / "i18n" / name).is_file(), f"missing installer i18n file: {name}"


def test_installer_bootstrap_creates_python312_venv_on_machine_with_broken_python_shim(tmp_path) -> None:
    import os
    import shutil
    import subprocess

    if sys.platform != "win32":
        pytest.skip("Windows batch installer test")

    app_dir = tmp_path / "OceanDive"
    i18n_dir = app_dir / "windows" / "i18n"
    i18n_dir.mkdir(parents=True)
    for txt in (ROOT / "windows" / "i18n").glob("*.txt"):
        shutil.copy2(txt, i18n_dir / txt.name)

    block = _installer_bootstrap_block()
    script = app_dir / "bootstrap_test.bat"
    script.write_bytes(
        (
            "@echo off\r\nchcp 65001 >nul\r\nsetlocal\r\n"
            f'cd /d "{app_dir}"\r\n'
            f'set "OD_I18N={i18n_dir}"\r\n'
            + block.replace("\n", "\r\n")
            + "\r\necho BOOTSTRAP_OK\r\n"
        ).encode("utf-8")
    )

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    cmd_exe = os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe")
    r = subprocess.run([cmd_exe, "/c", str(script)], capture_output=True, timeout=120, env=env)
    out = r.stdout.decode("utf-8", errors="replace")
    assert r.returncode == 0 and "BOOTSTRAP_OK" in out, f"installer bootstrap failed:\n{out}"

    venv_py = app_dir / ".venv" / "Scripts" / "python.exe"
    assert venv_py.is_file(), "bootstrap reported success but .venv python.exe missing"
    v = subprocess.run([str(venv_py), "-c", "import sys; print(sys.version_info[0], sys.version_info[1])"], capture_output=True, text=True, timeout=30)
    major, minor = map(int, v.stdout.split())
    assert (major, minor) in ((3, 11), (3, 12), (3, 13)), f"unexpected venv Python version: {v.stdout}"


def test_installer_bootstrap_gives_clear_message_when_no_python_exists(tmp_path) -> None:
    import os
    import subprocess

    if sys.platform != "win32":
        pytest.skip("Windows batch installer test")

    app_dir = tmp_path / "empty_env"
    i18n_dir = app_dir / "windows" / "i18n"
    i18n_dir.mkdir(parents=True)
    import shutil
    shutil.copy2(ROOT / "windows" / "i18n" / "installer_python_missing.txt", i18n_dir / "installer_python_missing.txt")

    empty_bin = tmp_path / "empty_bin"
    empty_bin.mkdir()
    empty_appdata = tmp_path / "empty_appdata"
    empty_appdata.mkdir()
    empty_profile = tmp_path / "empty_profile"
    empty_profile.mkdir()

    block = _installer_bootstrap_block()
    script = app_dir / "missing_test.bat"
    script.write_bytes(
        (
            "@echo off\r\nchcp 65001 >nul\r\nsetlocal\r\n"
            f'cd /d "{app_dir}"\r\n'
            f'set "OD_I18N={i18n_dir}"\r\n'
            + block.replace("\n", "\r\n")
        ).encode("utf-8")
    )

    env = dict(os.environ)
    env.update({
        "PATH": str(empty_bin),
        "APPDATA": str(empty_appdata),
        "USERPROFILE": str(empty_profile),
        "PYTHONIOENCODING": "utf-8",
    })
    cmd_exe = os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe")
    r = subprocess.run([cmd_exe, "/c", str(script)], capture_output=True, timeout=30, env=env)
    out = r.stdout.decode("utf-8", errors="replace")
    assert r.returncode == 1, f"expected exit 1 without Python, got {r.returncode}: {out}"
    assert "Python 3.12" in out and not (app_dir / ".venv").exists()
