"""UI Automation click snapping for the native Windows executor.

The model picks a pixel on a downscaled JPEG; the physical point can land on a control
border, in a dead gap between two controls, or on a huge scrollable container. This module
resolves the deepest UIA element under a physical point and, when a sane small element is
found, re-centres the click on it.

Design constraints (all measured on Windows 11, 1920x1200 @150%):
  - The whole snap runs on ONE persistent worker thread that owns its own COM apartment and
    its own `IUIAutomation` instance, so the action path never pays COM warm-up (~70-150 ms)
    and never blocks: the caller waits at most `timeout_s` (default 20 ms, honoured to ~1 ms
    because `_UiaWorker._wait` spins instead of relying on the 15.6 ms Windows scheduler
    tick) and otherwise **fails open** to the raw point. After `TIMEOUT_BACKOFF_AFTER`
    consecutive timeouts the snap is skipped entirely for `TIMEOUT_BACKOFF_S` so a cold
    provider cannot keep costing the action path 20 ms per click.
  - Only elements whose bounding rect contains the query point (plus a 2 px tolerance) are
    considered; ancestors are only walked while the current candidate is unusable.
  - Oversized / mostly off-screen elements (scrolled containers such as rect
    `(457,-7465,1463,802)`) are rejected outright, so they can never become a snap target.
  - Named or Invoke-capable elements win; ties break on the smallest area.
  - A snap that would move the point further than `max_shift_px` (default 60 px) is refused.

The pure selection helpers (`rect_contains`, `visible_fraction`, `candidate_usable`,
`choose_target`) have no COM dependency so they can be unit-tested off-Windows.

A second, strictly read-only entry point (`probe_point` / `probe_focused`) describes what an
action is about to hit so the deterministic safety gate can see destructive controls and
password fields before the click or keystroke happens. It reuses the same worker thread and
fails open to `None` exactly like the snap does.
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

try:  # pragma: no cover - Windows only
    import ctypes.wintypes as _wintypes
except Exception:  # noqa: BLE001 - non-Windows import must stay safe
    _wintypes = None  # type: ignore[assignment]

# Module-level kill switch (also flipped by the executor's own flag).
UIA_SNAP_ENABLED = True

INVOKE_PATTERN_ID = 10000  # UIA_InvokePatternId
_TREE_SCOPE_CHILDREN = 2  # UIA_TreeScope_Children
ANCESTOR_WALK = 2  # deepest element + up to 2 ancestors

DEFAULT_MAX_SHIFT_PX = 60.0
DEFAULT_MAX_WIDTH = 600
DEFAULT_MAX_HEIGHT = 400
DEFAULT_TIMEOUT_S = 0.020
DEFAULT_INVOKE_TIMEOUT_S = 0.200
CONTAIN_TOLERANCE_PX = 2
MIN_VISIBLE_FRACTION = 0.60
OFFSCREEN_MARGIN_PX = 300
_ELEMENT_CACHE_SIZE = 8
_QUEUE_SIZE = 4
# A cold UIA provider (freshly launched app) can stall `ElementFromPoint` for 30-40 ms and
# `Event.wait` overshoots the timeout because the worker holds the GIL. After a few
# consecutive timeouts we stop asking for a short while and fail open instantly.
TIMEOUT_BACKOFF_AFTER = 3
TIMEOUT_BACKOFF_S = 0.75

# Safety-gate probes are read-only and must never stall the action path: a slightly larger
# budget than a snap (they walk a few ancestors), then the same fail-open backoff.
DEFAULT_PROBE_TIMEOUT_S = 0.040
PROBE_ANCESTORS = 3
PROBE_TIMEOUT_BACKOFF_AFTER = 3
PROBE_TIMEOUT_BACKOFF_S = 1.5
# A WinUI popup root (`PopupRoot`, e.g. an open menu) is named after arbitrary content, so
# reporting its name to the gate makes it confirm a control the click never targeted. Anything
# larger than a plausible control is treated as a container and resolved downwards instead.
PROBE_CONTAINER_MAX_W = 600
PROBE_CONTAINER_MAX_H = 400
PROBE_DESCEND_MAX_DEPTH = 4
PROBE_DESCEND_MAX_CHILDREN = 40


@dataclass(frozen=True)
class SnapCandidate:
    """One UIA element considered as a snap target."""

    left: int
    top: int
    right: int
    bottom: int
    name: str = ""
    control_type: int = 0
    class_name: str = ""
    handle: int = -1

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def area(self) -> int:
        return max(0, self.width) * max(0, self.height)

    @property
    def center(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, self.right, self.bottom)


@dataclass(frozen=True)
class SnapResult:
    """Outcome of one snap request. `x`/`y` are always usable (raw point when not snapped)."""

    x: int
    y: int
    snapped: bool
    raw_x: int
    raw_y: int
    reason: str = ""
    name: str = ""
    control_type: int = 0
    class_name: str = ""
    rect: tuple[int, int, int, int] | None = None
    invoke: bool = False
    handle: int = -1
    cost_ms: float = 0.0


@dataclass(frozen=True)
class ElementProbe:
    """Read-only metadata about what an action is about to hit (safety gate).

    `names` holds the deepest element's name first, then up to `ancestors` parent names, so a
    text label sitting inside a "Delete" button still reports the button.

    `is_container` marks an element too large to be a control whose click point is dead space
    inside it, so a name like 关闭 on a WinUI popup root is not mistaken for a close button.
    """

    names: tuple[str, ...] = ()
    control_type: int = 0
    class_name: str = ""
    is_password: bool = False
    is_container: bool = False

    @property
    def name(self) -> str:
        return " / ".join(self.names)


# --------------------------------------------------------------------------- pure helpers
def rect_contains(cand: SnapCandidate, x: int, y: int, tolerance: int = CONTAIN_TOLERANCE_PX) -> bool:
    return (
        cand.left - tolerance <= x <= cand.right + tolerance
        and cand.top - tolerance <= y <= cand.bottom + tolerance
    )


def visible_fraction(cand: SnapCandidate, bounds: tuple[int, int, int, int]) -> float:
    """Fraction of the candidate rect that lies on the given screen bounds (0..1)."""
    ox, oy, ow, oh = bounds
    area = cand.area
    if area <= 0:
        return 0.0
    ix = max(0, min(cand.right, ox + ow) - max(cand.left, ox))
    iy = max(0, min(cand.bottom, oy + oh) - max(cand.top, oy))
    return (ix * iy) / float(area)


def candidate_usable(
    cand: SnapCandidate,
    x: int,
    y: int,
    *,
    bounds: tuple[int, int, int, int],
    max_width: int = DEFAULT_MAX_WIDTH,
    max_height: int = DEFAULT_MAX_HEIGHT,
    tolerance: int = CONTAIN_TOLERANCE_PX,
) -> tuple[bool, str]:
    """Return `(usable, reason)`; reason is "" when usable."""
    if cand.width <= 0 or cand.height <= 0:
        return (False, "empty_rect")
    if not rect_contains(cand, x, y, tolerance):
        return (False, "point_outside_rect")
    if cand.width > max_width or cand.height > max_height:
        return (False, "oversized")
    ox, oy, ow, oh = bounds
    if (
        cand.left < ox - OFFSCREEN_MARGIN_PX
        or cand.top < oy - OFFSCREEN_MARGIN_PX
        or cand.right > ox + ow + OFFSCREEN_MARGIN_PX
        or cand.bottom > oy + oh + OFFSCREEN_MARGIN_PX
    ):
        return (False, "far_off_screen")
    if visible_fraction(cand, bounds) < MIN_VISIBLE_FRACTION:
        return (False, "mostly_off_screen")
    return (True, "")


def choose_target(
    candidates: list[SnapCandidate],
    x: int,
    y: int,
    *,
    bounds: tuple[int, int, int, int],
    max_shift_px: float = DEFAULT_MAX_SHIFT_PX,
    max_width: int = DEFAULT_MAX_WIDTH,
    max_height: int = DEFAULT_MAX_HEIGHT,
    invoke_flags: dict[int, bool] | None = None,
    invoke_probe: Callable[[SnapCandidate], bool] | None = None,
) -> tuple[SnapCandidate | None, int, int, str]:
    """Pick the best snap target. Returns `(candidate, target_x, target_y, reason)`.

    Candidates are walked smallest-area first. A named or Invoke-capable candidate wins;
    `invoke_probe` is only consulted for unnamed candidates (one COM call each) so the
    common "named button" case costs nothing extra. When no qualified candidate is within
    `max_shift_px`, the smallest usable candidate within the shift limit is used, and when
    nothing is close enough the raw point is kept.
    """
    if not candidates:
        return (None, x, y, "no_element")
    flags = invoke_flags if invoke_flags is not None else {}

    usable: list[SnapCandidate] = []
    reasons: list[str] = []
    for cand in candidates:
        ok, why = candidate_usable(cand, x, y, bounds=bounds, max_width=max_width, max_height=max_height)
        if ok:
            usable.append(cand)
        else:
            reasons.append(why)
    if not usable:
        return (None, x, y, reasons[0] if reasons else "no_usable_candidate")

    ox, oy, ow, oh = bounds

    def clamped_center(cand: SnapCandidate) -> tuple[int, int]:
        tx, ty = cand.center
        return (
            max(ox, min(ox + max(1, ow) - 1, tx)),
            max(oy, min(oy + max(1, oh) - 1, ty)),
        )

    def within_shift(cand: SnapCandidate) -> tuple[bool, int, int]:
        tx, ty = clamped_center(cand)
        return (max(abs(tx - x), abs(ty - y)) <= max_shift_px, tx, ty)

    def is_qualified(cand: SnapCandidate) -> bool:
        if cand.name.strip():
            return True
        if cand.handle in flags:
            return bool(flags[cand.handle])
        if invoke_probe is None:
            return False
        try:
            flags[cand.handle] = bool(invoke_probe(cand))
        except Exception:  # noqa: BLE001
            flags[cand.handle] = False
        return bool(flags[cand.handle])

    usable.sort(key=lambda c: c.area)
    fallback: tuple[SnapCandidate, int, int] | None = None
    for cand in usable:
        near, tx, ty = within_shift(cand)
        if not near:
            continue
        if is_qualified(cand):
            return (cand, tx, ty, "")
        if fallback is None:
            fallback = (cand, tx, ty)
    if fallback is not None:
        return (fallback[0], fallback[1], fallback[2], "")
    return (None, x, y, "shift_too_large")


# --------------------------------------------------------------------------- COM worker
class _Job:
    __slots__ = ("fn", "result", "error", "done", "abandoned")

    def __init__(self, fn: Callable[["_UiaWorker"], Any]) -> None:
        self.fn = fn
        self.result: Any = None
        self.error: BaseException | None = None
        self.done = threading.Event()
        self.abandoned = False


class _UiaWorker:
    """Single persistent thread owning its own COM apartment + `IUIAutomation` client."""

    def __init__(self) -> None:
        self._queue: queue.Queue = queue.Queue(maxsize=_QUEUE_SIZE)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._client: tuple[Any, Any, Any] | None = None
        self._error = ""
        self._ready = threading.Event()
        self._prepare: Callable[[], None] | None = None
        self._elements: dict[int, Any] = {}
        self._element_order: list[int] = []
        self._next_handle = 0
        self.jobs = 0
        self.timeouts = 0
        self.errors = 0
        self.dropped = 0
        self.last_outcome = ""

    # -- lifecycle ---------------------------------------------------------
    def ensure_started(self, prepare: Callable[[], None] | None = None) -> None:
        with self._lock:
            if self._thread is not None:
                return
            if prepare is not None:
                self._prepare = prepare
            self._thread = threading.Thread(target=self._run, name="skydive-uia-snap", daemon=True)
            self._thread.start()

    @property
    def ready(self) -> bool:
        return self._ready.is_set()

    @property
    def error(self) -> str:
        return self._error

    def _run(self) -> None:
        try:
            if self._prepare is not None:
                self._prepare()
            import comtypes  # type: ignore[import-not-found]
            from comtypes.client import CreateObject, GetModule  # type: ignore[import-not-found]

            comtypes.CoInitializeEx()
            core = GetModule("UIAutomationCore.dll")
            uia = CreateObject(
                "{ff48dba4-60ef-4201-aa87-54103eef594e}",
                interface=core.IUIAutomation,
            )
            self._client = (core, uia, uia.RawViewWalker)
            try:  # pay the lazy first-query cost (~60 ms) here, never on the action path
                if _wintypes is not None:
                    uia.ElementFromPoint(_wintypes.POINT(0, 0))
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001 - UIA is strictly optional
            self._client = None
            self._error = f"{type(exc).__name__}: {exc}"
        finally:
            self._ready.set()

        while True:
            job = self._queue.get()
            if job is None:
                break
            if job.abandoned:
                continue
            try:
                job.result = job.fn(self)
            except Exception as exc:  # noqa: BLE001
                job.error = exc
            finally:
                job.done.set()

    def call(self, fn: Callable[["_UiaWorker"], Any], timeout_s: float) -> Any:
        self.ensure_started()
        job = _Job(fn)
        try:
            self._queue.put_nowait(job)
        except queue.Full:
            self.dropped += 1
            self.last_outcome = "queue_full"
            return None
        self.jobs += 1
        if not self._wait(job, timeout_s):
            job.abandoned = True
            self.timeouts += 1
            self.last_outcome = "timeout"
            return None
        if job.error is not None:
            self.errors += 1
            self.last_outcome = "error"
            return None
        self.last_outcome = "ok"
        return job.result

    @staticmethod
    def _wait(job: "_Job", timeout_s: float) -> bool:
        """Wait for `job.done` with a deadline that is honoured to ~1 ms.

        `Event.wait(timeout)` on Windows rounds up to the 15.6 ms scheduler tick, which
        turned a 15 ms budget into a 30 ms stall on the action path. Spinning with
        `time.sleep(0)` (a GIL-releasing yield, no OS sleep) keeps the deadline accurate;
        long waits fall back to short blocking slices so `invoke_element` does not burn CPU.
        """
        now = time.perf_counter()
        deadline = now + max(0.0, timeout_s)
        spin_until = now + min(0.020, max(0.0, timeout_s))
        while True:
            if job.done.is_set():
                return True
            now = time.perf_counter()
            if now >= deadline:
                return False
            if now < spin_until:
                time.sleep(0)
            else:
                job.done.wait(min(0.005, deadline - now))

    # -- element cache -----------------------------------------------------
    def remember(self, element: Any) -> int:
        handle = self._next_handle
        self._next_handle += 1
        self._elements[handle] = element
        self._element_order.append(handle)
        while len(self._element_order) > _ELEMENT_CACHE_SIZE:
            old = self._element_order.pop(0)
            self._elements.pop(old, None)
        return handle

    def recall(self, handle: int) -> Any | None:
        return self._elements.get(handle)

    # -- UIA queries (worker thread only) ----------------------------------
    def _candidate(self, element: Any) -> SnapCandidate:
        """Read only the two cheap properties needed for ranking (rect + name)."""
        rect = element.CurrentBoundingRectangle
        return SnapCandidate(
            left=int(rect.left),
            top=int(rect.top),
            right=int(rect.right),
            bottom=int(rect.bottom),
            name=str(element.CurrentName or ""),
            handle=self.remember(element),
        )

    def describe(self, handle: int) -> tuple[str, int]:
        """Lazily read `(class_name, control_type)` for the chosen element only."""
        element = self.recall(handle)
        if element is None:
            return ("", 0)
        try:
            return (str(element.CurrentClassName or ""), int(element.CurrentControlType or 0))
        except Exception:  # noqa: BLE001
            return ("", 0)

    def collect(
        self,
        x: int,
        y: int,
        bounds: tuple[int, int, int, int] | None = None,
        max_width: int = DEFAULT_MAX_WIDTH,
        max_height: int = DEFAULT_MAX_HEIGHT,
    ) -> list[SnapCandidate]:
        """Deepest element at the point plus ancestors, stopping early on a usable+named hit.

        Ancestors are strictly larger than their children, so once a usable named element is
        found no ancestor can beat it; that keeps the common case at one `ElementFromPoint`
        plus two property reads.
        """
        client = self._client
        if client is None:
            return []
        _, uia, walker = client
        element = uia.ElementFromPoint(_wintypes.POINT(int(x), int(y)))  # type: ignore[union-attr]
        if not element:
            return []
        out: list[SnapCandidate] = []
        current = element
        for depth in range(ANCESTOR_WALK + 1):
            if not current:
                break
            cand = self._candidate(current)
            out.append(cand)
            if depth == ANCESTOR_WALK:
                break
            if bounds is not None:
                ok, _ = candidate_usable(cand, x, y, bounds=bounds, max_width=max_width, max_height=max_height)
                if ok and cand.name.strip():
                    break
            time.sleep(0)  # let the caller's deadline spin make progress
            current = walker.GetParentElement(current)
        return out

    def has_invoke(self, handle: int) -> bool:
        client = self._client
        element = self.recall(handle)
        if client is None or element is None:
            return False
        try:
            return bool(element.GetCurrentPattern(INVOKE_PATTERN_ID))
        except Exception:  # noqa: BLE001
            return False

    def probe(self, element: Any, ancestors: int = PROBE_ANCESTORS, *, is_container: bool = False) -> ElementProbe | None:
        """Describe `element` plus up to `ancestors` parent names. Read-only, never raises."""
        client = self._client
        if client is None or not element:
            return None
        _, _, walker = client
        names: list[str] = []
        control_type = 0
        class_name = ""
        is_password = False
        current = element
        for depth in range(max(0, ancestors) + 1):
            if not current:
                break
            try:
                name = str(current.CurrentName or "").strip()
            except Exception:  # noqa: BLE001
                name = ""
            if name and name not in names:
                names.append(name)
            if depth == 0:
                try:
                    control_type = int(current.CurrentControlType or 0)
                except Exception:  # noqa: BLE001
                    control_type = 0
                try:
                    class_name = str(current.CurrentClassName or "")
                except Exception:  # noqa: BLE001
                    class_name = ""
                try:
                    is_password = bool(current.CurrentIsPassword)
                except Exception:  # noqa: BLE001
                    is_password = False
            if depth >= ancestors:
                break
            try:
                current = walker.GetParentElement(current)
            except Exception:  # noqa: BLE001
                break
            time.sleep(0)  # let the caller's deadline spin make progress
        if not names and not class_name and not control_type:
            return None
        return ElementProbe(
            names=tuple(names),
            control_type=control_type,
            class_name=class_name,
            is_password=is_password,
            is_container=is_container,
        )

    def element_rect_at(self, x: int, y: int) -> tuple[int, int, int, int] | None:
        client = self._client
        if client is None:
            return None
        _, uia, _ = client
        element = uia.ElementFromPoint(_wintypes.POINT(int(x), int(y)))  # type: ignore[union-attr]
        if not element:
            return None
        rect = element.CurrentBoundingRectangle
        return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))

    def invoke(self, handle: int) -> bool:
        client = self._client
        element = self.recall(handle)
        if client is None or element is None:
            return False
        core = client[0]
        pattern = element.GetCurrentPattern(INVOKE_PATTERN_ID)
        if not pattern:
            return False
        invoke = pattern.QueryInterface(core.IUIAutomationInvokePattern)
        invoke.Invoke()
        return True


_WORKER = _UiaWorker()

_BACKOFF_LOCK = threading.Lock()
_consecutive_timeouts = 0
_backoff_until = 0.0

_PROBE_LOCK = threading.Lock()
_probe_consecutive_timeouts = 0
_probe_backoff_until = 0.0
_probe_calls = 0
_probe_hits = 0
_probe_timeouts = 0
_probe_warm = False


def backoff_state() -> tuple[bool, float]:
    """`(active, remaining_s)` for the timeout backoff (diagnostics / probe)."""
    with _BACKOFF_LOCK:
        remaining = _backoff_until - time.monotonic()
        return (remaining > 0.0, max(0.0, remaining))


def _snap_job(
    px: int,
    py: int,
    bounds: tuple[int, int, int, int],
    max_shift_px: float,
    max_width: int,
    max_height: int,
    recheck: bool,
) -> SnapResult:
    def run(worker: _UiaWorker) -> SnapResult:
        t0 = time.perf_counter()
        candidates = worker.collect(px, py, bounds, max_width, max_height)
        if not candidates:
            return SnapResult(px, py, False, px, py, reason="no_element", cost_ms=(time.perf_counter() - t0) * 1000.0)
        flags: dict[int, bool] = {}
        chosen, tx, ty, reason = choose_target(
            candidates,
            px,
            py,
            bounds=bounds,
            max_shift_px=max_shift_px,
            max_width=max_width,
            max_height=max_height,
            invoke_flags=flags,
            invoke_probe=lambda cand: worker.has_invoke(cand.handle),
        )
        if chosen is None:
            return SnapResult(px, py, False, px, py, reason=reason, cost_ms=(time.perf_counter() - t0) * 1000.0)
        if recheck and (tx != px or ty != py):
            probe = worker.element_rect_at(tx, ty)
            if probe is None:
                return SnapResult(px, py, False, px, py, reason="target_vanished", cost_ms=(time.perf_counter() - t0) * 1000.0)
            l, t, r, b = probe
            same = (l, t, r, b) == chosen.rect
            inside = l >= chosen.left and t >= chosen.top and r <= chosen.right and b <= chosen.bottom
            if not (same or inside):
                return SnapResult(px, py, False, px, py, reason="target_occluded", cost_ms=(time.perf_counter() - t0) * 1000.0)
        cls_name, ctype = worker.describe(chosen.handle)
        return SnapResult(
            x=tx,
            y=ty,
            snapped=True,
            raw_x=px,
            raw_y=py,
            name=chosen.name,
            control_type=ctype,
            class_name=cls_name,
            rect=chosen.rect,
            invoke=flags.get(chosen.handle, False),
            handle=chosen.handle,
            cost_ms=(time.perf_counter() - t0) * 1000.0,
        )

    return run


def snap_point(
    px: int,
    py: int,
    *,
    screen_bounds: tuple[int, int, int, int],
    max_shift_px: float = DEFAULT_MAX_SHIFT_PX,
    max_width: int = DEFAULT_MAX_WIDTH,
    max_height: int = DEFAULT_MAX_HEIGHT,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    recheck: bool = True,
    enabled: bool | None = None,
    prepare: Callable[[], None] | None = None,
) -> SnapResult:
    """Snap `(px, py)` to a nearby UIA element. Always returns a usable point (fail-open)."""
    global _consecutive_timeouts, _backoff_until
    raw = SnapResult(px, py, False, px, py, reason="disabled")
    if not (UIA_SNAP_ENABLED and (True if enabled is None else bool(enabled))):
        return raw
    with _BACKOFF_LOCK:
        if time.monotonic() < _backoff_until:
            return SnapResult(px, py, False, px, py, reason="backoff")
    if prepare is not None:
        _WORKER.ensure_started(prepare)
    result = _WORKER.call(
        _snap_job(int(px), int(py), screen_bounds, max_shift_px, max_width, max_height, recheck),
        timeout_s,
    )
    ok = isinstance(result, SnapResult)
    with _BACKOFF_LOCK:
        if ok:
            _consecutive_timeouts = 0
        elif _WORKER.last_outcome == "timeout":
            _consecutive_timeouts += 1
            if _consecutive_timeouts >= TIMEOUT_BACKOFF_AFTER:
                _consecutive_timeouts = 0
                _backoff_until = time.monotonic() + TIMEOUT_BACKOFF_S
    if not ok:
        return SnapResult(px, py, False, px, py, reason=_WORKER.last_outcome or "no_result")
    return result


def _rect_of(element: Any) -> tuple[int, int, int, int] | None:
    """Bounding rectangle of `element`, or `None` when UIA cannot report a usable one."""
    if not element:
        return None
    try:
        rect = element.CurrentBoundingRectangle
        left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:  # noqa: BLE001
        return None
    if right <= left or bottom <= top:
        return None
    return (left, top, right, bottom)


def _element_contains_point(element: Any, px: int, py: int, margin: int = 4) -> bool:
    """True unless the element reports a usable rectangle that provably excludes `(px, py)`.

    Elements with a degenerate rectangle cannot be validated, so they are accepted rather than
    silently losing their safety metadata.
    """
    if not element:
        return False
    rect = _rect_of(element)
    if rect is None:
        return True
    left, top, right, bottom = rect
    return left - margin <= px <= right + margin and top - margin <= py <= bottom + margin


def _descend_to_point(worker: "_UiaWorker", element: Any, px: int, py: int) -> Any | None:
    """Deepest descendant of `element` whose rectangle contains `(px, py)`, or `None`.

    Only used when `ElementFromPoint` answered with a container. Returning `None` means the
    point is dead space inside that container, so no control will be activated by the click.
    """
    client = worker._client
    if client is None:
        return None
    _, uia, _ = client
    current = element
    found: Any = None
    for _ in range(PROBE_DESCEND_MAX_DEPTH):
        try:
            children = current.FindAll(_TREE_SCOPE_CHILDREN, uia.CreateTrueCondition())
        except Exception:  # noqa: BLE001
            break
        if not children:
            break
        best: Any = None
        best_area = 0
        for i in range(min(int(children.Length), PROBE_DESCEND_MAX_CHILDREN)):
            try:
                child = children.GetElement(i)
            except Exception:  # noqa: BLE001
                continue
            rect = _rect_of(child)
            if rect is None:
                continue
            left, top, right, bottom = rect
            if not (left - 1 <= px <= right + 1 and top - 1 <= py <= bottom + 1):
                continue
            area = (right - left) * (bottom - top)
            if best is None or area < best_area:
                best, best_area = child, area
        if best is None:
            break
        found = best
        current = best
    return found


def _probe_point_job(px: int, py: int, ancestors: int) -> Callable[["_UiaWorker"], Any]:
    def run(worker: _UiaWorker) -> ElementProbe | None:
        client = worker._client
        if client is None or _wintypes is None:
            return None
        _, uia, _ = client
        element = uia.ElementFromPoint(_wintypes.POINT(int(px), int(py)))  # type: ignore[union-attr]
        if not element:
            return None
        # UIA occasionally answers from a stale tree while a window is moving or being restored,
        # returning an element that is nowhere near the requested point. A wrong answer is worse
        # than no answer here: the gate would stall on a confirmation for a target the user never
        # aimed at. Reject it and let the gate fail open.
        if not _element_contains_point(element, int(px), int(py)):
            return None
        rect = _rect_of(element)
        if rect is not None:
            left, top, right, bottom = rect
            if (right - left) > PROBE_CONTAINER_MAX_W or (bottom - top) > PROBE_CONTAINER_MAX_H:
                deeper = _descend_to_point(worker, element, int(px), int(py))
                if deeper is None:
                    return worker.probe(element, ancestors, is_container=True)
                element = deeper
        return worker.probe(element, ancestors)

    return run


def _probe_focused_job(ancestors: int) -> Callable[["_UiaWorker"], Any]:
    def run(worker: _UiaWorker) -> ElementProbe | None:
        client = worker._client
        if client is None:
            return None
        _, uia, _ = client
        return worker.probe(uia.GetFocusedElement(), ancestors)

    return run


def _probe_call(job: Callable[["_UiaWorker"], Any], timeout_s: float) -> ElementProbe | None:
    """Run one read-only probe job, failing open (and backing off) on a stalled provider."""
    global _probe_consecutive_timeouts, _probe_backoff_until, _probe_calls, _probe_hits, _probe_timeouts
    with _PROBE_LOCK:
        if time.monotonic() < _probe_backoff_until:
            return None
        _probe_calls += 1
    result = _WORKER.call(job, timeout_s)
    hit = isinstance(result, ElementProbe)
    outcome = _WORKER.last_outcome
    with _PROBE_LOCK:
        if hit:
            _probe_hits += 1
        if hit or outcome == "ok":
            _probe_consecutive_timeouts = 0
        elif outcome == "timeout":
            _probe_timeouts += 1
            _probe_consecutive_timeouts += 1
            if _probe_consecutive_timeouts >= PROBE_TIMEOUT_BACKOFF_AFTER:
                _probe_consecutive_timeouts = 0
                _probe_backoff_until = time.monotonic() + PROBE_TIMEOUT_BACKOFF_S
    return result if hit else None


def probe_point(
    px: int,
    py: int,
    *,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
    prepare: Callable[[], None] | None = None,
    ancestors: int = PROBE_ANCESTORS,
) -> ElementProbe | None:
    """Describe the element under physical point `(px, py)`. `None` when UIA cannot answer."""
    global _probe_warm
    if prepare is not None:
        _WORKER.ensure_started(prepare)
    if not _probe_warm:
        # The first real query after the UIA client is created can be answered from a tree that
        # has not caught up with the current window layout, which made the safety gate ask about
        # a close button the click never targeted. Burn one query to let the tree settle.
        _probe_warm = True
        _probe_call(_probe_point_job(int(px), int(py), ancestors), timeout_s)
        return None
    return _probe_call(_probe_point_job(int(px), int(py), ancestors), timeout_s)


def probe_focused(
    *,
    timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
    prepare: Callable[[], None] | None = None,
    ancestors: int = PROBE_ANCESTORS,
) -> ElementProbe | None:
    """Describe the element that currently owns keyboard focus (used before `type`)."""
    if prepare is not None:
        _WORKER.ensure_started(prepare)
    return _probe_call(_probe_focused_job(ancestors), timeout_s)


def _handle_at_point_job(px: int, py: int) -> Callable[["_UiaWorker"], Any]:
    def run(worker: _UiaWorker) -> int:
        client = worker._client
        if client is None or _wintypes is None:
            return -1
        _, uia, _ = client
        element = uia.ElementFromPoint(_wintypes.POINT(int(px), int(py)))  # type: ignore[union-attr]
        if not element or not _element_contains_point(element, int(px), int(py)):
            return -1
        rect = _rect_of(element)
        if rect is not None:
            left, top, right, bottom = rect
            if (right - left) > PROBE_CONTAINER_MAX_W or (bottom - top) > PROBE_CONTAINER_MAX_H:
                deeper = _descend_to_point(worker, element, int(px), int(py))
                if deeper is None:
                    return -1  # dead space inside a container: there is nothing to invoke
                element = deeper
        return worker.remember(element)

    return run


def handle_at_point(px: int, py: int, *, timeout_s: float = DEFAULT_INVOKE_TIMEOUT_S) -> int:
    """Handle of the deepest control under physical point `(px, py)`, or -1. Read-only.

    The safety gate resolves a click in the brain process, so the client that performs it has
    no snap handle of its own. Re-reading the control under that exact point keeps the
    `Invoke()` retry on the element the gate judged, never on a neighbour.
    """
    result = _WORKER.call(_handle_at_point_job(int(px), int(py)), timeout_s)
    try:
        return int(result)
    except (TypeError, ValueError):
        return -1


def invoke_element(handle: int, *, timeout_s: float = DEFAULT_INVOKE_TIMEOUT_S) -> bool:
    """Call `Invoke()` on a previously snapped element (same worker thread / COM apartment)."""
    if handle < 0:
        return False
    return bool(_WORKER.call(lambda worker: worker.invoke(handle), timeout_s))


def element_has_invoke(handle: int, *, timeout_s: float = 0.050) -> bool:
    """True when a previously snapped element exposes the Invoke pattern.

    `SnapResult.invoke` is only filled in for *unnamed* candidates (probing every named
    element would cost one extra COM call on the happy path), so the executor asks here
    lazily - and only after a click that changed nothing.
    """
    if handle < 0:
        return False
    return bool(_WORKER.call(lambda worker: worker.has_invoke(handle), timeout_s))


def prewarm(*, prepare: Callable[[], None] | None = None, timeout_s: float = 0.5, blocking: bool = True) -> bool:
    """Start the worker and warm COM/UIA up off the action path. Returns True when ready.

    The worker itself issues one read-only `ElementFromPoint` right after creating its
    client, so the first real snap does not pay the ~60-90 ms lazy COM cost. With
    `blocking=False` this only kicks the thread off and returns immediately.
    """
    if not UIA_SNAP_ENABLED:
        return False
    _WORKER.ensure_started(prepare)
    if not blocking:
        return False
    if not _WORKER.ready:
        _WORKER.call(lambda worker: worker.collect(0, 0), timeout_s)
    return _WORKER.ready and _WORKER.error == ""


def worker_stats() -> dict[str, Any]:
    active, remaining = backoff_state()
    with _PROBE_LOCK:
        probe_backoff = max(0.0, _probe_backoff_until - time.monotonic())
        probe_stats = {
            "probe_calls": _probe_calls,
            "probe_hits": _probe_hits,
            "probe_timeouts": _probe_timeouts,
            "probe_backoff_remaining_s": round(probe_backoff, 3),
        }
    return {
        "ready": _WORKER.ready,
        "error": _WORKER.error,
        "jobs": _WORKER.jobs,
        "timeouts": _WORKER.timeouts,
        "errors": _WORKER.errors,
        "dropped": _WORKER.dropped,
        "last_outcome": _WORKER.last_outcome,
        "backoff_active": active,
        "backoff_remaining_s": round(remaining, 3),
        **probe_stats,
    }
