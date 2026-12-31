"""Tests for redesigned Windows UI i18n, theme renderers, settings persistence, and task history."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from windows import miniskydive_win, ui_glass, ui_i18n, ui_theme


def test_i18n_key_parity_and_resolution() -> None:
    en_keys = set(ui_i18n.STRINGS["en"].keys())
    zh_keys = set(ui_i18n.STRINGS["zh-CN"].keys())
    assert en_keys == zh_keys, f"i18n key mismatch: only_en={en_keys - zh_keys}, only_zh={zh_keys - en_keys}"

    assert ui_i18n.resolve_language("en") == "en"
    assert ui_i18n.resolve_language("zh-CN") == "zh-CN"
    assert ui_i18n.resolve_language("zh") == "zh-CN"
    assert ui_i18n.resolve_language("unknown") == "en"
    assert ui_i18n.resolve_language("auto") in ("en", "zh-CN")

    assert ui_i18n.tr("en", "tab_general") == "General"
    assert ui_i18n.tr("zh-CN", "tab_general") == "通用"
    assert ui_i18n.tr("zh-CN", "hist_count", n=5) == "会话任务（5）"
    assert ui_i18n.status_label_text("zh-CN", "Listening") == "监听中"
    assert ui_i18n.status_label_text("en", "working") == "ACTION"
    assert ui_i18n.status_label_text("zh-CN", "Reconnecting") == "重连中"


def test_theme_palettes_and_supersampled_renderers() -> None:
    dark = ui_theme.get_palette("dark")
    light = ui_theme.get_palette("light")
    assert set(dark.keys()) == set(light.keys())
    assert dark["accent"] == "#6366F1"
    assert light["accent"] == "#4F46E5"
    assert dark["sky"] == "#22D3EE"
    assert light["sky"] == "#06B6D4"

    for scale in (1.0, 1.25, 1.75, 2):
        w, h = round(560 * scale), round(52 * scale)
        panel = ui_theme.rounded(w, h, h // 2, dark["bar_bg"],
                                 edge=(dark["accent"], dark["sky"]), stroke=1.5 * scale)
        assert panel.size == (w, h) and panel.mode == "RGBA"
        assert panel.getpixel((0, 0))[3] == 0
        assert panel.getpixel((w // 2, h // 2)) == ui_theme.hex_to_rgba(dark["bar_bg"])
        assert panel.getpixel((w // 4, 0)) != panel.getpixel((3 * w // 4, 0))
        btn = ui_theme.rounded(round(30 * scale), round(30 * scale), round(15 * scale),
                               light["accent"], gradient=light["sky"])
        assert btn.mode == "RGBA" and btn.width == round(30 * scale)

        sw = ui_theme.render_switch(int(36 * scale), int(20 * scale), is_on=True, accent_hex=dark["accent"], off_hex=dark["switch_off"], bg_hex=dark["card_bg"])
        assert sw.mode == "RGBA"

        orb = ui_theme.render_status_orb(int(26 * scale), done=False)
        orb_mono = ui_theme.render_status_orb(int(26 * scale), done=False, monochrome=True, dark=False)
        orb_done = ui_theme.render_status_orb(int(26 * scale), done=True)
        assert orb.mode == "RGBA" and orb_mono.mode == "RGBA" and orb_done.mode == "RGBA"
        assert light["caption_bg"] == light["bar_bg"] and dark["caption_bg"] == "#14161B"

        cur = ui_theme.render_virtual_cursor(scale, is_click=True)
        assert cur.mode == "RGBA" and cur.width > 0

        badge = ui_theme.render_icon("gear", int(22 * scale), "#FFFFFF")
        assert badge.size == (int(22 * scale), int(22 * scale))

    logo = ui_theme.load_brand_logo(32)
    assert logo.size == (32, 32) and logo.mode == "RGBA"


def test_language_theme_and_task_history_state(tmp_path: Path, monkeypatch: Any) -> None:
    fake_settings = tmp_path / "settings.json"
    monkeypatch.setattr(miniskydive_win, "_win_settings_path", lambda: fake_settings)

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client._rich_ui = False
    client._save_settings_fn = miniskydive_win._save_win_settings
    client._load_settings_fn = miniskydive_win._load_saved_win_settings
    client.ui_language_pref = "en"
    client.theme_pref = "dark"
    client.tasks_history = []

    client.set_ui_language("zh-CN")
    client.set_theme("light")
    saved = miniskydive_win._load_saved_win_settings()
    assert saved["ui_language"] == "zh-CN"
    assert saved["theme"] == "light"
    assert client._t("btn_save_apply") == "保存并应用"
    assert client._palette()["win_bg"] == ui_theme.PALETTES["light"]["win_bg"]

    client._record_task("Run pytest", state="active", note="starting")
    client._record_task("Run pytest", state="done", note="18 passed")
    assert len(client.tasks_history) == 1
    assert client.tasks_history[0]["state"] == "done"
    assert client.tasks_history[0]["notes"] == ["starting", "18 passed"]

def test_activity_tracks_server_ids_and_snapshots_without_duplicate_notes():
    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.tasks_history = []
    client._record_task("Review", task_id="a", notes=["first"])
    client._record_task("Review", task_id="b")
    for _ in range(2):
        client._record_task("Review", task_id="a", state="done", notes=["first", "second"])
    assert len(client.tasks_history) == 2
    assert client.tasks_history[1]["notes"] == ["first", "second"]
    assert client.tasks_history[1]["state"] == "done"
    assert client.tasks_history[0]["state"] == "active"


def test_rich_status_and_offline_draft():
    from unittest.mock import Mock

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.p = ui_theme.get_palette("light")
    client.ui_language_pref = "en"
    client.live_on = True
    client.tasks_history = []
    assert client._status_visual("Listening")[2:] == (False, True)
    assert client._status_visual("Working")[2:] == (True, True)
    client.live_on = False
    assert client._status_visual("Idle")[0] == "PAUSED"
    client._record_task("Review", task_id="a")
    assert client._status_visual("Idle")[2]
    assert not client._status_visual("Reconnecting")[2]
    client.net_loop = client.out_queue = None
    client._draft = Mock()
    client._draft.get.return_value = "Keep this text"
    client._show_reply_card = Mock()
    client._rich_submit_entry()
    client._draft.set.assert_not_called()
    client._show_reply_card.assert_called_once()


def test_rich_bar_keeps_stop_available_for_backend_phase():
    from unittest.mock import Mock

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.p = ui_theme.get_palette("light")
    client.ui_language_pref = "en"
    client._rich_ui = client.live_on = client._reachable = True
    client.tasks_history = []
    client._redraw_rich_bar = Mock()
    for phase in ("Opening", "Planning", "Tool", "Search"):
        client._apply_status_badge(phase, "Working")
        assert client._status_visual(client.status_label)[2]
    client._apply_status_badge("Listening", "Listening")
    assert not client._status_visual(client.status_label)[2]


def test_reconnect_ends_stale_tasks_and_keeps_sessions_apart():
    """A task active when the connection drops never gets its final task.updated (the new /v1/session
    starts empty and numbers its tasks from 1 again), so it must not keep the bar busy. The events go
    through ui_queue and _ui_tick exactly as the network thread sends them."""
    import queue
    import threading
    from unittest.mock import Mock

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.p = ui_theme.get_palette("light")
    client.ui_language_pref = "en"
    client._rich_ui = client.live_on = client._reachable = True
    client._settings_win = client._history_win = client._active_drawer = None
    client._caption_win = client._reply_win = None
    client.tasks_history = []
    client.ui_queue = queue.Queue()
    client.stop_flag = threading.Event()
    client.root, client.canvas = Mock(), Mock()
    client._ink_items, client._caption_ids, client._cursor_item_ids = [], [], []
    client._caption_expiry = client._cursor_expiry = client._reply_expiry = 0.0
    client._cursor_pos = client._cursor_target = (0.0, 0.0)
    for name in ("_redraw_rich_bar", "_tick_rich_waveform", "_refresh_overlay_platform_mask",
                 "_render_virtual_cursor_step", "_clear_rich_caption"):
        setattr(client, name, Mock())

    def recv(*events):  # what the network thread puts on ui_queue for each server message
        for event in events:
            client.ui_queue.put(event)
        client._ui_tick()

    def task(session, tid, title, state="active"):
        return ("task", {"task_id": tid, "title": title, "state": state, "notes": [], "session": session})

    busy = lambda: client._status_visual(client.status_label)[2]  # noqa: E731
    recv(("session_started", "s_old"), task("s_old", "1", "Fill the sheet"), ("status", ("Working", "Working")))
    assert busy()
    recv(("status", ("Reconnecting", "Reconnecting")))
    recv(("session_started", "s_new"), ("status", ("Listening", "Listening")))
    assert not busy()
    assert client.tasks_history[0]["state"] == "stopped"
    assert client.tasks_history[0]["notes"] == [client._t("note_interrupted")]

    recv(task("s_new", "1", "Open the browser"))
    assert [(i["title"], i["state"]) for i in client.tasks_history] == [
        ("Open the browser", "active"), ("Fill the sheet", "stopped")]
    assert busy()
    recv(task("s_new", "1", "Open the browser", state="done"))
    assert not busy()
    assert miniskydive_win._session_task_id({"task_id": 3}) == "3"
    assert miniskydive_win._session_task_id({"task_id": ""}) is None


def test_config_validation_and_secret_placeholders():
    from unittest.mock import Mock

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client._saving = False
    client._save_settings_fn = Mock()
    client._refresh_form = Mock()
    client._post_config = Mock()
    client._clean_ascii_fn = miniskydive_win._clean_ascii_field
    client._has_secret = {"token": True, "asr_api_key": True}
    client._form = {}
    for key, value in {
        "capture_jpeg_quality": "96", "capture_max_edge": "1280", "device_target": "windows",
        "asr_mode": "http", "asr_model": "speech", "asr_endpoint": "https://example.invalid",
        "token": "", "asr_api_key": "",
    }.items():
        client._form[key] = Mock()
        client._form[key].get.return_value = value
    client._save_form()
    assert client._notice == "saved_bad_capture"
    client._save_settings_fn.assert_not_called()
    client._post_config.assert_not_called()
    client._form["capture_jpeg_quality"].get.return_value = "81"
    client._save_form()
    record = client._save_settings_fn.call_args.args[0]
    assert "token" not in record and "asr_api_key" not in record
    payload, target = client._post_config.call_args.args
    assert "token" not in payload and "api_key" not in payload["asr"]
    assert payload["asr"]["model"] == "speech" and target == "windows"
    assert payload["capture"] == {"max_edge": 1280, "jpeg_quality": 81}

def test_glass_rim_is_clipped_and_leaves_entry_surface_seamless():
    for appearance in ("light", "dark"):
        p = ui_theme.get_palette(appearance)
        for scale in (1.0, 1.25, 1.5, 1.75, 2):
            w, h = round(560 * scale), round(52 * scale)
            bar = ui_theme.glass(w, h, h // 2, p["bar_bg"], scale=scale)
            assert bar.getpixel((0, 0))[3] == 0
            assert bar.getpixel((w - 1, h - 1))[3] == 0
            center = ui_theme.hex_to_rgba(p["bar_bg"])
            assert bar.getpixel((w // 2, h // 2)) == center
            assert bar.getpixel((w // 2, 1)) != center
            shine = ui_theme.reflection(bar, w // 2, scale)
            assert bar.getchannel("A").tobytes() == shine.getchannel("A").tobytes()
            assert shine.getpixel((w // 2, h // 2)) == center
            assert shine.getpixel((w // 2, 1)) != bar.getpixel((w // 2, 1))


def test_glass_disabled_uses_opaque_tk_without_native_windows(monkeypatch):
    from unittest.mock import Mock

    win = Mock()
    monkeypatch.setattr(ui_glass, "_enabled", lambda: False)
    ui_glass.attach(win, 26, 24, .7)
    win.attributes.assert_not_called()
    win.bind.assert_not_called()


def test_glass_lifecycle_hides_native_window_and_falls_back_on_error(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    windows = SimpleNamespace(user32=Mock())
    monkeypatch.setattr(ui_glass.ct, "windll", windows, raising=False)
    monkeypatch.setattr(ui_glass, "_enabled", lambda: True)
    monkeypatch.setattr(ui_glass._local, "engine", object(), raising=False)
    factory = Mock()
    monkeypatch.setattr(ui_glass, "_Surface", factory)

    def rect(_hwnd, bounds):
        bounds._obj.right = 560
        bounds._obj.bottom = 52
        return True

    windows.user32.GetParent.return_value = 101
    windows.user32.GetWindowRect.side_effect = rect
    win, handlers = Mock(), {}
    win.bind.side_effect = lambda event, callback, **kw: handlers.update({event: callback})
    event = SimpleNamespace(widget=win)
    ui_glass.attach(win, 26, 24, .7)
    handlers["<Map>"](event)
    handlers["<Configure>"](event)
    assert factory.call_count == 1
    factory.return_value.sync.assert_called_with(0, 0, 560, 52)
    win.attributes.assert_called_with("-alpha", .7)
    handlers["<Unmap>"](event)
    factory.return_value.close.assert_called_once()
    assert win.glass_surface is None
    factory.side_effect = OSError("no compositor")
    handlers["<Map>"](event)
    win.attributes.assert_called_with("-alpha", 1.0)
    assert win.glass_surface is None


def test_tool_motion_settles_and_reverses_without_leaving_a_timer_running():
    from windows.ui_components import _Spring

    spring = _Spring()
    spring.target = 3.
    assert spring.advance(.03)
    assert 0 < spring.value < 3 and spring.speed > 0
    spring.target = 0.
    for delta in [.016, .033, .1] * 8:
        spring.advance(delta)
    assert (spring.value, spring.speed) == (0., 0.)
    assert not spring.advance(.016)
    spring.target = 2.
    spring.advance(1.)
    assert spring.value == 2. and spring.speed == 0.


def test_glass_corner_matches_native_clip_and_center_stays_flat():
    glass = ui_theme.glass(840, 78, 39, "#161B24", scale=1.5)
    # The native compositor flattens its cubic at this pixel. A circular clip
    # double-tints it, creating a dark speck along the 150% DPI silhouette.
    assert glass.getpixel((13, 9))[3] == 0
    assert glass.getpixel((14, 9))[3] == 255
    for x in (80, 227, 420, 725):
        assert glass.getpixel((x, 39)) == (22, 27, 36, 255)
    assert glass.getpixel((420, 0))[0] < 50
    reflected = ui_theme.reflection(glass, 420, 1.5, amount=0.)
    assert reflected.tobytes() == glass.tobytes()


def test_live_lens_updates_stop_on_unmap(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    user = Mock()
    def rect(_hwnd, bounds):
        bounds._obj.right, bounds._obj.bottom = 560, 52
        return True

    user.GetParent.return_value = 101
    user.GetWindowRect.side_effect = rect
    monkeypatch.setattr(ui_glass.ct, "windll", SimpleNamespace(user32=user), raising=False)
    monkeypatch.setattr(ui_glass, "_enabled", lambda: True)
    monkeypatch.setattr(ui_glass._local, "engine", object(), raising=False)
    factory = Mock()
    monkeypatch.setattr(ui_glass, "_Surface", factory)
    win, handlers = Mock(), {}
    win.bind.side_effect = lambda event, callback, **kw: handlers.update({event: callback})
    event = SimpleNamespace(widget=win)
    ui_glass.attach(win, 26, 24, .65, fill="#161B24")
    handlers["<Map>"](event)
    handlers["<Configure>"](event)
    factory.return_value.lens.tint.assert_called_once_with("#161B24", .65)
    assert win.after.call_count == 1
    handlers["<Unmap>"](event)
    win.after_cancel.assert_called_once_with(win.after.return_value)
    factory.return_value.close.assert_called_once()
    assert win.glass_surface is None


def test_glass_is_independent_of_system_theme_and_persists(tmp_path, monkeypatch):
    monkeypatch.setattr(miniskydive_win, "_win_settings_path", lambda: tmp_path / "settings.json")
    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client._rich_ui = False
    client._save_settings_fn = miniskydive_win._save_win_settings
    client.set_theme("glass")
    saved = miniskydive_win._load_saved_win_settings()
    assert saved["theme"] == "glass"
    for system in ("light", "dark"):
        monkeypatch.setattr(ui_theme, "detect_windows_theme", lambda: system)
        assert ui_theme.resolve_theme("auto") == system
        assert ui_theme.resolve_theme(saved["theme"]) == "glass"
        assert client._palette() == ui_theme.PALETTES["glass"]
        assert client._palette()["bar_bg"] == "#000000"
        assert set(client._palette()) == set(ui_theme.PALETTES[system])
    assert ui_i18n.tr("zh-CN", "opt_glass") == "纯液态玻璃"
    assert ui_i18n.tr("en", "opt_glass") == "Clear Glass"


def test_clear_glass_keeps_ink_opaque_and_matte_transparent():
    from PIL import Image

    frame = Image.new("RGBA", (80, 34), (0, 0, 0, 0))
    frame.paste((255, 255, 255, 0), (31, 10, 49, 25))
    frame.putpixel((16, 8), (5, 235, 110, 0))
    alpha = ui_glass._ink_alpha(frame)
    assert alpha.getpixel((0, 0)) == 0
    assert alpha.getpixel((33, 14)) == 255
    assert 0 < alpha.getpixel((30, 14)) < 255
    assert alpha.getpixel((16, 8)) >= 235


def test_switching_clear_glass_restores_opacity_and_releases_overlay(monkeypatch):
    from unittest.mock import Mock
    from types import SimpleNamespace

    user = Mock()
    user.GetParent.return_value = 101
    def get_rect(_owner, rect):
        rect._obj.right, rect._obj.bottom = 560, 52
        return True

    user.GetWindowRect.side_effect = get_rect
    monkeypatch.setattr(ui_glass.ct, "windll", SimpleNamespace(user32=user), raising=False)
    monkeypatch.setattr(ui_glass, "_enabled", lambda: True)
    monkeypatch.setattr(ui_glass._local, "engine", object(), raising=False)
    factory, ink = Mock(), Mock()
    factory.return_value.ink = None
    monkeypatch.setattr(ui_glass, "_Surface", factory)
    monkeypatch.setattr(ui_glass, "_Ink", ink)
    win = Mock()
    ui_glass.attach(win, 26, 24, .65, fill="#161B24")
    win.glass_sync()
    ui_glass.tint(win, "#000000", clear=True)
    assert win.glass_surface.ink == ink.return_value
    ink.assert_called_once_with(101, False, False)
    win.attributes.assert_called_with("-alpha", .055)
    ui_glass.tint(win, ui_theme.get_palette("light")["bar_bg"], opacity=.92)
    ink.return_value.close.assert_called_once()
    assert win.glass_surface.ink is None
    win.attributes.assert_called_with("-alpha", .92)
    ui_glass.tint(win, ui_theme.get_palette("dark")["bar_bg"], opacity=.65)
    win.attributes.assert_called_with("-alpha", .65)
    assert factory.call_count == 1


def test_light_theme_distinguishes_text_from_hint_and_lightens_bar():
    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.theme_pref = "light"
    palette = client._palette()
    for rgb in zip(*(ui_theme.hex_to_rgba(palette[name])[:3] for name in ("fg", "secondary", "muted", "bar_bg"))):
        assert 0 < rgb[0] < rgb[1] < rgb[2] < rgb[3]
    light_opacity = client._bar_opacity
    # The light theme should stay bright even with a black desktop underneath.
    for surface, alpha in (("bar_bg", light_opacity), ("caption_bg", light_opacity),
                           ("win_bg", client._window_opacity), ("sidebar_bg", client._window_opacity)):
        visible = ui_theme.blend_hex(palette[surface], "#000000", alpha)
        assert min(ui_theme.hex_to_rgba(visible)[:3]) >= 230
        assert alpha < 1
    client.theme_pref = "dark"
    client._palette()
    assert client._bar_opacity == .65 and client._window_opacity == .84


def test_caption_wrap_preserves_sentences_words_and_hard_breaks():
    from unittest.mock import Mock

    # Equal advances let us check break positions even on hosts without CJK fonts.
    font = Mock()
    font.getbbox.side_effect = lambda line: (0, 0, len(line), 1)
    wrap = ui_theme._caption_lines
    assert wrap("今天完成了三项任务，明天继续核对。", font, 12) == ["今天完成了三项任务，", "明天继续核对。"]
    assert len(wrap("完成工作后，明天继续核对清单。", font, 8)) == 2
    assert wrap("Start testing now", font, 10) == ["Start", "testing", "now"]
    assert wrap("A\n\nB", font, 10) == ["A", "", "B"]
    assert wrap("abcdefghij", font, 4) == ["abcd", "efgh", "ij"]
    lines = wrap("明天整理记录，完成。", font, 6)
    assert "".join(lines) == "明天整理记录，完成。"
    assert all(len(line) <= 6 and not line.startswith(("，", "。")) for line in lines)


def test_caption_ink_fits_available_width_and_renders_both_lines():
    for appearance in ("light", "dark", "glass"):
        color = ui_theme.get_palette(appearance)["fg"]
        for px in (16, 20, 24, 28, 32):
            line = ui_theme.typography("Hello", px, color, appearance=appearance)
            caption = ui_theme.typography("Hello\nHello", px, color, appearance=appearance, max_width=line.width)
            assert caption.width == line.width and caption.height > 2 * line.height
            alpha = caption.getchannel("A")
            assert alpha.crop((0, 0, line.width, line.height)).getbbox()
            assert alpha.crop((0, caption.height - line.height, line.width, caption.height)).getbbox()
            wrapped = ui_theme.typography("Hello " * 12, px, color, appearance=appearance, max_width=line.width * 3)
            assert wrapped.width <= line.width * 3 and wrapped.height > caption.height


def test_caption_refresh_updates_ink_without_resetting_click_through(monkeypatch):
    from unittest.mock import Mock, call
    from windows import ui_components

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.theme_pref = "glass"
    client.p = client._palette()
    client._sp = round
    client._bar_w = 560
    client._caption_win = client._reply_win = None
    client._floating_window = Mock()
    client._panel = Mock()
    client._label = Mock()
    client._show_card = Mock()
    client._hwnd_of = Mock(return_value=123)
    client._set_click_through = Mock()
    set_image = Mock()
    monkeypatch.setattr(ui_components, "_set_image", set_image)
    monkeypatch.setattr(ui_components, "sys", Mock(platform="win32"))
    client._show_rich_caption("First")
    win = client._caption_win
    assert win.bind.call_args.args[0] == "<Map>"
    win.bind.call_args.args[1](Mock(widget=win))
    first = set_image.call_args.args[1]
    client._show_rich_caption("Second\nLine")
    assert set_image.call_args.args[1].height > first.height
    assert client._caption_text.configure.call_args_list == [call(text="First"), call(text="Second\nLine")]
    client._floating_window.assert_called_once()
    client._set_click_through.assert_called_once_with(123)


def test_typography_keeps_ink_color_and_aligned_baselines():
    # Use ASCII here so this also runs on builders without Windows CJK fonts.
    for appearance in ("light", "dark", "glass"):
        color = ui_theme.get_palette(appearance)["muted"]
        for size in (12, 15, 23, 30):
            line = ui_theme.typography("MiniSkydive", size, color, appearance=appearance)
            cap = ui_theme.typography("Mini", size, color, appearance=appearance)
            assert line.height == cap.height
            assert line.width > cap.width
            assert line.getchannel("A").getbbox()
            assert line.getchannel("A").getpixel((0, 0)) == 0
            assert line.convert("RGB").getextrema() == tuple((c, c) for c in ui_theme.hex_to_rgba(color)[:3])


def test_typography_uses_static_fallback_without_variation_axes(monkeypatch):
    from unittest.mock import Mock
    font = Mock()
    font.set_variation_by_axes.side_effect = OSError("no variation axes")
    monkeypatch.setattr(ui_theme.ImageFont, "truetype", Mock(return_value=font))
    fallback = Mock()
    monkeypatch.setattr(ui_theme, "load_pil_font", fallback)
    for latin, mono in ((False, False), (True, False), (True, True)):
        result = ui_theme._text_face.__wrapped__(52, 620, latin, mono)
        assert result is fallback.return_value
        fallback.assert_called_with(52, bold=True, mono=mono, latin=latin)


def test_glass_text_shadow_is_local_and_does_not_wrap():
    from PIL import Image

    frame = Image.new("RGBA", (51, 51), (0, 0, 0, 0))
    frame.paste((255, 255, 255, 0), (24, 10, 27, 32))
    frame.paste((255, 255, 255, 0), (24, 47, 27, 51))
    alpha = ui_glass._ink_alpha(frame)
    assert alpha.getpixel((25, 0)) == 0
    assert alpha.getpixel((25, 17)) == 255
    assert alpha.getpixel((25, 32)) > alpha.getpixel((25, 9)) > 0
    assert alpha.getpixel((18, 17)) == 0


def test_enter_confirms_and_escape_declines_a_pending_confirmation():
    import queue
    from unittest.mock import Mock

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.p = ui_theme.get_palette("light")
    client.ui_language_pref = "en"
    client.ui_queue = queue.Queue()
    client._draft = Mock()
    client._draft.get.return_value = ""
    client._hide_confirm_prompt = Mock()
    client._on_stop_clicked = Mock()
    sent: list[dict] = []
    client._post_net = lambda kind, payload: bool(sent.append(payload) or True)

    client._confirm = {"reason": "irreversible", "detail": "del C:\\temp", "confirm_id": "abc123"}
    client._rich_submit_entry()
    assert client._confirm is None
    assert sent == [{"type": "safety.confirm_reply", "data": {"approved": True, "confirm_id": "abc123"}}]

    client._confirm = {"reason": "irreversible", "detail": "del C:\\temp", "confirm_id": "abc123"}
    client._on_escape_key()
    assert client._confirm is None
    assert sent[-1] == {"type": "safety.confirm_reply", "data": {"approved": False, "confirm_id": "abc123"}}
    client._on_stop_clicked.assert_not_called()

    # Enter answers a pending confirmation on its own, not only through the bar's submit handler.
    client._confirm = {"reason": "irreversible", "detail": "del C:\\temp", "confirm_id": "abc123"}
    assert client._on_enter_key() == "break"
    assert sent[-1] == {"type": "safety.confirm_reply", "data": {"approved": True, "confirm_id": "abc123"}}

    # With nothing pending the keys keep their old meaning.
    client._on_escape_key()
    client._on_stop_clicked.assert_called_once()
    client._on_enter_key()
    assert len(sent) == 3

    # A verdict the brain never received must not read as a refusal: keep the card up.
    client._post_net = lambda kind, payload: False
    client._hide_confirm_prompt.reset_mock()
    client._confirm = {"reason": "irreversible", "detail": "del C:\\temp", "confirm_id": "abc123"}
    assert client._answer_confirmation(True) is True
    assert client._confirm is not None
    client._hide_confirm_prompt.assert_not_called()
    kind, payload = client.ui_queue.get_nowait()
    assert kind == "warn"
    assert "disconnected" in payload


def test_holding_the_push_to_talk_key_shows_recording_while_live_is_paused():
    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.p = ui_theme.get_palette("light")
    client.ui_language_pref = "en"
    client.live_on = False
    client.tasks_history = []
    assert client._status_visual("Paused")[3] is False
    client._ptt_held = True
    text, _accent, busy, wave = client._status_visual("Paused")
    assert (text, busy, wave) == ("RECORDING", False, True)


def test_push_to_talk_closes_the_press_without_a_running_microphone():
    import queue
    import threading

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.stop_flag = threading.Event()
    client.ui_queue = queue.Queue()
    client._ptt_lock = threading.Lock()
    client._user_stopped = False
    client._ptt_held = False
    client._ptt_gen = 0
    client._ptt_sent_begin = client._ptt_sent_end = False
    client._ptt_end_posted = False
    client._wake_mic_event = lambda: None
    # Without a network loop there is no microphone loop either, so nothing else can close it.
    client.net_loop = None
    client.out_queue = None
    sent: list[str] = []
    client._post_net = lambda kind, payload: bool(sent.append(payload["type"]) or True)
    client._post_ptt_begin = lambda _gen: bool(sent.append("input.audio.begin") or True)

    client._on_ptt_press()
    client._on_ptt_release()
    assert sent == ["input.audio.begin", "input.audio.end"]
    assert client.ui_queue.get_nowait() == ("ptt", True)
    assert client.ui_queue.get_nowait() == ("ptt", False)


def test_the_release_fallback_never_closes_a_press_twice():
    import asyncio
    import queue
    import threading

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.stop_flag = threading.Event()
    client.ui_queue = queue.Queue()
    client._ptt_lock = threading.Lock()
    client._ptt_held = False
    client._ptt_gen = 1
    client._ptt_sent_begin = True
    client._ptt_sent_end = False
    client._ptt_end_posted = False

    async def check():
        client.net_loop = asyncio.get_running_loop()
        client.out_queue = asyncio.Queue()

        # The microphone path closes the press first, so the fallback must stay silent.
        task = asyncio.create_task(client._close_ptt_press_later(1))
        await asyncio.sleep(0.05)
        client._ptt_sent_end = True
        await task
        assert client.out_queue.empty()

        # Nothing else closed it, so the fallback has to.
        client._ptt_sent_end = False
        await asyncio.wait_for(client._close_ptt_press_later(1), timeout=3.0)
        kind, payload = client.out_queue.get_nowait()
        assert (kind, payload["type"]) == ("json", "input.audio.end")
        assert client.out_queue.empty()

        # A fallback scheduled for the previous press must not close the press that replaced it.
        client._ptt_gen = 2
        client._ptt_sent_begin = True
        client._ptt_sent_end = False
        await asyncio.wait_for(client._close_ptt_press_later(1), timeout=3.0)
        assert client.out_queue.empty()

    asyncio.run(check())


def test_hold_to_talk_polls_the_real_key_state(monkeypatch):
    import ctypes
    import threading
    import time
    from types import SimpleNamespace

    from windows import hold_to_talk

    down = threading.Event()
    calls: list[str] = []

    class FakeUser32:
        def GetAsyncKeyState(self, vk):
            assert vk == hold_to_talk.KEYS["rctrl"][0]
            return 0x8000 if down.is_set() else 0

    monkeypatch.setattr(hold_to_talk.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=FakeUser32()), raising=False)

    ptt = hold_to_talk.HoldToTalk(
        "rctrl",
        on_press=lambda: calls.append("press"),
        on_release=lambda: calls.append("release"),
        poll_s=0.005,
    )
    ptt.start()
    try:
        assert ptt.held is False
        down.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not calls:
            time.sleep(0.01)
        assert calls == ["press"], f"holding the key must fire exactly one press, got {calls}"
        assert ptt.held is True

        down.clear()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(calls) < 2:
            time.sleep(0.01)
        assert calls == ["press", "release"], f"releasing the key must fire exactly one release, got {calls}"
        assert ptt.held is False
    finally:
        ptt.stop()

    # Switching the key off while it is held must not leave a press open forever.
    down.set()
    ptt2 = hold_to_talk.HoldToTalk("rctrl", on_press=lambda: calls.append("press"),
                                  on_release=lambda: calls.append("release"), poll_s=0.005)
    ptt2.start()
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not ptt2.held:
            time.sleep(0.01)
        assert ptt2.held is True
        ptt2.set_key("off")
        assert calls[-1] == "release"
        assert ptt2.held is False
    finally:
        ptt2.stop()


def test_mic_level_meter_maps_silence_and_loudness():
    assert miniskydive_win._pcm_level(b"") == 0.0
    assert miniskydive_win._pcm_level(b"\x00\x00" * 480) == 0.0
    loud = miniskydive_win._pcm_level(b"\xff\x7f" * 480)
    quiet = miniskydive_win._pcm_level(b"\x40\x00" * 480)
    assert 0.0 < quiet < loud
    assert loud > 0.9


def test_a_new_press_closes_the_press_it_replaces_before_opening_its_own():
    import queue
    import threading

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.stop_flag = threading.Event()
    client.ui_queue = queue.Queue()
    client._ptt_lock = threading.Lock()
    client._user_stopped = False
    client._ptt_held = False
    client._ptt_gen = 4
    client._ptt_sent_begin = True
    client._ptt_begin_queued = True
    client._ptt_sent_end = True  # claimed by the microphone path...
    client._ptt_end_posted = False  # ...but never put on the wire
    client._wake_mic_event = lambda: None
    sent: list[str] = []

    class _Loop:
        def is_closed(self) -> bool:
            return False

        def call_soon_threadsafe(self, fn, *args):
            fn(*args)

    class _OutQueue:
        def put_nowait(self, item) -> None:
            sent.append(item[1]["type"])

    client.net_loop = _Loop()
    client.out_queue = _OutQueue()
    client._post_net = lambda kind, payload: bool(sent.append(payload["type"]) or True)

    client._on_ptt_press()
    assert sent == ["input.audio.end", "input.audio.begin"], (
        "the press it replaces must be closed first, or the brain swallows its audio into the new one"
    )

    # A press that already reached the wire must not get a second `end` that would close the new one.
    client._ptt_held = False
    client._ptt_sent_begin = True
    client._ptt_sent_end = False
    client._ptt_end_posted = True
    sent.clear()
    client._on_ptt_press()
    assert sent == ["input.audio.begin"]


def test_a_press_marks_everything_captured_before_it_as_stale():
    import queue
    import threading

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.stop_flag = threading.Event()
    client.ui_queue = queue.Queue()
    client._ptt_lock = threading.Lock()
    client._user_stopped = False
    client._ptt_held = False
    client._ptt_gen = 4
    client._ptt_sent_begin = False
    client._ptt_begin_queued = False
    client._ptt_sent_end = False
    client._ptt_end_posted = False
    client._ptt_no_signal_warned = False
    client._wake_mic_event = lambda: None
    queued: list[tuple[str, bool]] = []

    class _Loop:
        def is_closed(self) -> bool:
            return False

        def call_soon_threadsafe(self, fn, *args):
            fn(*args)

    class _OutQueue:
        def put_nowait(self, item) -> None:
            queued.append((item[1]["type"], client._ptt_begin_queued))

    client.net_loop = _Loop()
    client.out_queue = _OutQueue()

    client._on_ptt_press()
    assert client._ptt_gen == 5, (
        "a press must make every block captured before it stale, or the brain files them under it"
    )
    assert queued == [("input.audio.begin", False)], (
        "audio captured for this press must stay back until its `begin` is really queued"
    )
    assert client._ptt_begin_queued is True

    # Releasing must not: the tail the microphone still holds belongs to this press.
    client.net_loop = None
    sent: list[str] = []
    client._post_net = lambda kind, payload: bool(sent.append(payload["type"]) or True)
    client._on_ptt_release()
    assert client._ptt_gen == 5
    assert sent == ["input.audio.end"], sent


def test_a_verdict_for_a_gone_card_never_dismisses_the_one_on_screen():
    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client._confirm = {"reason": "delete", "confirm_id": "live-id"}
    assert client._confirm_resolved_matches({"confirm_id": "live-id", "approved": True}) is True
    assert client._confirm_resolved_matches({"confirm_id": "dead-id", "stale": True}) is False
    # A brain that sends no id at all must keep working.
    assert client._confirm_resolved_matches({"approved": False}) is True
    # A card that carries no id cannot be told apart, so it stays dismissible.
    client._confirm = {"reason": "delete"}
    assert client._confirm_resolved_matches({"confirm_id": "dead-id", "stale": True}) is True
    client._confirm = None
    assert client._confirm_resolved_matches({"confirm_id": "dead-id", "stale": True}) is True


def test_a_confirmation_card_clears_itself_when_its_deadline_passes():
    import queue
    import threading
    import time
    from unittest.mock import Mock

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.ui_queue = queue.Queue()
    client.stop_flag = threading.Event()
    client.stop_flag.set()  # never reschedule the tick
    client.ui_language_pref = "en"
    client._rich_ui = False
    client._first_run_prompted = True
    client._ptt_held = False
    client._ink_items = []
    client._cursor_item_ids = []
    client._caption_ids = []
    client._caption_win = None
    client._caption_expiry = 0.0
    client._last_exclusion_sweep = None
    client.canvas = Mock()
    client.root = Mock()
    client._hide_confirm_prompt = Mock()
    client._show_caption = Mock()
    client._refresh_overlay_platform_mask = Mock()

    client._show_confirm_prompt(
        {"reason": "delete", "detail": "del C:\\temp", "timeout_s": 5, "confirm_id": "abc123"}
    )
    assert client._confirm["confirm_id"] == "abc123"
    assert client._confirm_deadline > time.monotonic()

    # Inside its own window the card stays up.
    client._ui_tick()
    assert client._confirm is not None
    client._hide_confirm_prompt.assert_not_called()

    # The brain denies on silence, so a card nobody answered has to clear itself.
    client._confirm_deadline = time.monotonic() - 1.0
    client._ui_tick()
    assert client._confirm is None
    client._hide_confirm_prompt.assert_called_once()
    kind, payload = client.ui_queue.get_nowait()
    assert kind == "say" and "timed out" in payload


def test_the_voice_self_test_holds_the_microphone_while_it_records(monkeypatch):
    import json
    import queue
    import sys as _sys

    import numpy as np

    client = miniskydive_win.MiniSkydiveWindowsClient.__new__(miniskydive_win.MiniSkydiveWindowsClient)
    client.ui_queue = queue.Queue()
    client.ui_language_pref = "en"
    client._http_base = lambda: "http://127.0.0.1:8790"
    client._resolve_mic_device = lambda: (None, "default")
    client._voice_test_active = False

    flag_during_recording: list[bool] = []

    class FakeSoundDevice:
        @staticmethod
        def rec(frames, **_kw):
            flag_during_recording.append(client._voice_test_active)
            return np.zeros((frames, 1), dtype="int16")

        @staticmethod
        def wait():
            pass

    monkeypatch.setitem(_sys.modules, "sounddevice", FakeSoundDevice)

    class FakeResponse:
        def __init__(self, payload):
            self._payload = payload

        def read(self):
            return json.dumps(self._payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class FakeOpener:
        def open(self, target, timeout=None):
            url = getattr(target, "full_url", str(target))
            if "status" in url:
                return FakeResponse({"asr": {"mode": "local", "model_ready": True}})
            return FakeResponse({"text": "你好", "rms_dbfs": -20.0})

    monkeypatch.setattr(miniskydive_win, "_NO_PROXY_OPENER", FakeOpener())
    client._run_voice_self_test()

    assert flag_during_recording == [True], "the live microphone must stay closed while the self-test records"
    assert client._voice_test_active is False, "the flag has to be released again"
    kinds = [client.ui_queue.get_nowait()[0] for _ in range(client.ui_queue.qsize())]
    assert kinds.count("say") == 2, f"the self-test must report that it ran and what it heard: {kinds}"
