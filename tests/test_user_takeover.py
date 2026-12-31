"""User takeover: real input from the user must stop the agent at once, and the safety gate must
judge the control the click really lands on.

Nothing here installs an OS hook or touches the desktop: hooks are only ever installed by
`UserActivity.start()`, which these tests drive against fake listener modules.
"""
from __future__ import annotations

import asyncio
import sys
import time
from types import SimpleNamespace

import pytest

from skydive_agent.actions import windows_executor as wxe
from skydive_agent.actions.parser import parse_action_line
from skydive_agent.actions.risk import ElementInfo
from skydive_agent.types import ScreenFrame
from windows import user_activity as ua_mod
from windows.miniskydive_win import MiniSkydiveWindowsClient, _HeadlessTkStub
from windows.user_activity import UserActivity


# ---------------------------------------------------------------------------------------------
# UserActivity: injected input is not user input
# ---------------------------------------------------------------------------------------------
def test_the_agents_own_injected_input_is_never_mistaken_for_the_user():
    seen: list[str] = []
    act = UserActivity(on_mouse=lambda: seen.append("mouse"), on_key=lambda: seen.append("key"))

    assert act.note_mouse(10, 10, True) is False
    assert act.note_key("a", True) is False

    assert seen == []
    assert act.last_mouse_at == 0.0
    assert act.last_key_at == 0.0


def test_a_desk_twitch_does_not_count_but_a_real_move_does():
    seen: list[str] = []
    act = UserActivity(on_mouse=lambda: seen.append("mouse"), move_threshold_px=3)

    assert act.note_mouse(100, 100) is False  # the first event only sets the baseline
    assert act.note_mouse(101, 100) is False  # 1 px jitter
    assert act.note_mouse(103, 100) is True  # 3 px away from where it started

    assert seen == ["mouse"]


def test_a_slow_drag_adds_up_instead_of_being_dismissed_as_jitter():
    # A high-polling-rate mouse or a slow hand emits many tiny deltas: every one of them counts
    # towards the threshold, or the user is never seen moving at all.
    seen: list[str] = []
    act = UserActivity(on_mouse=lambda: seen.append("mouse"), move_threshold_px=3)

    act.note_mouse(100, 100)  # baseline
    for step in (1, 2, 3):
        act.note_mouse(100 + step, 100)

    assert seen == ["mouse"]


def test_a_real_click_or_scroll_counts_even_without_movement():
    seen: list[str] = []
    act = UserActivity(on_mouse=lambda: seen.append("mouse"), move_threshold_px=3)

    assert act.note_mouse(100, 100) is False  # baseline
    assert act.note_mouse(100, 100, force=True) is True
    assert seen == ["mouse"]


def test_the_hold_to_talk_key_is_not_a_takeover():
    seen: list[str] = []
    act = UserActivity(on_key=lambda: seen.append("key"), ignore_key=lambda key: key == "rctrl")

    assert act.note_key("rctrl") is False
    assert act.note_key("a") is True

    assert seen == ["key"]
    assert act.last_key_at > 0.0


def test_clearing_forgets_recorded_activity():
    act = UserActivity()
    act.note_mouse(10, 10)
    act.note_key("a")

    act.clear()

    assert act.last_mouse_at == 0.0
    assert act.last_key_at == 0.0
    # A position from before the clear must not turn the next small move into a takeover.
    assert act.note_mouse(14, 10) is False
    assert act.last_mouse_at == 0.0


def test_a_failing_callback_never_reaches_the_hook_thread():
    # pynput stops a listener for good when its callback raises.
    def boom() -> None:
        raise RuntimeError("callback blew up")

    act = UserActivity(on_mouse=boom)

    assert act.note_mouse(10, 10, force=True) is True


def test_start_without_pynput_reports_unavailable_and_installs_nothing(monkeypatch):
    monkeypatch.setattr(ua_mod, "_import_pynput", lambda: None)
    act = UserActivity()

    assert act.start() is False
    assert act.available is False
    assert act._listeners == []


def test_start_wires_the_listeners_and_drops_injected_events(monkeypatch):
    created: list[object] = []

    class _FakeListener:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.daemon = False
            self.started = False
            created.append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.started = False

        def is_alive(self):
            return self.started

    monkeypatch.setattr(
        ua_mod,
        "_import_pynput",
        lambda: (SimpleNamespace(Listener=_FakeListener), SimpleNamespace(Listener=_FakeListener)),
    )
    seen: list[str] = []
    act = UserActivity(on_mouse=lambda: seen.append("mouse"), on_key=lambda: seen.append("key"))

    assert act.start() is True
    try:
        assert act.available is True
        mouse_listener, key_listener = created
        assert mouse_listener.started and key_listener.started
        assert set(mouse_listener.kwargs) == {"on_move", "on_click", "on_scroll"}
        assert set(key_listener.kwargs) == {"on_press"}

        mouse_listener.kwargs["on_move"](10, 10, False)  # baseline
        mouse_listener.kwargs["on_move"](400, 400, False)  # the user's real move
        mouse_listener.kwargs["on_move"](900, 900, True)  # the agent's own pointer move
        key_listener.kwargs["on_press"]("a", False)
        key_listener.kwargs["on_press"]("b", True)  # the agent's own keystroke

        assert seen == ["mouse", "key"]
    finally:
        act.stop()
    assert act.available is False


# ---------------------------------------------------------------------------------------------
# Client policy: the user wins the moment they touch the mouse or the keyboard
# ---------------------------------------------------------------------------------------------
def _client(monkeypatch) -> tuple[MiniSkydiveWindowsClient, list[dict]]:
    client = MiniSkydiveWindowsClient(
        "ws://127.0.0.1:8790/v1/session",
        tk_module=_HeadlessTkStub,
        owns_backend=False,
    )
    posted: list[dict] = []

    def _post_net(kind, payload):
        posted.append(payload)
        return True

    monkeypatch.setattr(client, "_post_net", _post_net)
    return client, posted


def test_real_mouse_input_while_the_agent_acts_stops_it_at_once(monkeypatch):
    client, posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})

    client._on_user_mouse()

    assert client._user_stopped is True
    assert client.executor.abort_check() is True
    assert [p["type"] for p in posted] == ["computer.input.nack"]
    assert posted[0]["data"]["scope"] == "user_takeover"


def test_real_typing_while_the_agent_acts_stops_it_too(monkeypatch):
    client, posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})

    client._on_user_key()

    assert client._user_stopped is True
    assert [p["type"] for p in posted] == ["computer.input.nack"]


def test_input_while_the_agent_is_idle_stops_nothing(monkeypatch):
    client, posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "done"})

    client._on_user_mouse()

    assert client._user_stopped is False
    assert posted == []


def test_a_stop_is_sent_once_and_holds_until_a_new_task(monkeypatch):
    client, posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})
    client._on_user_mouse()
    client._on_user_mouse()
    client._on_user_key()

    assert len(posted) == 1

    # Updates about the same task must not hand the pointer back while the user still has it.
    client._on_task_updated({"task_id": 1, "state": "active"})
    assert client._user_stopped is True

    client._on_task_updated({"task_id": 2, "state": "active"})
    assert client._user_stopped is False


def test_answering_a_confirmation_card_is_not_a_takeover(monkeypatch):
    client, posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})
    cleared: list[int] = []
    client._user_activity = SimpleNamespace(clear=lambda: cleared.append(1))

    client._confirm = {"confirm_id": "c1"}
    client._on_user_key()
    assert client._user_stopped is False

    # The verdict has just left; the key press that produced it must not block the approved action.
    client._confirm = None
    client._confirm_answered_at = time.monotonic()
    client._on_user_key()
    assert client._user_stopped is False

    client._confirm_answered_at = time.monotonic() - 5.0
    client._on_user_mouse()
    assert client._user_stopped is True

    assert posted and posted[0]["type"] == "computer.input.nack"
    assert len(cleared) == 2


def test_the_real_hold_to_talk_filter_keeps_the_talk_key_out_of_the_takeover(monkeypatch):
    from pynput.keyboard import Key

    client, _posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})
    client._ptt_key = "rctrl"
    act = UserActivity(on_key=client._on_user_key, ignore_key=client._is_ptt_key)

    assert act.note_key(Key.ctrl_r) is False  # talking to the agent is not taking over
    assert client._user_stopped is False

    assert act.note_key("a") is True
    assert client._user_stopped is True


def test_a_dead_hook_is_noticed_and_reported():
    class _DeadListener:
        def is_alive(self) -> bool:
            return False

    class _StopAfterOnePass:
        def __init__(self) -> None:
            self.calls = 0

        def wait(self, _timeout: float) -> bool:
            self.calls += 1
            return self.calls > 1

    act = UserActivity()
    act._listeners = [_DeadListener()]
    act.available = True
    act._stopping = _StopAfterOnePass()  # type: ignore[assignment]

    act._watch_health()

    assert act.available is False


def test_the_hold_to_talk_key_is_recognised_however_pynput_names_it(monkeypatch):
    from pynput.keyboard import Key

    client, _posted = _client(monkeypatch)

    client._ptt_key = "ralt"
    assert client._is_ptt_key(Key.alt_r) is True
    assert client._is_ptt_key(Key.alt_gr) is True  # same virtual key, different enum member
    assert client._is_ptt_key(Key.alt) is False
    assert client._is_ptt_key(Key.ctrl_r) is False

    client._ptt_key = "rctrl"
    assert client._is_ptt_key(Key.ctrl_r) is True
    assert client._is_ptt_key(Key.ctrl) is False


def test_answering_a_card_arms_the_grace_before_the_card_goes_away(monkeypatch):
    client, _posted = _client(monkeypatch)
    client._confirm = {"confirm_id": "c1"}
    armed: list[float] = []

    def _hide() -> None:
        # Hiding the card (Tk destroy + re-layout) is slow enough for an auto-repeated Enter to
        # arrive inside the gap, and that key must not block the action the card just approved.
        armed.append(client._confirm_answered_at)
        client._on_user_key()

    monkeypatch.setattr(client, "_hide_confirm_prompt", _hide)

    assert client._answer_confirmation(True) is True

    assert armed and armed[0] > 0.0
    assert client._user_stopped is False


def test_a_stopped_client_refuses_every_command(monkeypatch):
    client, _posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})
    client._on_user_mouse()

    result = asyncio.run(client._run_wire_item({"cmd_id": "c1", "line": "click 100 200"}, None))

    assert result["ok"] is False
    assert result["error"] == "user_takeover"


# ---------------------------------------------------------------------------------------------
# Executor: no input at all once the user has taken over, and gate == click
# ---------------------------------------------------------------------------------------------
def _fake_windows(monkeypatch) -> None:
    monkeypatch.setattr(wxe.sys, "platform", "win32")
    monkeypatch.setattr(wxe, "enable_windows_dpi_awareness", lambda: None)
    monkeypatch.setattr(wxe, "get_windows_primary_bounds", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(wxe, "get_windows_virtual_bounds", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(wxe, "check_windows_uipi_target", lambda tx=None, ty=None: (True, ""))


def _recording_executor(**kwargs) -> tuple[wxe.WindowsExecutor, list]:
    ex = wxe.WindowsExecutor(coord_space="pixel", verify_clicks=False, invoke_fallback=False, **kwargs)
    sent: list = []
    ex._send_inputs = lambda items: sent.append(len(items))
    ex._move_abs = lambda px, py: sent.append(("move", px, py))
    return ex, sent


def test_a_takeover_stops_a_click_before_any_input_is_injected(monkeypatch):
    _fake_windows(monkeypatch)
    ex, sent = _recording_executor(uia_snap=False)
    ex.abort_check = lambda: True

    res = asyncio.run(ex.execute(parse_action_line("click 300 400"), None))

    assert res.ok is False
    assert res.error == "user_takeover"
    assert sent == []


def test_a_takeover_stops_typing_mid_string(monkeypatch):
    # The user starts typing while the agent is half way through a long string.
    _fake_windows(monkeypatch)
    ex, sent = _recording_executor(uia_snap=False)
    calls = {"n": 0}

    def _abort() -> bool:
        calls["n"] += 1
        return calls["n"] > 2  # let it start, then take over during the second chunk

    ex.abort_check = _abort

    res = asyncio.run(ex.execute(parse_action_line("type " + "x" * 300), None))

    assert res.ok is False
    assert res.error == "user_takeover"
    assert len(sent) == 1  # one 64-event chunk went out, the rest never did


def test_a_takeover_during_snapping_still_stops_the_click(monkeypatch):
    # Snapping can take tens of milliseconds, and that is exactly when a user grabs the mouse.
    _fake_windows(monkeypatch)
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    ex, sent = _recording_executor(uia_snap=True)
    calls = {"n": 0}

    def _abort() -> bool:
        calls["n"] += 1
        return calls["n"] > 1  # the first check passes, the user takes over while snapping

    ex.abort_check = _abort
    monkeypatch.setattr(wxe, "_snap_click_point", lambda *_a, **_kw: None)

    res = asyncio.run(ex.execute(parse_action_line("click 300 400"), frame))

    assert res.ok is False
    assert res.error == "user_takeover"
    assert sent == []


def test_a_takeover_between_the_click_and_the_invoke_retry_stops_it(monkeypatch):
    from skydive_agent.actions import uia_snap

    _fake_windows(monkeypatch)
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    ex = wxe.WindowsExecutor(coord_space="pixel", verify_clicks=True, invoke_fallback=True, uia_snap=True)
    ex._send_inputs = lambda items: None
    ex._move_abs = lambda px, py: None
    ex.gate_point = (700, 800)
    calls = {"n": 0}

    def _abort() -> bool:
        calls["n"] += 1
        return calls["n"] > 3  # the click already went out; the retry must not

    ex.abort_check = _abort
    monkeypatch.setattr(wxe, "_snap_click_point", lambda *_a, **_kw: pytest.fail("must not snap"))
    monkeypatch.setattr(wxe, "_verify_region", lambda px, py, bounds: (px - 10, py - 10, 20, 20))
    monkeypatch.setattr(wxe, "_grab_region_bgra", lambda *_a: b"before")
    monkeypatch.setattr(wxe, "_foreground_hwnd", lambda: 4321)
    monkeypatch.setattr(wxe, "_verify_click", lambda *_a, **_kw: (False, 1.0))
    monkeypatch.setattr(uia_snap, "handle_at_point", lambda px, py, **_kw: 42)
    monkeypatch.setattr(uia_snap, "element_has_invoke", lambda handle, **_kw: True)
    invoked: list[int] = []
    monkeypatch.setattr(uia_snap, "invoke_element", lambda handle, **_kw: invoked.append(handle) or True)

    res = asyncio.run(ex.execute(parse_action_line("click 300 400"), frame))

    assert res.ok is False
    assert res.error == "user_takeover"
    assert invoked == []


def test_a_takeover_while_the_click_is_being_verified_stops_the_button(monkeypatch):
    # The pointer has moved and the pre-click region has been grabbed: the button is the last
    # thing that can still be withheld, and it must be.
    _fake_windows(monkeypatch)
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    ex = wxe.WindowsExecutor(coord_space="pixel", verify_clicks=True, invoke_fallback=False, uia_snap=False)
    sent: list = []
    ex._send_inputs = lambda items: sent.append(len(items))
    ex._move_abs = lambda px, py: sent.append(("move", px, py))
    calls = {"n": 0}

    def _abort() -> bool:
        calls["n"] += 1
        return calls["n"] > 2  # top of the command, after resolving, then before the button

    ex.abort_check = _abort
    monkeypatch.setattr(wxe, "_verify_region", lambda px, py, bounds: (px - 10, py - 10, 20, 20))
    monkeypatch.setattr(wxe, "_grab_region_bgra", lambda *_a: b"before")
    monkeypatch.setattr(wxe, "_foreground_hwnd", lambda: 4321)

    res = asyncio.run(ex.execute(parse_action_line("click 300 400"), frame))

    assert res.ok is False
    assert res.error == "user_takeover"
    assert [s for s in sent if not isinstance(s, tuple)] == []  # no button event went out


def test_a_takeover_between_the_two_clicks_of_a_double_click_stops_it(monkeypatch):
    _fake_windows(monkeypatch)
    ex, sent = _recording_executor(uia_snap=False)
    calls = {"n": 0}

    def _abort() -> bool:
        calls["n"] += 1
        return calls["n"] > 3  # the first click already went out; the second must not

    ex.abort_check = _abort

    res = asyncio.run(ex.execute(parse_action_line("double_click 300 400"), None))

    assert res.ok is False
    assert res.error == "user_takeover"
    assert [s for s in sent if not isinstance(s, tuple)] == [2]  # exactly one click


def test_a_takeover_before_a_drag_presses_nothing(monkeypatch):
    _fake_windows(monkeypatch)
    ex, sent = _recording_executor(uia_snap=False)
    calls = {"n": 0}

    def _abort() -> bool:
        calls["n"] += 1
        return calls["n"] > 1  # the user grabs the mouse while the drag is being set up

    ex.abort_check = _abort

    res = asyncio.run(ex.execute(parse_action_line("drag 100 100 400 400"), None))

    assert res.ok is False
    assert res.error == "user_takeover"
    assert [s for s in sent if not isinstance(s, tuple)] == []  # nothing was pressed


def test_a_takeover_before_a_stroke_presses_nothing(monkeypatch):
    _fake_windows(monkeypatch)
    ex, sent = _recording_executor(uia_snap=False)
    calls = {"n": 0}

    def _abort() -> bool:
        calls["n"] += 1
        return calls["n"] > 1

    ex.abort_check = _abort

    res = asyncio.run(ex.execute(parse_action_line("stroke 100 100 200 200 300 300"), None))

    assert res.ok is False
    assert res.error == "user_takeover"
    assert [s for s in sent if not isinstance(s, tuple)] == []


def test_a_takeover_before_a_scroll_sends_no_wheel_event(monkeypatch):
    _fake_windows(monkeypatch)
    ex, sent = _recording_executor(uia_snap=False)
    calls = {"n": 0}

    def _abort() -> bool:
        calls["n"] += 1
        return calls["n"] > 1

    ex.abort_check = _abort

    res = asyncio.run(ex.execute(parse_action_line("scroll 300 400 0 300"), None))

    assert res.ok is False
    assert res.error == "user_takeover"
    assert [s for s in sent if not isinstance(s, tuple)] == []


def test_a_takeover_mid_hotkey_releases_the_keys_already_pressed(monkeypatch):
    _fake_windows(monkeypatch)
    ex, sent = _recording_executor(uia_snap=False)
    calls = {"n": 0}

    def _abort() -> bool:
        calls["n"] += 1
        return calls["n"] > 2  # after the first key went down

    ex.abort_check = _abort

    res = asyncio.run(ex.execute(parse_action_line("hotkey ctrl+shift+s"), None))

    assert res.ok is False
    assert res.error == "user_takeover"
    assert len(sent) == 2  # one key down, and the `finally` released it again


def test_a_button_release_is_never_refused_and_never_moves_the_pointer(monkeypatch):
    # Refusing it would leave the button the agent pressed earlier stuck down; moving the pointer
    # to the release point would yank it out of the user's hand.
    _fake_windows(monkeypatch)
    ex, sent = _recording_executor(uia_snap=False)
    ex.abort_check = lambda: True

    res = asyncio.run(ex.execute(parse_action_line("mouse_up 300 400"), None))

    assert res.ok is True
    assert sent == [1]  # one release event, no pointer move


def test_the_gate_probes_the_point_the_click_really_lands_on(monkeypatch):
    _fake_windows(monkeypatch)
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    cmd = parse_action_line("click 300 400")
    ex, sent = _recording_executor(uia_snap=True)

    snap_calls: list[tuple[int, int]] = []

    def _fake_snap(px, py, *, bounds, enabled, max_shift_px=wxe.UIA_SNAP_MAX_SHIFT_PX):
        snap_calls.append((px, py))
        return SimpleNamespace(
            snapped=True, x=px + 20, y=py + 10, raw_x=px, raw_y=py, handle=-1,
            name="Delete", rect=None, invoke=False, reason="", cost_ms=0.0,
        )

    probed: list[tuple[int, int]] = []

    def _fake_probe(px, py):
        probed.append((px, py))
        return ElementInfo(name="Delete", control_type="Button")

    monkeypatch.setattr(wxe, "_snap_click_point", _fake_snap)
    monkeypatch.setattr(wxe, "probe_physical_point", _fake_probe)

    element = ex.probe_element(cmd, frame)
    res = asyncio.run(ex.execute(cmd, frame))

    assert element is not None and element.name == "Delete"
    assert probed == [(320, 410)]  # the snapped point, not the raw one the model asked for
    assert res.ok is True
    assert ("move", 320, 410) in sent  # the click lands exactly where the gate looked
    assert len(snap_calls) == 1  # one snap, shared by the gate and the click


def test_a_stale_resolution_is_never_reused_for_another_point(monkeypatch):
    _fake_windows(monkeypatch)
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    ex, sent = _recording_executor(uia_snap=True)

    def _fake_snap(px, py, *, bounds, enabled, max_shift_px=wxe.UIA_SNAP_MAX_SHIFT_PX):
        return SimpleNamespace(snapped=True, x=px + 5, y=py + 5, raw_x=px, raw_y=py, handle=-1,
                               name="", rect=None, invoke=False, reason="", cost_ms=0.0)

    monkeypatch.setattr(wxe, "_snap_click_point", _fake_snap)
    monkeypatch.setattr(wxe, "probe_physical_point", lambda px, py: None)

    ex.probe_element(parse_action_line("click 300 400"), frame)
    asyncio.run(ex.execute(parse_action_line("click 700 800"), frame))

    assert ("move", 705, 805) in sent


def test_the_resolved_pointer_is_exposed_for_the_wire_hand_off(monkeypatch):
    _fake_windows(monkeypatch)
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    ex, _sent = _recording_executor(uia_snap=True)

    monkeypatch.setattr(
        wxe,
        "_snap_click_point",
        lambda px, py, **_kw: SimpleNamespace(
            snapped=True, x=px + 20, y=py + 10, raw_x=px, raw_y=py, handle=-1,
            name="", rect=None, invoke=False, reason="", cost_ms=0.0,
        ),
    )
    monkeypatch.setattr(wxe, "probe_physical_point", lambda px, py: None)

    assert ex.resolved_pointer is None

    ex.probe_element(parse_action_line("click 300 400"), frame)
    assert ex.resolved_pointer == ("click", 300, 400, 320, 410)

    # A later probe of something else must never leave the previous resolution readable.
    ex.probe_element(parse_action_line("move 10 10"), frame)
    assert ex.resolved_pointer is None


def test_a_gate_point_is_clicked_verbatim_without_snapping_again(monkeypatch):
    # The brain gates in its own process and sends the point it judged: the client must not
    # snap again and land on something the gate never looked at.
    _fake_windows(monkeypatch)
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    ex, sent = _recording_executor(uia_snap=True)
    ex.gate_point = (700, 800)

    def _boom(*_a, **_kw):
        raise AssertionError("the client must not snap a point the gate already resolved")

    monkeypatch.setattr(wxe, "_snap_click_point", _boom)

    res = asyncio.run(ex.execute(parse_action_line("click 300 400"), frame))

    assert res.ok is True
    assert ("move", 700, 800) in sent


def test_a_gate_point_click_that_changes_nothing_retries_invoke_on_that_point(monkeypatch):
    # The brain's snap handle cannot cross processes, so the client re-reads the control under
    # the point it clicked - never a neighbour - before retrying with Invoke().
    from skydive_agent.actions import uia_snap

    _fake_windows(monkeypatch)
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    ex = wxe.WindowsExecutor(coord_space="pixel", verify_clicks=True, invoke_fallback=True, uia_snap=True)
    sent: list = []
    ex._send_inputs = lambda items: sent.append(len(items))
    ex._move_abs = lambda px, py: sent.append(("move", px, py))
    ex.gate_point = (700, 800)

    monkeypatch.setattr(wxe, "_snap_click_point", lambda *_a, **_kw: pytest.fail("must not snap"))
    monkeypatch.setattr(wxe, "_verify_region", lambda px, py, bounds: (px - 10, py - 10, 20, 20))
    monkeypatch.setattr(wxe, "_grab_region_bgra", lambda *_a: b"before")
    monkeypatch.setattr(wxe, "_foreground_hwnd", lambda: 4321)
    monkeypatch.setattr(wxe, "_verify_click", lambda *_a, **_kw: (False, 1.0))

    handled: list[tuple[int, int]] = []
    invoked: list[int] = []
    monkeypatch.setattr(uia_snap, "handle_at_point", lambda px, py, **_kw: handled.append((px, py)) or 42)
    monkeypatch.setattr(uia_snap, "element_has_invoke", lambda handle, **_kw: True)
    monkeypatch.setattr(uia_snap, "invoke_element", lambda handle, **_kw: invoked.append(handle) or True)

    res = asyncio.run(ex.execute(parse_action_line("click 300 400"), frame))

    assert res.ok is True
    assert handled == [(700, 800)]
    assert invoked == [42]


def test_a_click_without_a_gate_point_never_reaches_for_uia_invoke(monkeypatch):
    # Nothing was judged in another process, so there is no point to re-read and nothing to invoke.
    from skydive_agent.actions import uia_snap

    _fake_windows(monkeypatch)
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    ex = wxe.WindowsExecutor(coord_space="pixel", verify_clicks=True, invoke_fallback=True, uia_snap=False)
    ex._send_inputs = lambda items: None
    ex._move_abs = lambda px, py: None

    monkeypatch.setattr(wxe, "_verify_region", lambda px, py, bounds: (px - 10, py - 10, 20, 20))
    monkeypatch.setattr(wxe, "_grab_region_bgra", lambda *_a: b"before")
    monkeypatch.setattr(wxe, "_foreground_hwnd", lambda: 4321)
    monkeypatch.setattr(wxe, "_verify_click", lambda *_a, **_kw: (False, 1.0))
    monkeypatch.setattr(uia_snap, "handle_at_point", lambda *_a, **_kw: pytest.fail("nothing was judged"))

    res = asyncio.run(ex.execute(parse_action_line("click 300 400"), frame))

    assert res.ok is True


def test_the_client_only_honours_a_gate_point_that_is_on_screen(monkeypatch):
    import windows.miniskydive_win as win_mod

    monkeypatch.setattr(win_mod, "get_windows_virtual_bounds", lambda: (0, 0, 1920, 1080))
    client, _posted = _client(monkeypatch)

    assert client._gate_point_from_item({"gate_point": {"x": 640, "y": 480}}) == (640, 480)
    assert client._gate_point_from_item({"gate_point": {"x": 5000, "y": 480}}) is None
    assert client._gate_point_from_item({"gate_point": {"x": "nope"}}) is None
    assert client._gate_point_from_item({}) is None


# ---------------------------------------------------------------------------------------------
# Wire hand-off: the brain gates, the client clicks, so the judged point travels with the command
# ---------------------------------------------------------------------------------------------
class _FakeWireSession:
    def __init__(self) -> None:
        agent = SimpleNamespace(coord_space="pixel", virtual_cursor=False, adb_serial="", adb_path="")
        self.base_runtime = SimpleNamespace(cfg=SimpleNamespace(agent=agent))
        self.runtime = SimpleNamespace(cfg=SimpleNamespace(agent=agent), llm=SimpleNamespace(last_ttft_ms=None))
        self.mode = "live"
        self.display_id = 0
        self.latest_app_frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
        self.latest_app_seq = 7
        self.client_capabilities: set[str] = set()
        self._realtime = None
        self.items: list[dict] = []

    def _resolved_target(self) -> str:
        return "windows"

    def client_is_local(self) -> bool:
        return True

    def next_cmd_id(self) -> str:
        return "c1"

    async def emit(self, _etype: str, **_kw) -> None:
        return None

    async def set_label(self, *_a, **_kw) -> None:
        return None

    async def request_cmd(self, _cmd_id: str, item: dict, *, timeout: float = 30.0) -> dict:
        self.items.append(item)
        return {"ok": True, "exec_ms": 1.0}

    def consume_asr_elapsed_ms(self) -> None:
        return None


def _wire_executor(session: _FakeWireSession, resolved):
    from skydive_agent.api.skydive_session import _SkydiveWireExecutor

    ex = _SkydiveWireExecutor(session)  # type: ignore[arg-type]
    ex._local_executor = lambda: SimpleNamespace(  # type: ignore[assignment]
        probe_element=lambda cmd, frame: ElementInfo(name="Delete", control_type="Button"),
        resolved_pointer=resolved,
    )
    return ex


def test_the_judged_point_travels_with_the_command_to_the_client():
    session = _FakeWireSession()
    ex = _wire_executor(session, ("click", 300, 400, 320, 410))
    cmd = parse_action_line("click 300 400")

    assert ex.probe_element(cmd, session.latest_app_frame) is not None
    asyncio.run(ex.execute(cmd, session.latest_app_frame))
    asyncio.run(ex.execute(cmd, session.latest_app_frame))  # a repeat is not covered by the old probe

    assert session.items[0]["gate_point"] == {"x": 320, "y": 410}
    assert "gate_point" not in session.items[1]


def test_a_resolution_for_another_command_is_never_attached():
    session = _FakeWireSession()
    ex = _wire_executor(session, ("click", 300, 400, 320, 410))
    ex.probe_element(parse_action_line("click 300 400"), session.latest_app_frame)

    asyncio.run(ex.execute(parse_action_line("click 900 900"), session.latest_app_frame))

    assert "gate_point" not in session.items[0]


def test_a_resolution_for_another_verb_is_never_attached():
    session = _FakeWireSession()
    ex = _wire_executor(session, ("double_click", 300, 400, 320, 410))
    cmd = parse_action_line("click 300 400")

    ex.probe_element(cmd, session.latest_app_frame)
    asyncio.run(ex.execute(cmd, session.latest_app_frame))

    assert "gate_point" not in session.items[0]


def test_the_client_hands_the_judged_point_to_the_executor_and_clears_it(monkeypatch):
    import windows.miniskydive_win as win_mod

    monkeypatch.setattr(win_mod, "get_windows_virtual_bounds", lambda: (0, 0, 1920, 1080))
    client, _posted = _client(monkeypatch)
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    frames = SimpleNamespace(
        frame_for_seq=lambda seq: frame,
        dims_for_seq=lambda seq: (1920, 1080),
        latest=SimpleNamespace(seq=7),
    )
    seen: list = []

    class _RecordingExecutor:
        gate_point = None

        async def execute(self, cmd, mapping_frame):
            seen.append((cmd.verb, self.gate_point))
            return SimpleNamespace(ok=True, error=None)

    client.executor = _RecordingExecutor()
    client.screen_w, client.screen_h = 1920, 1080

    judged = asyncio.run(
        client._run_wire_item(
            {"cmd_id": "c1", "line": "click 300 400", "frame_seq": 7, "gate_point": {"x": 640, "y": 480}},
            frames,
        )
    )
    plain = asyncio.run(client._run_wire_item({"cmd_id": "c2", "line": "click 300 400", "frame_seq": 7}, frames))

    assert judged["ok"] is True and plain["ok"] is True
    assert seen == [("click", (640, 480)), ("click", None)]  # never leaks into the next command
    assert client.executor.gate_point is None

    class _RaisingExecutor:
        gate_point = None

        async def execute(self, cmd, mapping_frame):
            raise RuntimeError("executor blew up")

    client.executor = _RaisingExecutor()
    with pytest.raises(RuntimeError):
        asyncio.run(
            client._run_wire_item(
                {"cmd_id": "c3", "line": "click 300 400", "frame_seq": 7, "gate_point": {"x": 640, "y": 480}},
                frames,
            )
        )

    assert client.executor.gate_point is None  # a command that blew up leaves nothing armed


def test_a_probe_that_could_not_answer_leaves_no_judged_point_behind():
    session = _FakeWireSession()
    ex = _wire_executor(session, ("click", 300, 400, 320, 410))
    cmd = parse_action_line("click 300 400")
    calls = {"n": 0}

    def _probe(_cmd, _frame):
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("UIA stalled")
        return ElementInfo(name="Delete", control_type="Button")

    ex._local_executor = lambda: SimpleNamespace(  # type: ignore[assignment]
        probe_element=_probe,
        resolved_pointer=("click", 300, 400, 320, 410),
    )

    assert ex.probe_element(cmd, session.latest_app_frame) is not None
    assert ex.probe_element(cmd, session.latest_app_frame) is None

    asyncio.run(ex.execute(cmd, session.latest_app_frame))

    assert "gate_point" not in session.items[0]


def test_a_command_that_was_never_probed_carries_no_judged_point():
    session = _FakeWireSession()
    ex = _wire_executor(session, ("click", 300, 400, 320, 410))

    asyncio.run(ex.execute(parse_action_line("click 300 400"), session.latest_app_frame))

    assert "gate_point" not in session.items[0]


# ---------------------------------------------------------------------------------------------
# Client: a button the agent pressed must always come back up, and a takeover mid-resolution refuses
# ---------------------------------------------------------------------------------------------
def _client_frames(frame: ScreenFrame, *, on_resolve=None):
    def _frame_for_seq(_seq: int):
        if on_resolve is not None:
            on_resolve()
        return frame

    return SimpleNamespace(
        frame_for_seq=_frame_for_seq,
        dims_for_seq=lambda _seq: (frame.width, frame.height),
        latest=SimpleNamespace(seq=7),
    )


def test_a_stopped_client_still_releases_a_button_it_pressed(monkeypatch):
    import windows.miniskydive_win as win_mod

    monkeypatch.setattr(win_mod, "get_windows_virtual_bounds", lambda: (0, 0, 1920, 1080))
    client, _posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})
    client._on_user_mouse()
    assert client._user_stopped is True

    seen: list[str] = []

    class _RecordingExecutor:
        gate_point = None

        async def execute(self, cmd, mapping_frame):
            seen.append(cmd.verb)
            return SimpleNamespace(ok=True, error=None)

    client.executor = _RecordingExecutor()
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)

    res = asyncio.run(
        client._run_wire_item(
            {"cmd_id": "c1", "line": "mouse_up 100 200", "frame_seq": 7}, _client_frames(frame)
        )
    )

    assert res["ok"] is True  # refusing the release would leave the user's button stuck down
    assert seen == ["mouse_up"]


def test_a_release_after_a_takeover_does_not_wait_for_a_mapping_frame(monkeypatch):
    import windows.miniskydive_win as win_mod

    monkeypatch.setattr(win_mod, "get_windows_virtual_bounds", lambda: (0, 0, 1920, 1080))
    client, _posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})
    client._on_user_mouse()

    seen: list = []

    class _RecordingExecutor:
        gate_point = None

        async def execute(self, cmd, mapping_frame):
            seen.append(mapping_frame)
            return SimpleNamespace(ok=True, error=None)

    client.executor = _RecordingExecutor()
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    # The frame the brain named is gone: an in-place release reads no coordinate, so it must not
    # be refused for want of a mapping.
    frames = SimpleNamespace(
        frame_for_seq=lambda _seq: None,
        dims_for_seq=lambda _seq: None,
        latest=SimpleNamespace(seq=7),
        publish=lambda *_a, **_kw: asyncio.sleep(0),
    )
    monkeypatch.setattr(client, "_sync_runtime_config_from_backend", lambda: None)
    # Even if the guard were reached, this test must never look at the real desktop.
    monkeypatch.setattr(win_mod, "capture_windows_screen", lambda **_kw: None)

    res = asyncio.run(client._run_wire_item({"cmd_id": "c1", "line": "mouse_up 100 200", "frame_seq": 7}, frames))

    assert res["ok"] is True
    assert seen == [None]


def test_a_takeover_while_the_mapping_frame_is_resolved_still_refuses(monkeypatch):
    import windows.miniskydive_win as win_mod

    monkeypatch.setattr(win_mod, "get_windows_virtual_bounds", lambda: (0, 0, 1920, 1080))
    client, _posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    reached: list[str] = []

    class _RecordingExecutor:
        gate_point = None

        async def execute(self, cmd, mapping_frame):
            reached.append(cmd.verb)
            return SimpleNamespace(ok=True, error=None)

    client.executor = _RecordingExecutor()
    # Resolving the mapping frame can take a fresh capture: the user may grab the mouse in between.
    frames = _client_frames(frame, on_resolve=client._on_user_mouse)

    res = asyncio.run(client._run_wire_item({"cmd_id": "c1", "line": "click 300 400", "frame_seq": 7}, frames))

    assert client._user_stopped is True
    assert res["ok"] is False
    assert res["error"] == "user_takeover"
    assert reached == []


def test_a_key_answer_excuses_keys_but_not_the_mouse(monkeypatch):
    client, _posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})
    client._confirm = {"confirm_id": "c1"}

    assert client._answer_confirmation(True) is True  # answered with Enter
    assert client._confirm_answered_via == "keyboard"

    client._on_user_key()  # the auto-repeat of the very Enter that answered
    assert client._user_stopped is False

    client._on_user_mouse()  # reaching for the mouse is the user taking the desktop back
    assert client._user_stopped is True


def test_a_mouse_answer_excuses_the_mouse_but_not_keys(monkeypatch):
    client, _posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})
    client._confirm = {"confirm_id": "c1"}

    assert client._answer_confirmation(True, via="mouse") is True  # answered with the card button
    assert client._confirm_answered_via == "mouse"

    client._on_user_mouse()
    assert client._user_stopped is False

    client._on_user_key()  # typing is not the click that answered the card
    assert client._user_stopped is True


def test_the_cards_mouse_buttons_answer_as_mouse_input():
    """The card's own buttons are mouse input, so the grace must excuse the mouse, not the keys."""
    import queue

    client = MiniSkydiveWindowsClient.__new__(MiniSkydiveWindowsClient)
    client.p = {"amber": "amber"}
    client._sp = lambda v: v
    client._t = lambda key: key
    client._rich_ui = True
    client.ui_queue = queue.Queue()
    client._confirm_win = None
    client._hide_confirm_prompt = lambda: None
    client._show_card = lambda _win: None
    client._post_net = lambda _kind, _payload: True
    handlers: list = []

    class _Widget:
        def bind(self, *_a, **_kw):
            return None

        def pack(self, *_a, **_kw):
            return self

    client._floating_window = lambda: _Widget()
    client._panel = lambda *_a, **_kw: _Widget()
    client._frame = lambda *_a, **_kw: _Widget()
    client._label = lambda *_a, **_kw: _Widget()
    client._card_header = lambda _parent, _title, on_close, _edge=None: handlers.append(on_close)
    client._button = lambda _parent, _text, cmd, kind=None: handlers.append(cmd) or _Widget()

    client._show_confirm_prompt({"reason": "irreversible", "detail": "del C:\\temp", "confirm_id": "abc"})

    assert len(handlers) == 3  # the header's close, then the two buttons
    answered_via = []
    for handler in handlers:
        client._confirm = {"reason": "irreversible", "detail": "del C:\\temp", "confirm_id": "abc"}
        handler()
        answered_via.append(client._confirm_answered_via)

    assert answered_via == ["mouse", "mouse", "mouse"]


# ---------------------------------------------------------------------------------------------
# Brain: approving a point is not approving whatever ended up under it while the card was up
# ---------------------------------------------------------------------------------------------
def _gate_runtime(tmp_path):
    from skydive_agent.agent.runtime import SkyDiveRuntime
    from skydive_agent.audio.asr import MockASR
    from skydive_agent.config import AgentConfig, AppConfig

    cfg = AppConfig(agent=AgentConfig(dry_run=True))
    cfg.context.runs_dir = str(tmp_path)
    return SkyDiveRuntime(cfg, llm=object(), asr=MockASR())


class _GateExecutor:
    """Answers the gate's probes from a script, then records whatever it was asked to execute."""

    def __init__(self, answers: list[ElementInfo | None]) -> None:
        self.answers = list(answers)
        self.executed: list[str] = []

    def probe_element(self, _cmd, _frame):
        return self.answers.pop(0) if self.answers else None

    async def execute(self, cmd, _frame):
        from skydive_agent.types import ActionResult

        self.executed.append(cmd.raw)
        return ActionResult(command=cmd, ok=True)


async def _approve_and_run(rt, cmd):
    task = asyncio.create_task(rt._execute_gated(cmd))
    deadline = time.monotonic() + 2.0
    while not rt.has_pending_confirmation() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert rt.resolve_confirmation(True) is True
    return await task


def test_an_approved_click_is_refused_when_the_target_changed_while_waiting(tmp_path):
    async def check():
        rt = _gate_runtime(tmp_path)
        rt.executor = _GateExecutor([
            ElementInfo(name="Delete", control_type="Button", class_name="Button"),
            ElementInfo(name="Send", control_type="Button", class_name="Button"),
        ])
        seen: list[str] = []
        rt.on_event(lambda ev: seen.append(ev.type))

        res = await _approve_and_run(rt, parse_action_line("click 300 400"))

        assert res.ok is False
        assert res.error == "target_changed_while_waiting"
        assert rt.executor.executed == []
        assert "safety.target_changed" in seen

    asyncio.run(check())


def test_an_approved_click_runs_when_the_target_is_still_the_approved_one(tmp_path):
    async def check():
        rt = _gate_runtime(tmp_path)
        approved = ElementInfo(name="Delete", control_type="Button", class_name="Button")
        rt.executor = _GateExecutor([approved, approved])

        res = await _approve_and_run(rt, parse_action_line("click 300 400"))

        assert res.ok is True
        assert rt.executor.executed == ["click 300 400"]

    asyncio.run(check())


def test_an_approved_click_runs_when_uia_cannot_answer_after_the_approval(tmp_path):
    async def check():
        rt = _gate_runtime(tmp_path)
        rt.executor = _GateExecutor([ElementInfo(name="Delete", control_type="Button"), None])

        res = await _approve_and_run(rt, parse_action_line("click 300 400"))

        # UIA cannot answer now, exactly as it could not on the first probe: the gate fails open.
        assert res.ok is True
        assert rt.executor.executed == ["click 300 400"]

    asyncio.run(check())


def test_a_different_control_under_the_approved_point_is_not_the_approved_one(tmp_path):
    async def check():
        rt = _gate_runtime(tmp_path)
        rt.executor = _GateExecutor([
            ElementInfo(name="Delete", control_type="Button", class_name="Button"),
            # Another window slid under the point: same caption, different control.
            ElementInfo(name="Delete", control_type="ListItem", class_name="ListItem"),
        ])

        res = await _approve_and_run(rt, parse_action_line("click 300 400"))

        assert res.ok is False
        assert res.error == "target_changed_while_waiting"
        assert rt.executor.executed == []

    asyncio.run(check())


# ---------------------------------------------------------------------------------------------
# Client: the pointer poll is the net under a hook Windows dropped without killing its thread
# ---------------------------------------------------------------------------------------------
def test_the_pointer_poll_runs_even_when_the_hooks_report_healthy(monkeypatch):
    import windows.miniskydive_win as win_mod

    client, _posted = _client(monkeypatch)
    client._on_task_updated({"task_id": 1, "state": "active"})
    client._user_activity = SimpleNamespace(available=True, clear=lambda: None)
    client.takeover_poll_s = 0.0
    passes = {"n": 0}
    reads: list[int] = []

    def _sleep(_seconds: float) -> None:
        # Bound the loop: a poll that never fires must fail the test, not spin forever.
        passes["n"] += 1
        if passes["n"] > 4:
            client.stop_flag.set()

    def _pos():
        reads.append(1)
        return (100, 100) if len(reads) == 1 else (400, 400)

    monkeypatch.setattr(win_mod.time, "sleep", _sleep)
    monkeypatch.setattr(win_mod, "_win32_cursor_pos", _pos)

    client._takeover_watch_loop()

    assert len(reads) >= 2
    assert client._user_stopped is True


# ---------------------------------------------------------------------------------------------
# Executor: where a drag ends is probed too, and a dry run never reaches the desktop
# ---------------------------------------------------------------------------------------------
def test_the_drop_probe_reads_where_the_drag_ends(monkeypatch):
    _fake_windows(monkeypatch)
    frame = ScreenFrame(jpeg_bytes=b"", width=1920, height=1080)
    ex, _sent = _recording_executor(uia_snap=True)

    probed: list[tuple[int, int]] = []

    def _fake_probe(px, py):
        probed.append((px, py))
        return ElementInfo(name="Delete", control_type="Button")

    monkeypatch.setattr(wxe, "probe_physical_point", _fake_probe)
    monkeypatch.setattr(wxe, "_snap_click_point", lambda *_a, **_kw: pytest.fail("a drag must not be snapped"))

    drop = ex.probe_drop_element(parse_action_line("drag 100 200 900 800"), frame)

    assert drop is not None and drop.name == "Delete"
    assert probed == [(900, 800)]  # where the drag ends, not where it starts
    assert ex.resolved_pointer is None  # a drag is never snapped, so nothing is cached for the click path


def test_the_drop_probe_answers_only_for_a_drag(monkeypatch):
    _fake_windows(monkeypatch)
    ex, _sent = _recording_executor(uia_snap=False)
    monkeypatch.setattr(wxe, "probe_physical_point", lambda px, py: ElementInfo(name="Delete"))

    assert ex.probe_drop_element(parse_action_line("click 300 400"), None) is None


def test_a_dry_run_executor_never_injects_or_launches_anything(monkeypatch):
    _fake_windows(monkeypatch)
    ex = wxe.WindowsExecutor(
        coord_space="pixel", uia_snap=False, verify_clicks=False, invoke_fallback=False, dry_run=True
    )

    def _boom(*_a, **_kw):
        raise AssertionError("a dry run touched the desktop")

    ex._send_inputs = _boom
    ex._move_abs = _boom
    ex._open_app = _boom
    ex._open_url = _boom
    ex._exec_win32_sync = _boom

    for line in (
        "click 300 400",
        "double_click 300 400",
        "drag 100 100 400 400",
        "mouse_up 300 400",
        "type hello",
        "press enter",
        "open_app notepad",
        "open_url https://example.com",
    ):
        res = asyncio.run(ex.execute(parse_action_line(line), None))
        assert res.ok is True, line
        assert res.simulated is True, line

    assert ex.probe_drop_element(parse_action_line("drag 100 100 400 400"), None) is None


def test_the_dry_run_environment_flag_also_stops_the_executor(monkeypatch):
    # `MINISKYDIVE_DRY_RUN=1` reads as "do not touch my desktop"; it must not merely disable
    # snapping and verification while the clicks still go out.
    monkeypatch.setenv("MINISKYDIVE_DRY_RUN", "1")
    _fake_windows(monkeypatch)
    ex = wxe.WindowsExecutor(coord_space="pixel", uia_snap=False, verify_clicks=False, invoke_fallback=False)

    def _boom(*_a, **_kw):
        raise AssertionError("MINISKYDIVE_DRY_RUN must not inject")

    ex._send_inputs = _boom
    ex._exec_win32_sync = _boom

    res = asyncio.run(ex.execute(parse_action_line("click 300 400"), None))

    assert res.ok is True
    assert res.simulated is True


def test_the_brain_asks_the_wire_executor_where_a_drag_ends():
    session = _FakeWireSession()
    ex = _wire_executor(session, None)
    asked: list[str] = []

    ex._local_executor = lambda: SimpleNamespace(  # type: ignore[assignment]
        probe_element=lambda cmd, frame: ElementInfo(name="report.txt", control_type="ListItem"),
        probe_drop_element=lambda cmd, frame: asked.append(cmd.raw) or ElementInfo(name="Delete", control_type="Button"),
        resolved_pointer=None,
    )

    drop = ex.probe_drop_element(parse_action_line("drag 100 100 900 800"), session.latest_app_frame)

    assert drop is not None and drop.name == "Delete"
    assert asked == ["drag 100 100 900 800"]


def test_asking_where_a_drag_ends_never_drops_a_judged_click_point():
    session = _FakeWireSession()
    ex = _wire_executor(session, ("click", 300, 400, 320, 410))
    ex._local_executor = lambda: SimpleNamespace(  # type: ignore[assignment]
        probe_element=lambda cmd, frame: ElementInfo(name="Delete", control_type="Button"),
        probe_drop_element=lambda cmd, frame: ElementInfo(name="Send", control_type="Button"),
        resolved_pointer=("click", 300, 400, 320, 410),
    )

    ex.probe_element(parse_action_line("click 300 400"), session.latest_app_frame)
    ex.probe_drop_element(parse_action_line("drag 100 100 900 800"), session.latest_app_frame)
    asyncio.run(ex.execute(parse_action_line("click 300 400"), session.latest_app_frame))

    assert session.items[0]["gate_point"] == {"x": 320, "y": 410}


# ---------------------------------------------------------------------------------------------
# Brain: a drag's consequence is where it ends, so both ends are judged and re-checked
# ---------------------------------------------------------------------------------------------
class _DragGateExecutor:
    """Answers the start and drop probes from scripts, then records what it was asked to execute."""

    def __init__(self, starts: list, drops: list) -> None:
        self.starts = list(starts)
        self.drops = list(drops)
        self.executed: list[str] = []

    def probe_element(self, _cmd, _frame):
        return self.starts.pop(0) if self.starts else None

    def probe_drop_element(self, _cmd, _frame):
        return self.drops.pop(0) if self.drops else None

    async def execute(self, cmd, _frame):
        from skydive_agent.types import ActionResult

        self.executed.append(cmd.raw)
        return ActionResult(command=cmd, ok=True)


async def _run_drag(rt, cmd, *, approve: bool = True):
    """Run one gated drag; returns `(asked, reason, result)`."""
    reason = {"text": ""}

    def _watch(ev):
        if ev.type == "safety.confirm_required":
            reason["text"] = str(ev.data.get("reason", ""))

    rt.on_event(_watch)
    task = asyncio.create_task(rt._execute_gated(cmd))
    deadline = time.monotonic() + 2.0
    while not rt.has_pending_confirmation() and not task.done() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    asked = rt.has_pending_confirmation()
    if asked:
        rt.resolve_confirmation(approve)
    return asked, reason["text"], await task


def _file(name: str = "report.txt"):
    return ElementInfo(name=name, control_type="ListItem", class_name="ListItem")


def _delete():
    return ElementInfo(name="Delete", control_type="Button", class_name="Button")


def test_a_drag_that_ends_on_a_destructive_control_asks_first(tmp_path):
    async def check():
        rt = _gate_runtime(tmp_path)
        rt.executor = _DragGateExecutor(starts=[_file(), _file()], drops=[_delete(), _delete()])

        asked, reason, res = await _run_drag(rt, parse_action_line("drag 100 100 900 800"))

        assert asked is True
        assert "drop target" in reason
        assert res.ok is True
        assert rt.executor.executed == ["drag 100 100 900 800"]

    asyncio.run(check())


def test_a_drag_between_harmless_controls_asks_nothing(tmp_path):
    async def check():
        rt = _gate_runtime(tmp_path)
        rt.executor = _DragGateExecutor(
            starts=[_file()],
            drops=[ElementInfo(name="Documents", control_type="ListItem", class_name="ListItem")],
        )

        asked, _reason, res = await _run_drag(rt, parse_action_line("drag 100 100 900 800"))

        assert asked is False
        assert res.ok is True
        assert rt.executor.executed == ["drag 100 100 900 800"]

    asyncio.run(check())


def test_the_stricter_end_of_a_drag_decides(tmp_path):
    # Picking something destructive up still deserves a question, even when it lands somewhere harmless.
    async def check():
        rt = _gate_runtime(tmp_path)
        rt.executor = _DragGateExecutor(
            starts=[_delete(), _delete()],
            drops=[ElementInfo(name="Documents", control_type="ListItem", class_name="ListItem")] * 2,
        )

        asked, reason, res = await _run_drag(rt, parse_action_line("drag 100 100 900 800"))

        assert asked is True
        assert "drop target" not in reason
        assert res.ok is True

    asyncio.run(check())


def test_an_approved_drag_is_refused_when_the_drop_target_changed_while_waiting(tmp_path):
    async def check():
        rt = _gate_runtime(tmp_path)
        rt.executor = _DragGateExecutor(
            starts=[_file(), _file()],
            drops=[_delete(), ElementInfo(name="Send", control_type="Button", class_name="Button")],
        )

        asked, _reason, res = await _run_drag(rt, parse_action_line("drag 100 100 900 800"))

        assert asked is True
        assert res.ok is False
        assert res.error == "target_changed_while_waiting"
        assert rt.executor.executed == []

    asyncio.run(check())


def test_an_approved_drag_is_refused_when_the_start_changed_while_waiting(tmp_path):
    async def check():
        rt = _gate_runtime(tmp_path)
        rt.executor = _DragGateExecutor(
            starts=[_file(), _file("budget.xlsx")],
            drops=[_delete(), _delete()],
        )

        asked, _reason, res = await _run_drag(rt, parse_action_line("drag 100 100 900 800"))

        assert asked is True
        assert res.ok is False
        assert res.error == "target_changed_while_waiting"
        assert rt.executor.executed == []

    asyncio.run(check())


def test_an_approved_drag_runs_when_uia_cannot_answer_for_one_end(tmp_path):
    # One end going dark is exactly what happened on the first probe too: the gate fails open for
    # that end, and still compares the end it can read.
    async def check():
        rt = _gate_runtime(tmp_path)
        rt.executor = _DragGateExecutor(starts=[_file(), None], drops=[_delete(), _delete()])

        asked, _reason, res = await _run_drag(rt, parse_action_line("drag 100 100 900 800"))

        assert asked is True
        assert res.ok is True
        assert rt.executor.executed == ["drag 100 100 900 800"]

    asyncio.run(check())


def test_an_approved_drag_is_refused_when_only_the_readable_end_changed(tmp_path):
    # The start cannot be re-read, but the drop target it can read is no longer the approved one.
    async def check():
        rt = _gate_runtime(tmp_path)
        rt.executor = _DragGateExecutor(
            starts=[_file(), None],
            drops=[_delete(), ElementInfo(name="Send", control_type="Button", class_name="Button")],
        )

        asked, _reason, res = await _run_drag(rt, parse_action_line("drag 100 100 900 800"))

        assert asked is True
        assert res.ok is False
        assert res.error == "target_changed_while_waiting"
        assert rt.executor.executed == []

    asyncio.run(check())


def test_a_declined_drag_never_reaches_the_executor(tmp_path):
    async def check():
        rt = _gate_runtime(tmp_path)
        rt.executor = _DragGateExecutor(starts=[_file()], drops=[_delete()])

        asked, _reason, res = await _run_drag(rt, parse_action_line("drag 100 100 900 800"), approve=False)

        assert asked is True
        assert res.ok is False
        assert res.error == "user_declined_confirmation"
        assert rt.executor.executed == []
        assert rt._cancel_event.is_set() is True

    asyncio.run(check())


# ---------------------------------------------------------------------------------------------
# Client: a silent fallback to pointer polling is the dangerous kind, so the UI says so
# ---------------------------------------------------------------------------------------------
def test_the_client_warns_when_the_input_hooks_are_unavailable(monkeypatch):
    import windows.miniskydive_win as win_mod

    client, _posted = _client(monkeypatch)
    client._takeover_thread = SimpleNamespace()  # never start the poll thread from a test

    class _NoHooks:
        available = False

        def __init__(self, **_kw) -> None:
            pass

        def start(self) -> bool:
            return False

        def stop(self) -> None:
            pass

    monkeypatch.setattr(win_mod, "UserActivity", _NoHooks)

    client._start_takeover_watcher()

    items = list(client.ui_queue.queue)
    assert [kind for kind, _payload in items] == ["warn"]
    assert client._hooks_warned is True


def test_a_hook_that_dies_mid_run_is_reported_once(monkeypatch):
    import windows.miniskydive_win as win_mod

    client, _posted = _client(monkeypatch)
    client._user_activity = SimpleNamespace(available=False, clear=lambda: None)
    client.takeover_poll_s = 0.0
    passes = {"n": 0}

    def _sleep(_seconds: float) -> None:
        passes["n"] += 1
        if passes["n"] > 3:
            client.stop_flag.set()

    monkeypatch.setattr(win_mod.time, "sleep", _sleep)
    monkeypatch.setattr(win_mod, "_win32_cursor_pos", lambda: (100, 100))

    client._takeover_watch_loop()

    warns = [payload for kind, payload in list(client.ui_queue.queue) if kind == "warn"]
    assert len(warns) == 1  # once, not once per poll
    assert client._hooks_warned is True


def test_healthy_hooks_never_raise_a_warning(monkeypatch):
    import windows.miniskydive_win as win_mod

    client, _posted = _client(monkeypatch)
    client._user_activity = SimpleNamespace(available=True, clear=lambda: None)
    client.takeover_poll_s = 0.0
    passes = {"n": 0}

    def _sleep(_seconds: float) -> None:
        passes["n"] += 1
        if passes["n"] > 2:
            client.stop_flag.set()

    monkeypatch.setattr(win_mod.time, "sleep", _sleep)
    monkeypatch.setattr(win_mod, "_win32_cursor_pos", lambda: (100, 100))

    client._takeover_watch_loop()

    assert [kind for kind, _payload in list(client.ui_queue.queue)] == []
    assert client._hooks_warned is False

