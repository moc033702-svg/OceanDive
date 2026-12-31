"""Real user input, told apart from the agent's own synthesized input.

Windows stamps every injected mouse/keyboard event in the low-level hook structs
(`LLMHF_INJECTED` / `LLKHF_INJECTED`, Microsoft Learn "LowLevelMouseProc" / "LowLevelKeyboardProc"),
and `pynput` hands that flag to its listener callbacks. So "the user moved the mouse" and "the
agent moved the mouse" are told apart by the OS instead of by a timer that has to guess.

pynput's `AbstractListener` stops a listener when its callback returns `False`
(`_util/__init__.py: if f(*args) is False: raise StopException()`). Our bookkeeping returns a
bool meaning "this counted as user input", so listener callbacks MUST discard that return value
and always return `None`. Returning it is what silently killed the mouse hook on its first
baseline move in real runs.

Only a timestamp and the pointer position the movement threshold is measured from are held in
memory: no key codes are kept, and nothing is logged or uploaded.
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Any, Callable

#: Minimum Manhattan distance (px) that counts as the user moving the pointer. A desk twitch of a
#: pixel or two must not stop a task.
DEFAULT_MOVE_THRESHOLD_PX = 3


def _import_pynput() -> tuple[Any, Any] | None:
    if sys.platform != "win32":
        return None
    try:
        from pynput import keyboard, mouse
    except Exception:
        return None
    return mouse, keyboard


class UserActivity:
    """Records when the *user* last moved the pointer or pressed a key.

    `note_mouse` / `note_key` are pure bookkeeping so the policy can be tested without a desktop;
    `start()` is the only thing that installs OS hooks.
    """

    def __init__(
        self,
        *,
        on_mouse: Callable[[], None] | None = None,
        on_key: Callable[[], None] | None = None,
        ignore_key: Callable[[Any], bool] | None = None,
        move_threshold_px: int = DEFAULT_MOVE_THRESHOLD_PX,
    ) -> None:
        self._lock = threading.Lock()
        self._on_mouse = on_mouse
        self._on_key = on_key
        self._ignore_key = ignore_key
        self.move_threshold_px = max(0, int(move_threshold_px))
        self._last_mouse_at = 0.0
        self._last_key_at = 0.0
        self._anchor: tuple[int, int] | None = None
        self._mouse_mod: Any = None
        self._key_mod: Any = None
        self._listeners: list[Any] = []
        self._health_thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._restart_not_before = 0.0
        self.available = False

    # --- bookkeeping (no OS involvement) ------------------------------------------------
    def note_mouse(self, x: int, y: int, injected: bool = False, *, force: bool = False) -> bool:
        """Record a pointer event. Returns True when it counts as real user input.

        The threshold is measured from the last position that *counted*, not from the previous
        event: a slow drag or a high-polling-rate mouse emits many tiny deltas, and every one of
        them must add up instead of being discarded as jitter.
        """
        if injected:
            return False
        pos = (int(x), int(y))
        with self._lock:
            anchor = self._anchor
            if anchor is None:
                # Nothing to compare against yet. This event only establishes the baseline, so a
                # position left over from before a `clear()` can never stop a task on its own.
                self._anchor = pos
                if not force:
                    return False
            elif not force and abs(pos[0] - anchor[0]) + abs(pos[1] - anchor[1]) < self.move_threshold_px:
                return False
            self._anchor = pos
            self._last_mouse_at = time.monotonic()
        self._emit(self._on_mouse)
        return True

    def note_key(self, key: Any = None, injected: bool = False) -> bool:
        """Record a key press. Returns True when it counts as real user input."""
        if injected:
            return False
        if self._ignore_key is not None:
            try:
                if self._ignore_key(key):
                    return False
            except Exception:
                pass
        with self._lock:
            self._last_key_at = time.monotonic()
        self._emit(self._on_key)
        return True

    def clear(self) -> None:
        """Forget recorded activity (used when the input answered a pending confirmation card)."""
        with self._lock:
            self._last_mouse_at = 0.0
            self._last_key_at = 0.0
            self._anchor = None

    @property
    def last_mouse_at(self) -> float:
        with self._lock:
            return self._last_mouse_at

    @property
    def last_key_at(self) -> float:
        with self._lock:
            return self._last_key_at

    def _emit(self, callback: Callable[[], None] | None) -> None:
        if callback is None:
            return
        try:
            callback()
        except Exception:
            # An exception in a pynput callback stops the listener for good.
            pass

    # --- OS hook callbacks: MUST return None, never bool -----------------------------------
    # pynput's AbstractListener treats `False` as "stop this listener". All four handlers below
    # are plain functions with no return statement so their value is always None.
    def _hook_move(self, x: int, y: int, injected: bool = False) -> None:
        self.note_mouse(x, y, injected)

    def _hook_click(self, x: int, y: int, button: Any, pressed: bool, injected: bool = False) -> None:
        self.note_mouse(x, y, injected, force=bool(pressed))

    def _hook_scroll(self, x: int, y: int, dx: int, dy: int, injected: bool = False) -> None:
        self.note_mouse(x, y, injected, force=True)

    def _hook_press(self, key: Any, injected: bool = False) -> None:
        self.note_key(key, injected)

    # --- OS hooks -----------------------------------------------------------------------
    def _build_listeners(self, mouse_mod: Any, key_mod: Any) -> list[Any]:
        mouse_listener = mouse_mod.Listener(
            on_move=self._hook_move,
            on_click=self._hook_click,
            on_scroll=self._hook_scroll,
        )
        key_listener = key_mod.Listener(
            on_press=self._hook_press,
        )
        for listener in (mouse_listener, key_listener):
            listener.daemon = True
        return [mouse_listener, key_listener]

    def start(self) -> bool:
        """Install the low-level mouse + keyboard hooks. False when they are unavailable."""
        if self.available:
            return True
        mods = _import_pynput()
        if mods is None:
            return False
        self._mouse_mod, self._key_mod = mods
        self._stopping.clear()
        if not self._spawn_listeners():
            return False
        self._health_thread = threading.Thread(target=self._watch_health, name="user-activity-health", daemon=True)
        self._health_thread.start()
        return True

    def _spawn_listeners(self) -> bool:
        for old in self._listeners:
            try:
                old.stop()
            except Exception:
                pass
        self._listeners = []
        try:
            listeners = self._build_listeners(self._mouse_mod, self._key_mod)
            for listener in listeners:
                listener.start()
            self._listeners = listeners
        except Exception:
            for listener in listeners if "listeners" in locals() else []:
                try:
                    listener.stop()
                except Exception:
                    pass
            self._listeners = []
            self.available = False
            return False
        # Give the listener threads a moment to enter their message loop so is_alive() is meaningful.
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if self._stopping.is_set():
                for started_lis in listeners:
                    try:
                        started_lis.stop()
                    except Exception:
                        pass
                self._listeners = []
                self.available = False
                return False
            if self._all_listeners_alive():
                self.available = True
                return True
            time.sleep(0.01)
        self.available = False
        return False

    def _all_listeners_alive(self) -> bool:
        return len(self._listeners) == 2 and all(
            bool(getattr(lis, "is_alive", lambda: False)()) for lis in self._listeners
        )

    def stop(self) -> None:
        self._stopping.set()
        self.available = False
        listeners, self._listeners = self._listeners, []
        for listener in listeners:
            try:
                listener.stop()
            except Exception:
                pass

    def _watch_health(self) -> None:
        """Restart listeners that died, and report `available=False` while they cannot run.

        Windows silently removes hooks that time out (`LowLevelHooksTimeout`), and a callback or
        platform error can end a pynput thread. Giving up forever leaves the user unprotected, so
        this supervisor retries with backoff and flips `available` as soon as hooks are healthy.
        """
        while not self._stopping.wait(0.25):
            if self._all_listeners_alive():
                if not self.available:
                    self.available = True
                    print("[WIN-TAKEOVER] OS input hooks recovered", flush=True)
                continue
            self.available = False
            now = time.monotonic()
            if now < self._restart_not_before:
                continue
            self._restart_not_before = now + 2.0
            print("[WIN-TAKEOVER] OS input hooks stopped; restarting them", flush=True)
            try:
                self._spawn_listeners()
            except Exception:
                self.available = False
