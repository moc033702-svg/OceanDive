"""MiniSkydive Protocol v1 WebSocket bridge (`/v1/session`) for MiniSkydive.app.

Connects the native macOS Swift App shell (ScreenCaptureKit + MicStreamer + native
Quartz/AX Executor + floating Buddy/HUD overlay) directly to `SkyDiveRuntime`:
  - Incoming 24 kHz PCM16 audio -> local Silero ONNX VAD -> OpenAI-compatible Qwen3-ASR-1.7B HTTP
  - Incoming JPEG screen frames -> live memory + timestamped `history.txt` / `frames/`
  - Outgoing fast no-CoT actions -> translated from 0..1000 grid to frame pixels and
    dispatched immediately line-by-line via `computer.commands` to the macOS App
  - Post-action low-thinking JSON reflection -> shared 32K KV-cache multi-turn history
"""
from __future__ import annotations

import asyncio
import copy
import json
import math
import re
import struct
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from typing import Any

import numpy as np
from PIL import Image
from starlette.websockets import WebSocket, WebSocketDisconnect

from ..actions.esc_monitor import GlobalEscMonitor
from ..actions.executor import (
    ActionExecutor,
    MacOSExecutor,
    _catmull_rom_smooth,
    capture_macos_screen,
    capture_platform_screen,
    make_platform_executor,
    normalize_device_target,
)
from ..actions.parser import match_instant_clear, match_instant_partial_prep
from ..actions.risk import ElementInfo, assess_command
from ..agent.runtime import SkyDiveRuntime, _OVERLAY_VERBS
from ..audio.kws import KWSConfig, LocalKeywordSpotter, make_kws
from ..context.history_store import HistoryStore
from ..llm.realtime_bridge import RealtimeSessionBridge, resolve_realtime_provider
from ..types import ActionCommand, ActionResult, EngineEvent, ScreenFrame

MEDIA_HEADER = struct.Struct(">BdI")
MODES = {"dry-run", "background", "drive"}
_VOICE_FILLERS = {
    "嗯", "啊", "呃", "哦", "唉", "喂", "うん", "ん", "あ",
    "uh", "um", "hm", "hmm", "ah", "oh", "okay", "ok", "yeah", "yep", "yes", "no", "can", "too", "p", "a", "i",
}
_INCOMPLETE_PARTIAL_PREFIXES = {
    "你好", "你好帮", "你好帮我", "你好帮我把", "你好请", "你好请帮我",
    "帮我", "帮我把", "帮我看", "帮我看看", "请帮我", "请帮我把", "请问", "我说的是", "我说", "我想", "那个", "就是",
}
_CJK_OR_LATIN_RE = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")


def _is_voice_filler(text: str) -> bool:
    cleaned = text.strip().strip("。，！？,.!?…~～、 ")
    if not cleaned:
        return True
    if cleaned.lower() in _VOICE_FILLERS:
        return True
    # Filter short non-CJK/non-Latin background-music ASR hallucinations (e.g., stray Devanagari/Thai/Arabic)
    if len(cleaned) <= 18 and not _CJK_OR_LATIN_RE.search(cleaned):
        return True
    return False


def _is_incomplete_partial_prefix(text: str) -> bool:
    """Filter bare greetings/lead-ins during mid-speech partial ASR so they don't waste LLM calls."""
    compact = re.sub(r"[\s。，！？,.!?…~～、]+", "", text or "")
    return compact in _INCOMPLETE_PARTIAL_PREFIXES


_RESAMPLE_BANK_CACHE: dict[tuple[int, int], tuple[int, int, np.ndarray]] = {}
_RESAMPLE_TAPS = 32


def _resample_bank(src_rate: int, dst_rate: int) -> tuple[int, int, np.ndarray]:
    from math import gcd

    key = (int(src_rate), int(dst_rate))
    cached = _RESAMPLE_BANK_CACHE.get(key)
    if cached is not None:
        return cached
    g = gcd(key[0], key[1])
    up, down = key[1] // g, key[0] // g
    taps = _RESAMPLE_TAPS
    pad_left = taps // 2 - 1
    cut = min(1.0, key[1] / float(key[0])) * 0.9
    phases = np.arange(up, dtype=np.float64)[:, None]
    taps_idx = np.arange(taps, dtype=np.float64)[None, :]
    d = taps_idx - pad_left - (phases / float(up))
    arg = np.clip(1.0 - (d / (taps / 2.0)) ** 2, 0.0, None)
    kaiser = np.i0(6.0 * np.sqrt(arg)) / np.i0(6.0)
    weights = (cut * np.sinc(cut * d) * kaiser).astype(np.float32)
    weights /= weights.sum(axis=1, keepdims=True)
    bank = (up, down, weights)
    _RESAMPLE_BANK_CACHE[key] = bank
    return bank


def resample_pcm16(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Band-limited polyphase PCM16 mono resampler (24 kHz mic -> 16 kHz KWS/VAD/ASR).

    Kaiser-windowed sinc FIR removes >8 kHz components before 24 kHz -> 16 kHz downsampling,
    avoiding the aliasing that plain linear interpolation folds into the speech band.
    """
    if src_rate == dst_rate or len(pcm) < 4 or src_rate <= 0 or dst_rate <= 0:
        return pcm
    samples = np.frombuffer(pcm[: len(pcm) & ~1], dtype=np.int16).astype(np.float32)
    n_src = samples.shape[0]
    n_dst = max(1, int(round(n_src * dst_rate / float(src_rate))))
    up, down, weights = _resample_bank(src_rate, dst_rate)
    pad_left = _RESAMPLE_TAPS // 2 - 1
    padded = np.pad(samples, (0, _RESAMPLE_TAPS + 2), mode="edge")
    m = np.arange(n_dst, dtype=np.int64)
    left = ((m * down) // up) - pad_left
    idx = left[:, None] + np.arange(_RESAMPLE_TAPS, dtype=np.int64)[None, :] + pad_left
    phase = (m * down) % up
    out = np.einsum("nk,nk->n", padded[idx], weights[phase])
    return np.clip(np.rint(out), -32768, 32767).astype(np.int16).tobytes()


def _frame_size(frame: ScreenFrame | None) -> tuple[int, int]:
    return (
        frame.width if frame and frame.width > 0 else 1470,
        frame.height if frame and frame.height > 0 else 956,
    )


def _pixel(value: float, size: int, coord_space: str) -> int:
    px = value if coord_space == "pixel" else value / 1000.0 * (size - 1)
    return max(0, min(size - 1, round(px)))


def _ink_payload(
    cmd: ActionCommand,
    frame: ScreenFrame | None,
    coord_space: str,
    model_frame: ScreenFrame | None = None,
) -> dict[str, Any]:
    """Send both screenshot pixels and unit coordinates for clients without a capture mapping."""
    shape, args = cmd.verb.lower(), cmd.args
    params: dict[str, Any] = {}
    payload: dict[str, Any] = {"shape": shape, "params": params}
    if "color" in args:
        payload["color"] = args["color"]
    if "ttl" in args:
        payload["ttl_ms"] = int(args["ttl"])
    if shape in ("caption", "label"):
        params["text"] = args["text"]
    if shape in ("clear", "caption"):
        return payload

    w, h = _frame_size(frame)
    src_w = model_frame.width if model_frame and model_frame.width > 0 else w
    src_h = model_frame.height if model_frame and model_frame.height > 0 else h
    params.update(frame_w=w, frame_h=h)

    def _scaled_px(value: float, size: int, src_size: int) -> int:
        if coord_space == "pixel" and src_size != size:
            return _pixel(float(value) * (size / float(src_size)), size, "pixel")
        return _pixel(float(value), size, coord_space)

    def norm(value: float, src_size: int) -> float:
        return min(1.0, max(0.0, float(value) / (src_size if coord_space == "pixel" else 1000.0)))

    if shape == "label":
        x, y = args["x"], args["y"]
        params.update(
            x=_scaled_px(x, w, src_w),
            y=_scaled_px(y, h, src_h),
            nx=norm(x, src_w),
            ny=norm(y, src_h),
            bg=args.get("bg", True),
        )
    else:
        params["points"] = [[_scaled_px(x, w, src_w), _scaled_px(y, h, src_h)] for x, y in args["points"]]
        params["norm_points"] = [[norm(x, src_w), norm(y, src_h)] for x, y in args["points"]]
        if "width" in args:
            params["width"] = args["width"]
    return payload


def translate_command_to_skydive(
    cmd: ActionCommand,
    frame: ScreenFrame | None,
    *,
    display_id: int = 0,
    coord_space: str = "normalized",
    model_frame: ScreenFrame | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    """Translate an ActionCommand into MiniSkydive Swift CommandParser grammar.

    Returns `(wire_line, target_dict)`. `wire_line` is `None` for verbs that should be
    handled locally on the brain side (e.g. `open_app`, `noop`).
    """
    verb = cmd.verb.lower()
    args = cmd.args
    w, h = _frame_size(frame)
    src_w = model_frame.width if model_frame and model_frame.width > 0 else w
    src_h = model_frame.height if model_frame and model_frame.height > 0 else h

    def _px(nx: Any, ny: Any) -> tuple[int, int]:
        if coord_space == "pixel":
            sx = float(nx) * (w / float(src_w)) if src_w != w else float(nx)
            sy = float(ny) * (h / float(src_h)) if src_h != h else float(ny)
            return max(0, min(w - 1, int(round(sx)))), max(0, min(h - 1, int(round(sy))))
        return _pixel(float(nx), w, coord_space), _pixel(float(ny), h, coord_space)

    if verb in _OVERLAY_VERBS:
        parts = [verb]
        if verb in ("pen", "marker"):
            parts.extend(f"{x} {y}" for x, y in (_px(*point) for point in args["points"]))
        if verb == "label":
            x, y = _px(args["x"], args["y"])
            parts.append(f"{x} {y}")
        if verb in ("caption", "label"):
            parts.append(json.dumps(args["text"], ensure_ascii=False))
        if "color" in args:
            parts.append(f"color={args['color']}")
        if "width" in args:
            parts.append(f"width={args['width']:g}")
        if verb == "label":
            parts.append("bg=on" if args.get("bg", True) else "bg=off")
        if "ttl" in args:
            parts.append(f"ttl={args['ttl']}")
        return " ".join(parts), None

    if verb == "move":
        px, py = _px(args["x"], args["y"])
        return f"move {px} {py}", {"x": px, "y": py, "display": display_id}
    if verb == "click":
        px, py = _px(args["x"], args["y"])
        btn = str(args.get("button", "left")).lower()
        line = f"click {px} {py}" if btn == "left" else f"click {px} {py} {btn}"
        return line, {"x": px, "y": py, "display": display_id}
    if verb == "double_click":
        px, py = _px(args["x"], args["y"])
        return f"double {px} {py}", {"x": px, "y": py, "display": display_id}
    if verb == "right_click":
        px, py = _px(args["x"], args["y"])
        return f"click {px} {py} right", {"x": px, "y": py, "display": display_id}
    if verb == "drag":
        x1, y1 = _px(args["x1"], args["y1"])
        x2, y2 = _px(args["x2"], args["y2"])
        return f"drag {x1} {y1} {x2} {y2}", {"x": x1, "y": y1, "display": display_id}
    if verb == "scroll":
        px, py = _px(args["x"], args["y"])
        dx = int(args.get("dx", 0))
        dy = int(args.get("dy", 0))
        return f"scroll {px} {py} {dx} {dy}", {"x": px, "y": py, "display": display_id}
    if verb == "type":
        text = str(args.get("text", ""))
        if not text:
            return None, None
        return f"type {json.dumps(text, ensure_ascii=False)}", None
    if verb in ("press", "hotkey"):
        keys = [str(k).strip().lower() for k in args.get("keys", []) if str(k).strip()]
        if not keys:
            return None, None
        return f"press {'+'.join(keys)}", None
    if verb == "wait":
        ms = max(0, min(10_000, int(args.get("ms", 200))))
        return f"wait {ms}", None
    if verb == "done":
        text = str(args.get("text", ""))
        return f"done {json.dumps(text, ensure_ascii=False)}", None
    if verb in ("open_app", "open_url", "say", "noop", "escalate"):
        return None, None
    return None, None


def _build_ink_stroke(
    cmd: ActionCommand,
    frame: ScreenFrame | None,
    coord_space: str,
    model_frame: ScreenFrame | None = None,
) -> tuple[list[list[float]], str, int, int]:
    """Build smoothed pixel-space polyline points and semantic brush color for live desktop overlay ink."""
    fw = frame.width if frame and frame.width > 0 else 1470
    fh = frame.height if frame and frame.height > 0 else 956
    src_w = model_frame.width if model_frame and model_frame.width > 0 else fw
    src_h = model_frame.height if model_frame and model_frame.height > 0 else fh

    def _to_px(x: float, y: float) -> tuple[float, float]:
        if coord_space == "pixel":
            sx = float(x) * (fw / float(src_w)) if src_w != fw else float(x)
            sy = float(y) * (fh / float(src_h)) if src_h != fh else float(y)
            return (max(0.0, min(float(fw), sx)), max(0.0, min(float(fh), sy)))
        return (
            max(0.0, min(1000.0, float(x))) / 1000.0 * fw,
            max(0.0, min(1000.0, float(y))) / 1000.0 * fh,
        )

    v = cmd.verb.lower()
    a = cmd.args
    if v == "circle":
        cx, cy = _to_px(float(a["cx"]), float(a["cy"]))
        rx_pt, _ = _to_px(float(a["cx"]) + float(a["r"]), float(a["cy"]))
        r = max(2.0, abs(rx_pt - cx))
        segs = max(16, min(72, int(a.get("segments", 36))))
        pts = [[round(cx + r * math.cos(2.0 * math.pi * i / segs), 1), round(cy + r * math.sin(2.0 * math.pi * i / segs), 1)] for i in range(segs + 1)]
        return pts, "gold", fw, fh

    if v == "ellipse":
        cx, cy = _to_px(float(a["cx"]), float(a["cy"]))
        rx_pt, _ = _to_px(float(a["cx"]) + float(a["rx"]), float(a["cy"]))
        _, ry_pt = _to_px(float(a["cx"]), float(a["cy"]) + float(a["ry"]))
        rx, ry = max(2.0, abs(rx_pt - cx)), max(2.0, abs(ry_pt - cy))
        rad = math.radians(float(a.get("angle", 0.0)))
        ca, sa = math.cos(rad), math.sin(rad)
        segs = max(16, min(72, int(a.get("segments", 36))))
        pts = []
        for i in range(segs + 1):
            th = 2.0 * math.pi * i / segs
            lx, ly = rx * math.cos(th), ry * math.sin(th)
            pts.append([round(cx + lx * ca - ly * sa, 1), round(cy + lx * sa + ly * ca, 1)])
        # Lower-canvas small angled ellipses (e.g. leaves along a stem) render in emerald; petals in rose
        col = "emerald" if (cy > fh * 0.56 and max(rx, ry) < min(fw, fh) * 0.11) else "rose"
        return pts, col, fw, fh

    if v == "stroke":
        raw_pts = [_to_px(float(p[0]), float(p[1])) for p in (a.get("points") or []) if len(p) >= 2]
        smooth = _catmull_rom_smooth(raw_pts)
        pts = [[round(px, 1), round(py, 1)] for px, py in smooth]
        if len(raw_pts) >= 2:
            dx = abs(raw_pts[-1][0] - raw_pts[0][0])
            dy = raw_pts[-1][1] - raw_pts[0][1]
            col = "emerald" if dy > max(40.0, dx * 1.1) else "sky"
        else:
            col = "sky"
        return pts, col, fw, fh

    return [], "sky", fw, fh


class _SkydiveWireExecutor:
    """ActionExecutor bridging `SkyDiveRuntime` fast-action stream -> `Skydive-Agent.app`."""

    def __init__(self, session: "SkydiveAppSession") -> None:
        self._session = session
        self._local_macos = MacOSExecutor(coord_space=session.base_runtime.cfg.agent.coord_space)
        self._alt_executors: dict[tuple[str, str], ActionExecutor] = {}
        self._gate_point: tuple[tuple[str, Any, Any], tuple[int, int]] | None = None

    def _local_executor(self) -> ActionExecutor:
        target = self._session._resolved_target()
        if target == "macos":
            return self._local_macos
        cfg_a = self._session.runtime.cfg.agent
        key = (target, cfg_a.adb_serial)
        ex = self._alt_executors.get(key)
        if ex is None:
            ex = make_platform_executor(
                target=target,
                dry_run=False,
                coord_space=cfg_a.coord_space,
                adb_serial=cfg_a.adb_serial,
                adb_path=cfg_a.adb_path,
            )
            self._alt_executors[key] = ex
        return ex

    def probe_element(self, cmd: ActionCommand, frame: ScreenFrame | None) -> ElementInfo | None:
        """Safety-gate hook: describe what this action is about to hit (read-only).

        The client executes the wire line on this same machine, so the brain answers the probe
        with its own local executor, which maps model coordinates exactly like the wire
        translation does. Returns `None` in dry-run, for a remote client, or when UIA cannot
        answer, so the gate degrades to its command-only rules.
        """
        self._gate_point = None
        if self._session.mode == "dry-run" or not self._session.client_is_local():
            return None
        if self._session._resolved_target() != "windows":
            return None
        probe = getattr(self._local_executor(), "probe_element", None)
        if probe is None:
            return None
        try:
            element = probe(cmd, frame)
        except Exception:
            return None
        self._note_gate_point(cmd)
        return element

    def probe_drop_element(self, cmd: ActionCommand, frame: ScreenFrame | None) -> ElementInfo | None:
        """Safety-gate hook: describe what a drag would drop onto (read-only).

        Same guards as `probe_element`. A drag is never snapped, so there is no gate point to note.
        """
        if self._session.mode == "dry-run" or not self._session.client_is_local():
            return None
        if self._session._resolved_target() != "windows":
            return None
        probe = getattr(self._local_executor(), "probe_drop_element", None)
        if probe is None:
            return None
        try:
            return probe(cmd, frame)
        except Exception:
            return None

    def _note_gate_point(self, cmd: ActionCommand) -> None:
        """Remember where the gate decided this click lands, so the client clicks exactly there.

        The brain probes and the client clicks, in two processes: without this the client would
        snap again on its own and could land on a control the gate never judged.
        """
        resolved = getattr(self._local_executor(), "resolved_pointer", None)
        args = cmd.args or {}
        if not resolved or resolved[0] != cmd.verb.lower():
            return
        raw_x, raw_y = args.get("x"), args.get("y")
        if raw_x is None or raw_y is None:
            return
        self._gate_point = ((cmd.verb.lower(), raw_x, raw_y), (int(resolved[3]), int(resolved[4])))

    def _take_gate_point(self, cmd: ActionCommand) -> tuple[int, int] | None:
        noted = self._gate_point
        self._gate_point = None
        if noted is None:
            return None
        args = cmd.args or {}
        if noted[0] != (cmd.verb.lower(), args.get("x"), args.get("y")):
            return None
        return noted[1]

    async def execute(self, cmd: ActionCommand, frame: ScreenFrame | None) -> ActionResult:
        t0 = time.perf_counter()
        verb = cmd.verb.lower()

        if verb in ("noop", "escalate"):
            return ActionResult(command=cmd, ok=True, elapsed_ms=0.0, simulated=(self._session.mode == "dry-run"))

        # Visual-only commands never wait for an OS command acknowledgement,
        # even in dry-run or before the first ScreenCaptureKit frame.
        if verb in _OVERLAY_VERBS:
            use_frame = self._session.latest_app_frame or frame
            payload = _ink_payload(cmd, use_frame, self._session.runtime.cfg.agent.coord_space, model_frame=frame)
            await self._session.emit("ink.draw", **payload)
            if verb == "caption":
                self._session.append_task_note(cmd.args["text"])
            return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0, simulated=False)

        if verb == "say":
            text = str(cmd.args.get("text", "")).strip()
            if text:
                print(f"[SAY] {text}", flush=True)
                self._session.mark_fast_said()
                await self._session._emit_say(text, speak=True)
                self._session.append_task_note(text)
            return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0, simulated=False)

        if verb == "open_app":
            app_name = str(cmd.args.get("text", "")).strip()
            print(f"[APP] open_app {app_name}", flush=True)
            await self._session._emit_say(f"正在打开 {app_name}", speak=False)
            if self._session.mode == "dry-run":
                return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0, simulated=True)
            res = await self._local_executor().execute(cmd, frame)
            return res

        if verb == "open_url":
            url = str(cmd.args.get("text", "")).strip()
            print(f"[URL] open_url {url}", flush=True)
            await self._session._emit_say(f"正在打开 {url[:60]}", speak=False)
            if self._session.mode == "dry-run":
                return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0, simulated=True)
            res = await self._local_executor().execute(cmd, frame)
            return res

        if verb in ("stroke", "circle", "ellipse", "mouse_down", "mouse_up"):
            is_android = self._session._resolved_target() == "android"
            use_frame = frame if is_android else (self._session.latest_app_frame or frame)
            if verb in ("stroke", "circle", "ellipse") and not is_android:
                pts, color, fw, fh = _build_ink_stroke(
                    cmd,
                    use_frame,
                    self._session.runtime.cfg.agent.coord_space,
                    model_frame=frame,
                )
                if len(pts) >= 2:
                    if (
                        self._session.runtime.cfg.agent.virtual_cursor
                        and "virtual_cursor" in self._session.client_capabilities
                    ):
                        end_pt = pts[-1]
                        await self._session.emit(
                            "cursor.move",
                            x=int(round(end_pt[0])),
                            y=int(round(end_pt[1])),
                            nx=round(min(1.0, max(0.0, float(end_pt[0]) / max(1.0, float(fw)))), 4),
                            ny=round(min(1.0, max(0.0, float(end_pt[1]) / max(1.0, float(fh)))), 4),
                            verb=verb,
                            display=self._session.display_id,
                        )
                    await self._session.emit(
                        "ink.draw",
                        shape="path",
                        color=color,
                        ttl_ms=14000,
                        params={"points": pts, "frame_w": fw, "frame_h": fh, "width": 4.8},
                    )
            if self._session.mode == "dry-run":
                return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0, simulated=True)
            return await self._local_executor().execute(cmd, use_frame)

        # Android phone target (ADB) or headless/WebConsole session without an App ScreenCaptureKit stream:
        # execute touch/GUI/keyboard/wait actions directly via the resolved target executor.
        target_kind = self._session._resolved_target()
        if (target_kind == "android" or self._session.latest_app_frame is None) and (
            verb == "done"
            or (
                self._session.mode != "dry-run"
                and verb in (
                    "move", "click", "double_click", "right_click", "drag", "scroll",
                    "type", "press", "hotkey", "wait",
                )
            )
        ):
            if frame and frame.width > 0 and frame.height > 0:
                if "x" in cmd.args and "y" in cmd.args:
                    await self._session.emit(
                        "touch.ripple",
                        nx=max(0.0, min(1.0, float(cmd.args["x"]) / frame.width)),
                        ny=max(0.0, min(1.0, float(cmd.args["y"]) / frame.height)),
                    )
                elif "x2" in cmd.args and "y2" in cmd.args:
                    await self._session.emit(
                        "touch.ripple",
                        nx=max(0.0, min(1.0, float(cmd.args["x2"]) / frame.width)),
                        ny=max(0.0, min(1.0, float(cmd.args["y2"]) / frame.height)),
                    )
            return await self._local_executor().execute(cmd, frame)

        use_frame = self._session.latest_app_frame or frame
        wire_line, target = translate_command_to_skydive(
            cmd,
            use_frame,
            display_id=self._session.display_id,
            coord_space=self._session.runtime.cfg.agent.coord_space,
            model_frame=frame,
        )
        if wire_line is None:
            return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0)

        if self._session.mode == "dry-run":
            print(f"[DRY-RUN] {wire_line}", flush=True)
            return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0, simulated=True)

        cmd_id = self._session.next_cmd_id()
        await self._session.emit("computer.safety.started", cmd_id=cmd_id)
        assessment = assess_command(cmd)
        await self._session.emit(
            "computer.safety.finished",
            cmd_id=cmd_id,
            outcome="allow",
            risk={"safe": 0.05, "notice": 0.35, "confirm": 0.8, "block": 1.0}.get(assessment.level, 0.5),
            reason=assessment.reason,
            level=assessment.level,
            category=assessment.category,
        )
        await self._session.set_label("Working", detail="Action")

        item: dict[str, Any] = {
            "cmd_id": cmd_id,
            "line": wire_line,
            "seq": self._session.latest_app_seq,
            "frame_seq": self._session.latest_app_seq,
            "mode": self._session.mode,
        }
        gate_point = self._take_gate_point(cmd)
        if gate_point is not None:
            # Physical desktop pixels the safety gate already snapped to and probed.
            item["gate_point"] = {"x": gate_point[0], "y": gate_point[1]}
        if target is not None:
            item["target"] = target
            if (
                self._session.runtime.cfg.agent.virtual_cursor
                and "virtual_cursor" in self._session.client_capabilities
                and self._session._resolved_target() != "android"
            ):
                fw, fh = _frame_size(use_frame)
                tx = int(target.get("x", 0))
                ty = int(target.get("y", 0))
                await self._session.emit(
                    "cursor.move",
                    x=tx,
                    y=ty,
                    nx=round(min(1.0, max(0.0, float(tx) / max(1.0, float(fw)))), 4),
                    ny=round(min(1.0, max(0.0, float(ty) / max(1.0, float(fh)))), 4),
                    verb=verb,
                    display=self._session.display_id,
                )

        t_dispatch = time.perf_counter()
        reply = await self._session.request_cmd(cmd_id, item, timeout=30.0)
        ack_ms = round((time.perf_counter() - t_dispatch) * 1000.0, 1)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        ok = bool(reply and reply.get("ok") is True)
        err = None if ok else ((reply or {}).get("error") or "no acknowledgement")
        raw_exec_ms = (reply or {}).get("exec_ms")
        client_exec_ms = (
            round(float(raw_exec_ms), 1)
            if isinstance(raw_exec_ms, (int, float)) and not isinstance(raw_exec_ms, bool) and raw_exec_ms >= 0
            else None
        )
        local_fb_ms: float | None = None

        if not ok and err in ("no_frame_mapping", "accessibility_not_granted") and self._session.mode != "dry-run":
            # App ScreenCaptureKit / Accessibility TCC not granted on ad-hoc bundle -> fall back seamlessly to local executor.
            print(f"[EXEC] App returned {err} for `{cmd.raw}`; falling back to local executor", flush=True)
            t_fb0 = time.perf_counter()
            local_res = await self._local_executor().execute(cmd, frame)
            local_fb_ms = round((time.perf_counter() - t_fb0) * 1000.0, 1)
            ok = local_res.ok
            err = local_res.error
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

        raw_ttft = getattr(self._session.runtime.llm, "last_ttft_ms", None)
        if raw_ttft is None and self._session._realtime is not None:
            raw_ttft = self._session._realtime.last_ttft_ms
        ttft_ms = (
            round(float(raw_ttft), 1)
            if isinstance(raw_ttft, (int, float)) and not isinstance(raw_ttft, bool) and raw_ttft > 0
            else None
        )
        asr_ms = self._session.consume_asr_elapsed_ms()
        net_ms = round(max(0.0, ack_ms - client_exec_ms), 1) if client_exec_ms is not None else None

        await self._session.emit(
            "clock.report",
            cmd_id=cmd_id,
            asr_ms=asr_ms,
            obs=None,
            net=net_ms,
            inf=ttft_ms,
            ack_ms=ack_ms,
            line=None,
            disp=ack_ms,
            app=client_exec_ms,
            fb=local_fb_ms,
        )
        return ActionResult(
            command=cmd,
            ok=ok,
            error=err,
            elapsed_ms=elapsed_ms,
            simulated=(self._session.mode == "dry-run"),
        )


class SkydiveAppSession:
    """One connected `Skydive-Agent.app` WebSocket session backed by `SkyDiveRuntime`."""

    def __init__(self, ws: WebSocket, base_runtime: SkyDiveRuntime) -> None:
        self.ws = ws
        self.base_runtime = base_runtime
        self.session_id = "s_" + uuid.uuid4().hex[:16]
        self._t0 = time.monotonic()
        self._send_lock = asyncio.Lock()

        self.mode: str = "dry-run"
        self.modes: set[str] = {"dry-run"}
        self.drive_consent: bool = False
        self.display_id: int = 0
        self.target_app: str | None = None
        self.status_label: str = "Listening"
        self.status_detail: str | None = None
        self.client_state: dict[str, Any] = {}

        self.live_on: bool = True
        self._ptt_active: bool = False
        self._ptt_audio = bytearray()
        self._wake: LocalKeywordSpotter | None = None
        self._wake_armed_until: float = 0.0
        self._wake_seen_in_utterance: bool = False
        self._wake_held_pcm: bytes | None = None
        self._wake_hold_task: asyncio.Task[Any] | None = None
        self._wake_expiry_task: asyncio.Task[Any] | None = None
        self._utterance_armed: bool = False
        self._wake_kws_early: bool = False
        self._utterance_was_armed: bool = False
        self._audio_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="oceandive-audio")
        self._live_audio_guard_until: float = 0.0
        self._last_say_text: str = ""
        self._last_say_at: float = 0.0
        self._audio_logged_nonzero: bool = False
        self._asr_tasks: set[asyncio.Task[Any]] = set()
        self._live_asr_tasks: set[asyncio.Task[Any]] = set()
        self._ptt_asr_tasks: set[asyncio.Task[Any]] = set()
        self._ptt_asr_gen: int = 0
        self._asr_in_flight: int = 0
        self._utterance_gen: int = 0
        self._speech_cancel_gen: int = 0
        self._early_dispatch_tasks: set[asyncio.Task[Any]] = set()
        self._partial_asr_task: asyncio.Task[Any] | None = None
        self._last_partial_text: str = ""
        self._early_acted_count: int = 0
        self._early_attempt_count: int = 0
        self._last_early_partial_len: int = 0
        self._last_watch_at: float = 0.0
        self._consecutive_watch_noops: int = 0
        self._last_bg_archive_at: float = 0.0
        self._last_live_frame_push_at: float = 0.0
        self._watch_paused_by_escape: bool = False
        self._cmd_serial: int = 0
        self._pending: dict[str, asyncio.Future[Any]] = {}

        self.latest_app_frame: ScreenFrame | None = None
        self.latest_app_seq: int = 0
        self._last_app_frame_at: float = 0.0
        self.client_capabilities: set[str] = set()
        self._app_frames_by_seq: dict[int, ScreenFrame] = {}
        self._fresh_frame_futures: dict[str, asyncio.Future[ScreenFrame | None]] = {}
        self._local_watch_seq: int = 0
        self._local_watch_prev_gray: np.ndarray | None = None
        self._local_watch_task: asyncio.Task[Any] | None = None
        self._frame_ready = asyncio.Event()

        self._task_serial: int = 0
        self._active_task_id: str | None = None
        self._tasks: dict[str, dict[str, Any]] = {}
        self._pending_asr_elapsed_ms: float | None = None
        self._step_fast_said: bool = False
        self._has_emitted_ink: bool = False
        self._utterance_emitted_ink: bool = False
        self._esc_monitor: GlobalEscMonitor | None = None
        self._realtime: RealtimeSessionBridge | None = None

        # Build a session-scoped SkyDiveRuntime with isolated KV memory, history, VAD,
        # and per-session LLM headers/image-dedup tracking (reusing the HTTP pool + ASR client).
        cfg = copy.deepcopy(base_runtime.cfg)
        cfg.agent.auto_capture_screen = False
        self._wire_executor = _SkydiveWireExecutor(self)
        session_llm = (
            base_runtime.llm.for_session(self.session_id)
            if hasattr(base_runtime.llm, "for_session")
            else base_runtime.llm
        )
        memory_id = (
            cfg.context.desktop_memory_id
            if cfg.context.persistent_desktop_memory
            else self.session_id
        )
        self.runtime = SkyDiveRuntime(
            cfg,
            llm=session_llm,
            asr=base_runtime.asr,
            executor=self._wire_executor,
            history=HistoryStore(
                cfg.context.runs_dir,
                session_id=memory_id,
                include_legacy_sessions=cfg.context.persistent_desktop_memory,
            ),
            frame_provider=self._provide_latest_frame,
            fresh_frame_provider=self._capture_fresh_frame,
        )
        self.runtime.on_event(self._on_runtime_event)

    def _now(self) -> float:
        return round(time.monotonic() - self._t0, 6)

    def next_cmd_id(self) -> str:
        self._cmd_serial += 1
        return f"c_{self._cmd_serial:012d}"

    def _realtime_active(self) -> bool:
        return resolve_realtime_provider(self.runtime.cfg.llm) is not None

    async def notify_config_updated(self) -> None:
        if self._realtime is not None:
            await self._realtime.on_config_updated()

    def _ensure_realtime_bridge(self) -> RealtimeSessionBridge:
        if self._realtime is None:
            async def _open_rt_task(title: str) -> None:
                await self._close_active_tasks("stopped", outcome="superseded", reason="superseded_by_new_input")
                self._task_serial += 1
                tid = str(self._task_serial)
                self._active_task_id = tid
                rec = {"task_id": tid, "title": title[:140], "state": "active", "notes": []}
                self._tasks[tid] = rec
                await self.emit("task.updated", **rec)

            async def _close_rt_task(outcome: str, reason: str) -> None:
                await self._close_active_tasks(
                    "done" if outcome == "completed" else "stopped",
                    outcome=outcome,
                    reason=reason,
                )

            self._realtime = RealtimeSessionBridge(
                cfg_getter=lambda: self.runtime.cfg.llm,
                coord_space_getter=lambda: self.runtime.cfg.agent.coord_space,
                max_steps_getter=lambda: self.runtime.cfg.agent.max_steps_per_task,
                latest_frame_getter=lambda: self.latest_app_frame or self._provide_latest_frame(self.latest_app_seq),
                fresh_frame_capturer=self._capture_fresh_frame,
                action_executor=self._wire_executor.execute,
                event_emitter=self.emit,
                label_setter=self.set_label,
                on_task_open=_open_rt_task,
                on_task_close=_close_rt_task,
                pcm24_to_16k=lambda pcm: resample_pcm16(pcm, 24000, 16000),
            )
        return self._realtime

    def _resolved_target(self) -> str:
        return normalize_device_target(self.runtime.cfg.agent.device_target, platform_override=sys.platform)

    def client_is_local(self) -> bool:
        """True when the connected client runs on this same machine (loopback socket)."""
        client = getattr(self.ws, "client", None)
        host = str(getattr(client, "host", "") or "").strip().lower()
        return host in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")

    def _capture_local_target(self, *, max_edge: int, jpeg_quality: int, seq: int) -> ScreenFrame:
        target = self._resolved_target()
        if target == "macos":
            return capture_macos_screen(max_edge=max_edge, jpeg_quality=jpeg_quality, seq=seq)
        cfg_a = self.runtime.cfg.agent
        return capture_platform_screen(
            target=target,
            max_edge=max_edge,
            jpeg_quality=jpeg_quality,
            seq=seq,
            adb_serial=cfg_a.adb_serial,
            adb_path=cfg_a.adb_path,
        )

    def _provide_latest_frame(self, seq: int) -> ScreenFrame:
        max_edge = max(640, self.runtime.cfg.agent.watch_max_edge)
        quality = getattr(self.runtime.cfg.agent, "jpeg_quality", 48)
        target = self._resolved_target()
        if target != "android" and self.latest_app_frame is not None:
            f = self.latest_app_frame
            f = SkyDiveRuntime._downscale_frame(f, max_edge)
            return ScreenFrame(
                jpeg_bytes=f.jpeg_bytes,
                width=f.width,
                height=f.height,
                seq=seq,
                ts=f.ts,
                mime_type=f.mime_type,
            )
        can_local = (
            (target == "android")
            or (target == "macos" and sys.platform == "darwin")
            or (target == "windows" and sys.platform == "win32")
            or (target == "linux" and sys.platform.startswith("linux"))
        )
        if can_local and not self.runtime.cfg.agent.dry_run:
            try:
                return self._capture_local_target(
                    max_edge=max_edge,
                    jpeg_quality=quality,
                    seq=seq,
                )
            except Exception as exc:
                print(f"[SCREEN] Local {target} capture fallback failed: {exc}", flush=True)
        # Fallback synthetic empty frame only if neither App nor local device capture succeeded
        im = Image.new("RGB", (896, 560), (24, 28, 36))
        buf = BytesIO()
        im.save(buf, format="JPEG", quality=60)
        return ScreenFrame(jpeg_bytes=buf.getvalue(), width=896, height=560, seq=seq)

    async def _capture_fresh_frame(self, seq: int) -> ScreenFrame | None:
        """Request a pull-based fresh screenshot from the App or connected Android phone."""
        if self.runtime.cfg.agent.dry_run:
            return None
        t_cf0 = time.perf_counter()
        if self._resolved_target() == "android":
            max_edge = max(640, self.runtime.cfg.agent.watch_max_edge)
            quality = getattr(self.runtime.cfg.agent, "jpeg_quality", 55)
            try:
                res_android = await asyncio.to_thread(
                    self._capture_local_target,
                    max_edge=max_edge,
                    jpeg_quality=quality,
                    seq=seq,
                )
                confirm_ms = round((time.perf_counter() - t_cf0) * 1000.0, 1)
                await self.emit(
                    "frame.confirmed",
                    request_id="adb_pull",
                    seq=res_android.seq,
                    ok=True,
                    confirm_frame_ms=confirm_ms,
                )
                return res_android
            except Exception as exc:
                print(f"[SCREEN] Android fresh post-action capture failed: {exc}", flush=True)
                await self.emit(
                    "frame.confirmed",
                    request_id="adb_pull",
                    seq=seq,
                    ok=False,
                    confirm_frame_ms=round((time.perf_counter() - t_cf0) * 1000.0, 1),
                )
                return None
        if "fresh_frame" not in self.client_capabilities:
            return None
        loop = asyncio.get_running_loop()
        req_id = "fr_" + uuid.uuid4().hex[:16]
        fut: asyncio.Future[ScreenFrame | None] = loop.create_future()
        self._fresh_frame_futures[req_id] = fut
        try:
            await self.emit("media.frame.request", request_id=req_id)
            fresh = await asyncio.wait_for(fut, timeout=0.9)
            await self.emit(
                "frame.confirmed",
                request_id=req_id,
                seq=fresh.seq if fresh is not None else seq,
                ok=fresh is not None,
                confirm_frame_ms=round((time.perf_counter() - t_cf0) * 1000.0, 1),
            )
            return fresh
        except TimeoutError:
            print("[SCREEN] On-demand fresh frame request timed out; falling back", flush=True)
            await self.emit(
                "frame.confirmed",
                request_id=req_id,
                seq=seq,
                ok=False,
                confirm_frame_ms=round((time.perf_counter() - t_cf0) * 1000.0, 1),
            )
            return None
        except Exception as exc:
            print(f"[SCREEN] On-demand fresh frame request failed: {exc}", flush=True)
            return None
        finally:
            self._fresh_frame_futures.pop(req_id, None)

    async def emit(self, kind: str, **data: Any) -> None:
        if kind == "ink.draw":
            is_draw = data.get("shape") != "clear"
            self._has_emitted_ink = is_draw
            if is_draw:
                self._utterance_emitted_ink = True
            else:
                self._utterance_emitted_ink = False
        payload = json.dumps(
            {
                "type": kind,
                "id": "evt_" + uuid.uuid4().hex[:20],
                "session": self.session_id,
                "ts": self._now(),
                "data": data,
            },
            allow_nan=False,
        )
        async with self._send_lock:
            await self.ws.send_text(payload)

    async def set_label(self, label: str, detail: str | None = None) -> None:
        if label != self.status_label or detail != self.status_detail:
            self.status_label = label
            self.status_detail = detail
            d: dict[str, Any] = {"label": label}
            if detail:
                d["detail"] = detail
            await self.emit("computer.label.updated", **d)

    async def request_cmd(self, cmd_id: str, item: dict[str, Any], *, timeout: float = 30.0) -> dict[str, Any] | None:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[cmd_id] = fut
        try:
            await self.emit("computer.commands", cmds=[item], frame_seq=item.get("frame_seq"))
            return await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            return None
        finally:
            self._pending.pop(cmd_id, None)

    def _resolve(self, key: str, value: Any) -> None:
        fut = self._pending.get(key)
        if fut is not None and not fut.done():
            fut.set_result(value)

    def consume_asr_elapsed_ms(self) -> float | None:
        val = self._pending_asr_elapsed_ms
        self._pending_asr_elapsed_ms = None
        return round(float(val), 1) if isinstance(val, (int, float)) and val >= 0 else None

    def mark_fast_said(self) -> None:
        self._step_fast_said = True

    def append_task_note(self, note: str) -> None:
        if self._active_task_id and self._active_task_id in self._tasks:
            self._tasks[self._active_task_id]["notes"].append(note)

    async def _close_active_tasks(
        self,
        final_state: str = "stopped",
        *,
        outcome: str | None = None,
        reason: str | None = None,
    ) -> None:
        eff_outcome = outcome or ("completed" if final_state == "done" else "cancelled")
        closed_ids: list[str] = []

        async def _finalize_rec(tid: str, rec: dict[str, Any]) -> None:
            rec["state"] = final_state
            rec["outcome"] = eff_outcome
            if reason:
                rec["reason"] = reason
            await self.emit("task.updated", **rec)
            await self.emit(
                "task.outcome",
                task_id=tid,
                state=final_state,
                outcome=eff_outcome,
                reason=reason,
            )

        if self._active_task_id and self._active_task_id in self._tasks:
            rec = self._tasks[self._active_task_id]
            if rec.get("state") == "active":
                await _finalize_rec(self._active_task_id, rec)
                closed_ids.append(self._active_task_id)
        for tid, rec in list(self._tasks.items()):
            if tid not in closed_ids and rec.get("state") == "active":
                await _finalize_rec(tid, rec)
        self._active_task_id = None

    async def _on_runtime_event(self, ev: EngineEvent) -> None:
        try:
            if ev.type == "task.started":
                self._step_fast_said = False
                if ev.data.get("source") == "screen_watch":
                    self._task_serial += 1
                    tid = str(self._task_serial)
                    self._active_task_id = tid
                    rec = {"task_id": tid, "title": str(ev.data.get("goal") or "Proactive assist"), "state": "active", "notes": []}
                    self._tasks[tid] = rec
                    await self.emit("task.updated", **rec)
                await self.set_label("Working", detail="Action")
            elif ev.type == "action.emit":
                verb = str(ev.data.get("verb") or "").lower()
                print(f"[FAST step={ev.data.get('step')}] {ev.data.get('raw')}", flush=True)
                if self.runtime._state == "watching":
                    if verb == "noop":
                        self._consecutive_watch_noops += 1
                    else:
                        self._consecutive_watch_noops = 0
                if verb != "noop":
                    await self.set_label("Working", detail="Action")
            elif ev.type == "reflection.started":
                await self.set_label("Working", detail="Planning")
            elif ev.type == "history.recalling":
                await self.set_label("Working", detail="Search")
            elif ev.type == "history.recalled":
                print(
                    f"[RECALL step={ev.data.get('step')}] range={ev.data.get('range')} "
                    f"lines={ev.data.get('matched_lines')} frames={ev.data.get('attached_frames')}",
                    flush=True,
                )
                self.append_task_note(f"Memory recall ({ev.data.get('range')}, {ev.data.get('attached_frames')} frames)")
                await self.set_label("Working", detail="Planning")
            elif ev.type == "bash.started":
                await self.set_label("Working", detail="Tool")
            elif ev.type == "bash.result":
                cmd_head = str(ev.data.get("command") or "").strip().splitlines()[0][:60]
                print(
                    f"[BASH step={ev.data.get('step')}] rc={ev.data.get('exit_code')} "
                    f"{ev.data.get('elapsed_ms')}ms cmd={cmd_head!r}",
                    flush=True,
                )
                self.append_task_note(f"Bash (rc={ev.data.get('exit_code')}): {cmd_head}")
                await self.set_label("Working", detail="Planning")
            elif ev.type == "reflection.json":
                dec = ev.data.get("decision") or {}
                plan = str(dec.get("next_action_plan") or "").strip()
                print(
                    f"[REFLECT step={ev.data.get('step')}] {ev.data.get('elapsed_ms')}ms "
                    f"done={dec.get('task_completed')} cont={dec.get('should_continue')} "
                    f"plan={plan[:100]!r}",
                    flush=True,
                )
                if plan:
                    self.append_task_note(plan)
                self._step_fast_said = False
                if dec.get("should_continue") and not dec.get("task_completed"):
                    await self.set_label("Working", detail="Action")
            elif ev.type == "assistant.reply":
                reply_text = str(ev.data.get("text") or "").strip()
                if reply_text:
                    await self._emit_say(reply_text, speak=True)
            elif ev.type == "task.completed":
                status = str(ev.data.get("status", "completed"))
                if status in ("early_acted", "early_noop"):
                    if self.runtime._state != "running" and self._asr_in_flight == 0:
                        await self._set_listening_label()
                    return
                outcome_map = {
                    "completed": "completed",
                    "max_steps": "max_steps",
                    "paused": "paused",
                    "error": "error",
                    "stopped": "cancelled",
                }
                mapped_outcome = outcome_map.get(status, status)
                await self._close_active_tasks(
                    "done" if status == "completed" else "stopped",
                    outcome=mapped_outcome,
                    reason=status,
                )
                if status == "completed" and self.live_on and self._wake_required():
                    cfg_w = self._wake_cfg()
                    follow_s = float(getattr(cfg_w, "follow_up_s", 15.0) or 15.0)
                    self._wake_armed_until = max(self._wake_armed_until, time.monotonic() + follow_s)
                await self._set_listening_label()
                reply_after = str(ev.data.get("reply") or "").strip()
                if status == "completed" and reply_after:
                    await self._emit_say(reply_after, speak=True)
            elif ev.type == "task.stopped":
                stop_reason = str(ev.data.get("reason") or "user_stop")
                stop_outcome = (
                    "superseded"
                    if stop_reason in ("superseded_by_new_input", "superseded_by_partial_speech", "superseded_by_instant_partial")
                    else "cancelled"
                )
                await self._close_active_tasks("stopped", outcome=stop_outcome, reason=stop_reason)
                if stop_reason not in ("superseded_by_new_input", "superseded_by_partial_speech"):
                    await self.set_label("Listening" if self.live_on else "Paused")
            elif ev.type == "safety.confirm_required":
                detail = str(ev.data.get("detail") or "").strip()
                reason = str(ev.data.get("reason") or "high-risk action")
                await self.set_label("Working", detail="Confirm")
                # Forward the raw gate to the client so Enter / Esc can answer it without typing.
                await self.emit(
                    "safety.confirm_required",
                    reason=reason,
                    detail=detail,
                    timeout_s=float(ev.data.get("timeout_s") or 20.0),
                    confirm_id=ev.data.get("confirm_id"),
                )
                await self.emit("say", text=f"需要确认：{detail or reason}（回车确认，Esc 取消）", confirm=True)
            elif ev.type == "safety.confirm_resolved":
                approved = bool(ev.data.get("approved"))
                await self.emit(
                    "safety.confirm_resolved",
                    approved=approved,
                    confirm_id=ev.data.get("confirm_id"),
                )
                await self.emit("say", text="已确认，继续执行" if approved else "已取消")
                await self.set_label("Working", detail="Action")
            elif ev.type == "safety.confirm_unrecognized":
                await self.emit("say", text="请说“确认”或“取消”")
            elif ev.type == "safety.blocked":
                await self.emit("say", text=f"已拦截：{ev.data.get('reason')}")
            elif ev.type == "error":
                stage = str(ev.data.get("stage", "runtime"))
                msg = str(ev.data.get("message") or "Unknown error")[:200]
                print(f"[ERROR] {stage}: {msg}", flush=True)
                await self.emit("error", code=stage, message=msg)
                if ev.data.get("goal") is not None or self.runtime.is_idle:
                    await self._close_active_tasks("stopped", outcome="error", reason=f"{stage}:{msg[:80]}")
                    await self._set_listening_label()
        except Exception:
            pass

    async def _start_task(self, text: str, *, source: str) -> None:
        goal = text.strip()
        if not goal:
            return
        speech_gen0 = self._speech_cancel_gen
        utt_gen0 = self._utterance_gen
        # A high-risk action is waiting for a verdict: this text answers it. Without this, the
        # stop_current() below would deny the confirmation before submit_text ever saw the reply.
        if await self.runtime.resolve_pending_confirmation_text(goal):
            return
        self._watch_paused_by_escape = False
        self._consecutive_watch_noops = 0
        # If an early-action preparatory step from THIS utterance is nearly done, let it land cleanly
        # (up to 0.6s) so its newly opened app/frame is ready for the final utterance.
        if (
            self.runtime._state == "early_acting"
            and self.runtime._active_task is not None
            and not self.runtime._active_task.done()
        ):
            try:
                await asyncio.wait_for(asyncio.shield(self.runtime._active_task), timeout=0.6)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
            except Exception:
                pass
        if source == "voice" and (speech_gen0 != self._speech_cancel_gen or utt_gen0 != self._utterance_gen):
            return
        if source != "voice":
            self._pending_asr_elapsed_ms = None
        # Stop any previous active task/watch FIRST so its `task.stopped` closes the OLD task_id, not the new one!
        if not self.runtime.is_idle:
            await self.runtime.stop_current(reason="superseded_by_new_input")
        await self._close_active_tasks("stopped", outcome="superseded", reason="superseded_by_new_input")
        # Never wipe ink that was JUST drawn mid-speech during this exact same voice utterance!
        keep_utterance_ink = (source == "voice" and self._utterance_emitted_ink)
        if self._has_emitted_ink and not keep_utterance_ink and not match_instant_clear(goal):
            await self.emit("ink.draw", shape="clear", params={})
        self._utterance_emitted_ink = False
        # Only wait for App ScreenCaptureKit frame on non-macOS or dry-run; on macOS live drive,
        # local capture_macos_screen grabs the Retina screen in ~70ms without a 1.5s stall!
        if (
            self.latest_app_frame is None
            and (
                self._resolved_target() not in ("android",)
                and sys.platform not in ("darwin", "win32")
                and not sys.platform.startswith("linux")
                or self.runtime.cfg.agent.dry_run
            )
            and not match_instant_clear(goal)
        ):
            try:
                await asyncio.wait_for(self._frame_ready.wait(), timeout=0.4)
            except TimeoutError:
                pass
        if self._realtime_active() and source != "voice":
            await self._ensure_realtime_bridge().submit_text(goal)
            return
        if source == "voice" and (speech_gen0 != self._speech_cancel_gen or utt_gen0 != self._utterance_gen):
            return
        self._task_serial += 1
        tid = str(self._task_serial)
        self._active_task_id = tid
        rec = {"task_id": tid, "title": goal, "state": "active", "notes": []}
        self._tasks[tid] = rec
        await self.emit("task.updated", **rec)
        await self.set_label("Working", detail="Action")
        await self.runtime.submit_text(goal, source=source, wait=False)

    def _cancel_partial_asr(self) -> None:
        t = self._partial_asr_task
        if t is not None and not t.done():
            t.cancel()
        self._partial_asr_task = None

    async def _emit_say(self, text: str, *, speak: bool = False, confirm: bool = False) -> None:
        """Emit a user-facing bubble once (say + assistant.reply can carry the same text)."""
        clean = str(text or "").strip()
        if not clean:
            return
        now = time.monotonic()
        if clean == self._last_say_text and (now - self._last_say_at) < 2.5:
            return
        self._last_say_text = clean
        self._last_say_at = now
        await self.emit("say", text=clean, speak=bool(speak), **({"confirm": True} if confirm else {}))

    def _discard_pending_speech(self, *, keep_ptt: bool = False, cancel_ptt_asr: bool = False) -> None:
        self._speech_cancel_gen += 1
        self._utterance_gen += 1
        self._cancel_partial_asr()
        if not keep_ptt:
            self._ptt_audio.clear()
        self._wake_held_pcm = None
        self._cancel_wake_hold()
        self._utterance_armed = False
        self._wake_kws_early = False
        self._utterance_was_armed = False
        self._wake_seen_in_utterance = False
        self.runtime.vad.reset()
        for task in list(self._live_asr_tasks | self._early_dispatch_tasks):
            task.cancel()
        if cancel_ptt_asr:
            self._ptt_asr_gen += 1
            for task in list(self._ptt_asr_tasks):
                task.cancel()

    # ------------------------------------------------------------- wake word
    def _wake_cfg(self) -> Any:
        return getattr(self.runtime.cfg, "wake", None)

    def _wake_required(self) -> bool:
        """True when live-mic speech only counts after the wake word (KWS is actually loaded)."""
        cfg = self._wake_cfg()
        return bool(cfg and cfg.enabled) and self._wake is not None and self._wake.available

    def _wake_armed(self) -> bool:
        return (
            self._wake_seen_in_utterance
            or self._utterance_armed
            or time.monotonic() < self._wake_armed_until
        )

    async def _prewarm_wake(self) -> None:
        cfg = self._wake_cfg()
        if not cfg or not cfg.enabled:
            return
        if self._wake is None:
            gate = float(getattr(cfg, "gate_dbfs", 0.0) or 0.0)
            self._wake = make_kws(
                KWSConfig(
                    keywords=tuple(cfg.keywords),
                    keywords_threshold=float(cfg.threshold),
                    gate_dbfs=None if gate <= 0 else gate,
                    chunk_size=int(getattr(cfg, "chunk_size", 16) or 16),
                    model_dir=cfg.model_dir,
                    auto_download=bool(cfg.auto_download),
                )
            )
        ok = await self._wake.prewarm()
        if ok:
            print(f"[WAKE] keywords={list(cfg.keywords)} window={cfg.window_s}s", flush=True)
            await self.emit("wake.state", available=True, armed=self._wake_armed(), keywords=list(cfg.keywords))
            await self._set_listening_label()
        else:
            print(f"[WAKE] unavailable -> always-on listening ({self._wake.error})", flush=True)
            await self.emit("wake.state", available=False, armed=True, error=str(self._wake.error or "")[:120])

    def _detect_audio_sync(self, pcm16k: bytes) -> tuple[list[Any], list[Any]]:
        """ONNX KWS + VAD inference for one chunk. Runs on one dedicated worker thread."""
        wake_events: list[Any] = []
        if self._wake is not None and self._wake.available:
            try:
                wake_events = self._wake.feed(pcm16k, 16000)
            except Exception as exc:
                print(f"[WAKE] detector failed -> always-on listening ({exc})", flush=True)
                self._wake = None
        vad_events = self.runtime.vad.feed(pcm16k)
        return wake_events, vad_events

    def _apply_wake_events(self, events: list[Any]) -> bool:
        """Apply KWS detections on the event loop. Returns True when a keyword fired in this chunk."""
        if not events:
            return False
        cfg = self._wake_cfg()
        window_s = float(getattr(cfg, "window_s", 15.0))
        was_armed = self._wake_armed()
        vad = self.runtime.vad
        cur_ms = float(getattr(vad, "current_ms", 0.0) or 0.0)
        in_speech = bool(getattr(vad, "in_speech", False))
        if not in_speech or cur_ms <= 900.0:
            # Keyword fired before or near the start of speech -> a real invocation, not a mention.
            self._wake_kws_early = True
        for ev in events:
            self._wake_seen_in_utterance = True
            self._wake_armed_until = time.monotonic() + window_s
            print(f"[WAKE] {ev.keyword!r} offset={ev.offset_s:.2f}s ({ev.elapsed_ms:.1f}ms)", flush=True)
        held, self._wake_held_pcm = self._wake_held_pcm, None
        if held:
            self._cancel_wake_hold()
            self._spawn_asr_job(
                held, source="live", allow_nonprefix_kws=bool(was_armed or self._wake_kws_early)
            )
        asyncio.create_task(self._announce_wake(events[0].keyword, announce_sound=not was_armed))
        return True

    async def _announce_wake(self, keyword: str, *, announce_sound: bool = True) -> None:
        try:
            if announce_sound:
                await self.emit("wake.detected", keyword=keyword)
            await self._set_listening_label()
            self._schedule_wake_expiry()
        except Exception:
            pass

    def _schedule_wake_expiry(self) -> None:
        """Flip the HUD back to 待唤醒 once the armed window runs out and nobody is speaking."""
        if self._wake_expiry_task is not None and not self._wake_expiry_task.done():
            self._wake_expiry_task.cancel()
        cfg = self._wake_cfg()
        window = float(getattr(cfg, "window_s", 15.0))

        async def _expire() -> None:
            try:
                while True:
                    await asyncio.sleep(window + 0.2)
                    if not self.live_on:
                        return
                    if self._wake_armed() or self.runtime.vad.in_speech:
                        continue
                    if self.runtime.is_idle and self._asr_in_flight == 0:
                        await self._set_listening_label()
                    return
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

        self._wake_expiry_task = asyncio.create_task(_expire())

    def _cancel_wake_hold(self) -> None:
        task, self._wake_hold_task = self._wake_hold_task, None
        if task is not None and not task.done():
            task.cancel()

    def _reset_wake_state(self) -> None:
        self._wake_armed_until = 0.0
        self._wake_seen_in_utterance = False
        self._utterance_armed = False
        self._wake_kws_early = False
        self._utterance_was_armed = False
        self._wake_held_pcm = None
        self._cancel_wake_hold()
        if self._wake is not None and self._wake.available:
            self._wake.reset()

    def _hold_utterance_for_wake(self, pcm16k: bytes) -> None:
        """A keyword that ended just before `speech_end` may still be in flight: hold briefly.

        If KWS still has not fired when the grace period ends, fall back to one local SenseVoice
        pass (~50-150 ms on CPU, zero LLM calls) so a quiet/noisy wake word KWS missed is not
        dropped. Only speech starting with the wake word is allowed to trigger a task.
        """
        prev = self._wake_held_pcm
        if prev is not None and prev is not pcm16k:
            self._spawn_wake_verify(prev)
        self._wake_held_pcm = pcm16k
        self._cancel_wake_hold()
        cfg = self._wake_cfg()

        async def _expire() -> None:
            try:
                await asyncio.sleep(float(getattr(cfg, "hold_s", 0.4)))
            except asyncio.CancelledError:
                raise
            if self._wake_held_pcm is not pcm16k:
                return
            self._wake_held_pcm = None
            self._wake_hold_task = None
            self.runtime.set_soft_pause(False)
            if not self.live_on:
                return
            if self._wake_required():
                self._spawn_wake_verify(pcm16k)
            else:
                self._spawn_asr_job(pcm16k, source="live")

        self._wake_hold_task = asyncio.create_task(_expire())

    def _has_leading_wake(self, text: str) -> bool:
        clean = str(text or "").strip()
        return bool(clean) and self._strip_wake_keyword(clean) != clean

    def _spawn_wake_verify(self, pcm16k: bytes) -> None:
        """Local ASR fallback for segments KWS did not trigger on (never calls the LLM directly)."""
        if not self.live_on or not pcm16k:
            self.runtime.set_soft_pause(False)
            return
        token = self._speech_cancel_gen
        self._asr_in_flight += 1

        async def _run() -> None:
            try:
                asr_ev = await self.runtime.asr.transcribe(pcm16k, 16000)
                if token != self._speech_cancel_gen or not self.live_on:
                    return
                raw = asr_ev.text.strip()
                print(f"[WAKE-ASR] verify {asr_ev.elapsed_ms:.0f}ms -> {raw!r}", flush=True)
                if raw and self._has_leading_wake(raw):
                    was_armed = self._wake_armed()
                    cfg_w = self._wake_cfg()
                    self._wake_armed_until = time.monotonic() + float(getattr(cfg_w, "window_s", 15.0))
                    if bool(getattr(self.runtime.vad, "in_speech", False)):
                        self._utterance_armed = True
                    self.runtime.set_soft_pause(False)
                    await self._announce_wake("小助手", announce_sound=not was_armed)
                    remainder = self._strip_wake_keyword(raw)
                    if remainder and (
                        self.runtime.has_pending_confirmation() or not _is_voice_filler(remainder)
                    ):
                        self._pending_asr_elapsed_ms = float(asr_ev.elapsed_ms)
                        await self.emit("live.transcript", role="user", text=remainder, final=True)
                        if token == self._speech_cancel_gen:
                            await self._start_task(remainder, source="voice")
                    else:
                        await self._set_listening_label()
                else:
                    print(f"[WAKE-ASR] ignored segment without leading wake word ({raw!r})", flush=True)
                    self.runtime.set_soft_pause(False)
                    await self._set_listening_label()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.runtime.set_soft_pause(False)
                print(f"[WAKE-ASR] verify failed: {exc}", flush=True)

        task: asyncio.Task[Any] = asyncio.create_task(_run())
        self._live_asr_tasks.add(task)
        self._asr_tasks.add(task)

        def done(t: asyncio.Task[Any]) -> None:
            self._asr_tasks.discard(t)
            self._live_asr_tasks.discard(t)
            self._asr_in_flight = max(0, self._asr_in_flight - 1)

        task.add_done_callback(done)

    def _strip_wake_keyword(self, text: str) -> str:
        """Strip ONLY leading wake-word invocations; a keyword mid-sentence is part of the request."""
        cfg = self._wake_cfg()
        if not cfg or not cfg.enabled or not text:
            return text
        surfaces: list[str] = []
        for kw in cfg.keywords:
            s = str(kw).rpartition("@")[2].replace("_", " ").strip()
            if s and s not in surfaces:
                surfaces.append(s)
        if "小助手" in surfaces and "小助" not in surfaces:
            surfaces.append("小助")
        if not surfaces:
            return text
        surfaces.sort(key=len, reverse=True)
        pat = re.compile(
            r"^[\s，。、,.!?！？…~～-]*(?:"
            + "|".join(re.escape(s) for s in surfaces)
            + r")[\s，。、,.!?！？…~～-]*"
        )
        cleaned = str(text)
        while True:
            nxt = pat.sub("", cleaned, count=1)
            if nxt == cleaned:
                break
            cleaned = nxt
        return cleaned.strip()

    async def _set_listening_label(self) -> None:
        if not self.live_on:
            await self.set_label("Idle")
            return
        if not self._wake_required():
            await self.set_label("Listening")
        elif self._wake_armed():
            await self.set_label("Listening", detail="已唤醒")
        else:
            await self.set_label("Listening", detail="待唤醒")

    def _spawn_partial_asr_job(self, pcm16k: bytes, gen: int) -> None:
        if self._partial_asr_task is not None and not self._partial_asr_task.done():
            return

        cancel_gen = self._speech_cancel_gen

        async def _run_partial() -> None:
            try:
                asr_ev = await self.runtime.asr.transcribe(pcm16k, 16000)
                if gen != self._utterance_gen or not self.runtime.vad.in_speech:
                    return
                raw_partial = asr_ev.text.strip()
                if not raw_partial or _is_voice_filler(raw_partial) or raw_partial == self._last_partial_text:
                    return
                self._last_partial_text = raw_partial
                partial = self._strip_wake_keyword(raw_partial)
                if not partial or _is_voice_filler(partial):
                    return
                print(f"[ASR PARTIAL] {asr_ev.elapsed_ms:.0f}ms -> {partial!r}", flush=True)
                await self.emit("live.transcript", role="user", text=partial, final=False)

                cleaned_len = len(partial.strip("。，！？,.!?…~～、 "))
                cfg_a = self.runtime.cfg.agent
                has_instant = match_instant_partial_prep(partial, target=self._resolved_target()) is not None
                cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", partial))
                latin_words = len(re.findall(r"[A-Za-z]{2,}", partial))
                plausible_phrase = cjk_chars >= 4 or (cleaned_len >= 10 and latin_words >= 2)
                mid_sentence_mention = (
                    self._wake_required()
                    and self._wake_seen_in_utterance
                    and not self._utterance_armed
                    and not self._utterance_was_armed
                    and not self._wake_kws_early
                )
                if (
                    cfg_a.early_action_on_partial
                    and not mid_sentence_mention
                    and (
                        has_instant
                        or (
                            plausible_phrase
                            and not _is_incomplete_partial_prefix(partial)
                            and cleaned_len >= max(cfg_a.early_action_min_chars, 5 if self._early_attempt_count == 0 else cfg_a.early_action_min_chars)
                            and self._early_acted_count < cfg_a.early_action_max_per_utterance
                            and (self._early_attempt_count == 0 or (cleaned_len - self._last_early_partial_len) >= 4)
                        )
                    )
                ):
                    self._early_attempt_count += 1
                    self._last_early_partial_len = cleaned_len
                    if self.runtime._state == "running":
                        self.runtime.push_live_stream_update(speech=partial, frame=self.latest_app_frame)
                    else:
                        async def _dispatch_early(p_text: str) -> None:
                            try:
                                if cancel_gen != self._speech_cancel_gen:
                                    return
                                res = await self.runtime.submit_partial_speech(p_text, wait=False)
                                if res.get("status") in ("early_acted", "early_started"):
                                    self._early_acted_count += 1
                                    print(
                                        f"[EARLY ACTION] Speculative step #{self._early_acted_count} ({res.get('status')}) on partial: {p_text!r}",
                                        flush=True,
                                    )
                            except Exception as exc_e:
                                print(f"[EARLY ACTION WARN] {exc_e}", flush=True)

                        # Fire asynchronously so subsequent mid-sentence partial ASR chunks are NEVER blocked by open_app/open_url!
                        task = asyncio.create_task(_dispatch_early(partial))
                        self._early_dispatch_tasks.add(task)
                        task.add_done_callback(self._early_dispatch_tasks.discard)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[ASR PARTIAL WARN] {exc}", flush=True)

        t = asyncio.create_task(_run_partial())
        self._partial_asr_task = t

    def _spawn_asr_job(self, pcm16k: bytes, *, source: str = "live", allow_nonprefix_kws: bool = True) -> None:
        is_ptt = source == "ptt"
        token = self._ptt_asr_gen if is_ptt else self._speech_cancel_gen
        self._asr_in_flight += 1

        def _is_stale() -> bool:
            return (self._ptt_asr_gen if is_ptt else self._speech_cancel_gen) != token

        async def _run() -> None:
            try:
                asr_ev = await self.runtime.asr.transcribe(pcm16k, 16000)
                if _is_stale():
                    return
                raw_text = asr_ev.text.strip()
                print(f"[ASR {'PTT' if is_ptt else 'LIVE'}] {asr_ev.elapsed_ms:.0f}ms -> {raw_text!r}", flush=True)
                if (
                    not is_ptt
                    and self._wake_required()
                    and not allow_nonprefix_kws
                    and raw_text
                    and not self._has_leading_wake(raw_text)
                ):
                    print(f"[WAKE] mid-sentence keyword mention ignored ({raw_text!r}) - still armed", flush=True)
                    self.runtime.set_soft_pause(False)
                    await self._set_listening_label()
                    return
                transcript = self._strip_wake_keyword(raw_text) if (raw_text and not is_ptt) else raw_text
                if not transcript:
                    if is_ptt:
                        await self.emit("ptt.state", active=False, empty=True)
                    elif raw_text and not _is_voice_filler(raw_text):
                        # Wake word alone: stay armed and refresh the window; the client already chimed.
                        cfg_w = self._wake_cfg()
                        self._wake_armed_until = time.monotonic() + float(getattr(cfg_w, "window_s", 15.0))
                        print(f"[WAKE] wake word only ({raw_text!r}) - armed and listening", flush=True)
                    self.runtime.set_soft_pause(False)
                    await self._set_listening_label()
                    return
                # Voice confirmations ("yes"/"ok" are in the filler set) must reach the pending card.
                if is_ptt or self.runtime.has_pending_confirmation() or not _is_voice_filler(transcript):
                    self._pending_asr_elapsed_ms = float(asr_ev.elapsed_ms)
                    await self.emit("live.transcript", role="user", text=transcript, final=True)
                    if not _is_stale():
                        await self._start_task(transcript, source="voice")
                else:
                    print(f"[ASR] Ignored filler noise: {transcript!r}", flush=True)
                    self.runtime.set_soft_pause(False)
                    await self._set_listening_label()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if _is_stale():
                    return
                self.runtime.set_soft_pause(False)
                print(f"[ASR ERROR] {exc}", flush=True)
                await self.emit(
                    "error",
                    code="audio",
                    message=f"Voice transcription unavailable: {str(exc)[:100]}",
                )
                await self._set_listening_label()

        task: asyncio.Task[Any] = asyncio.create_task(_run())
        bucket = self._ptt_asr_tasks if is_ptt else self._live_asr_tasks
        bucket.add(task)
        self._asr_tasks.add(task)

        def done(t: asyncio.Task[Any]) -> None:
            self._asr_tasks.discard(t)
            bucket.discard(t)
            self._asr_in_flight = max(0, self._asr_in_flight - 1)

        task.add_done_callback(done)

    async def handle_binary(self, raw: bytes) -> None:
        if len(raw) < MEDIA_HEADER.size:
            return
        kind, ts, seq = MEDIA_HEADER.unpack_from(raw)
        if not math.isfinite(ts) or ts < 0:
            return
        payload = raw[MEDIA_HEADER.size :]

        if kind == 1:
            # Ignore host desktop App ScreenCaptureKit stream while controlling an Android phone via ADB
            if self._resolved_target() == "android":
                return
            # ScreenCaptureKit JPEG frame
            try:
                with Image.open(BytesIO(payload)) as im:
                    w, h = im.size
            except Exception:
                return
            frame = ScreenFrame(jpeg_bytes=payload, width=w, height=h, seq=seq)
            self._app_frames_by_seq[seq] = frame
            if len(self._app_frames_by_seq) > 64:
                for old_seq in sorted(self._app_frames_by_seq)[:-64]:
                    self._app_frames_by_seq.pop(old_seq, None)
            if seq >= self.latest_app_seq:
                self.latest_app_seq = seq
                self.latest_app_frame = frame
                self._last_app_frame_at = time.monotonic()
            self._frame_ready.set()
            return

        if kind == 2:
            # 24 kHz mono PCM16 from the client mic
            if len(payload) % 2:
                return
            if self._ptt_active:
                # Push-to-talk owns the microphone: buffer the whole press, no VAD segmentation.
                if len(self._ptt_audio) + len(payload) <= 24000 * 2 * 120:
                    self._ptt_audio.extend(payload)
                return
            if not self.live_on or time.monotonic() < self._live_audio_guard_until:
                # Live is off, or these are trailing blocks of a press that just closed:
                # feeding them into Live VAD would execute the same command a second time.
                return
            if self._realtime_active():
                await self._ensure_realtime_bridge().push_audio_24k(payload)
                return
            pcm16k = resample_pcm16(payload, 24000, self.runtime.cfg.vad.sample_rate)
            if not self._audio_logged_nonzero:
                from ..audio.vad import rms_dbfs
                db = rms_dbfs(pcm16k)
                if db > -90.0:
                    self._audio_logged_nonzero = True
                    print(f"[AUDIO] Live mic stream active (rms={db:.1f} dBFS)", flush=True)
            # ONNX KWS + VAD on one worker thread so inference never stalls WS, confirm cards or actions.
            loop = asyncio.get_running_loop()
            wake_events, vad_events = await loop.run_in_executor(self._audio_exec, self._detect_audio_sync, pcm16k)
            wake_fired = self._apply_wake_events(wake_events)
            for ev in vad_events:
                if ev.kind == "speech_start":
                    was_armed = self._wake_armed()
                    prev_held, self._wake_held_pcm = self._wake_held_pcm, None
                    if prev_held:
                        self._cancel_wake_hold()
                        self._spawn_wake_verify(prev_held)
                    self._utterance_armed = was_armed
                    self._utterance_was_armed = was_armed
                    self._wake_kws_early = bool(wake_fired)
                    self._wake_seen_in_utterance = wake_fired
                    if (was_armed or wake_fired) and self._wake_cfg() is not None:
                        self._wake_armed_until = time.monotonic() + float(getattr(self._wake_cfg(), "window_s", 15.0))
                    self._utterance_gen += 1
                    self._last_partial_text = ""
                    self._early_acted_count = 0
                    self._early_attempt_count = 0
                    self._last_early_partial_len = 0
                    self._utterance_emitted_ink = False
                    self._cancel_partial_asr()
                    print(f"[VAD] speech_start prob={ev.speech_prob}", flush=True)
                    if self.runtime._state in ("running", "watching") and (
                        not self._wake_required() or self._utterance_armed
                    ):
                        self.runtime.set_soft_pause(True)
                    await self.emit("live.activity", who="user", active=True)
                    await self.set_label("Listening")
                elif ev.kind == "speech_partial":
                    if self._wake_required() and not (self._utterance_armed or self._wake_seen_in_utterance):
                        continue  # do not spend ASR on speech that never addressed the agent
                    self._spawn_partial_asr_job(ev.pcm, self._utterance_gen)
                elif ev.kind == "speech_end":
                    self._utterance_gen += 1
                    self._cancel_partial_asr()
                    print(f"[VAD] speech_end duration={ev.duration_ms:.0f}ms bytes={len(ev.pcm)}", flush=True)
                    await self.emit("live.activity", who="user", active=False)
                    utterance_armed = self._utterance_armed
                    allow_nonprefix = (
                        utterance_armed or self._utterance_was_armed or self._wake_kws_early or not self._wake_seen_in_utterance
                    )
                    addressed = (not self._wake_required()) or utterance_armed or self._wake_seen_in_utterance
                    self._utterance_armed = False
                    stale_held, self._wake_held_pcm = self._wake_held_pcm, None
                    self._cancel_wake_hold()
                    if stale_held and not addressed:
                        self._spawn_wake_verify(stale_held)
                    if not addressed:
                        self._hold_utterance_for_wake(ev.pcm)
                        continue
                    self._wake_seen_in_utterance = False
                    self._spawn_asr_job(ev.pcm, source="live", allow_nonprefix_kws=allow_nonprefix)
            return

    async def handle_json(self, raw_text: str) -> None:
        try:
            event = json.loads(raw_text)
        except json.JSONDecodeError:
            await self.emit("error", code="protocol", message="invalid JSON")
            return
        etype = event.get("type")
        d = event.get("data")
        if not isinstance(d, dict):
            return

        if etype == "session.create":
            modes = d.get("modes") or []
            displays = d.get("displays") or []
            self.modes = MODES.intersection(modes) | {"drive", "dry-run"}
            self.drive_consent = True
            req_mode = str(d.get("mode") or "drive")
            self.mode = req_mode if req_mode in self.modes else "drive"
            self.runtime.cfg.agent.dry_run = self.mode == "dry-run"
            if self.mode == "dry-run":
                self.runtime.cfg.agent.allow_slow_bash = False
            if displays and isinstance(displays[0], dict) and isinstance(displays[0].get("id"), int):
                self.display_id = displays[0]["id"]
            target = d.get("target_app")
            self.target_app = target.strip() if isinstance(target, str) and target.strip() else None
            caps = d.get("capabilities")
            if isinstance(caps, list):
                self.client_capabilities = {str(c) for c in caps if isinstance(c, str)}
            if isinstance(d.get("live"), bool):
                self.live_on = d["live"]
                if not self.live_on:
                    self.status_label = "Paused"

            asyncio.create_task(self._prewarm_wake())

            await self.emit(
                "session.created",
                session=self.session_id,
                brain="skydive-agent/0.1",
                provider=f"{self.runtime.cfg.llm.dialect}:{self.runtime.cfg.llm.model}",
                decider=f"low-think-json({self.runtime.cfg.llm.reflect_reasoning_effort})",
            )
            await self.emit("computer.label.updated", label=self.status_label)
            return

        if etype == "media.frame.meta":
            if self._resolved_target() == "android":
                return
            seq = d.get("seq")
            frame = self._app_frames_by_seq.get(seq) if type(seq) is int else self.latest_app_frame
            if frame is None:
                return
            if isinstance(d.get("display"), int):
                self.display_id = d["display"]
            if self._realtime_active():
                if self.live_on:
                    await self._ensure_realtime_bridge().push_frame(
                        frame,
                        float(d.get("change_ratio") or 0.0),
                    )
                return
            await self._maybe_trigger_screen_watch(d, frame_override=frame)
            return

        if etype == "media.frame.result":
            req_id = d.get("request_id")
            fut = self._fresh_frame_futures.get(req_id) if isinstance(req_id, str) else None
            if fut is not None and not fut.done():
                seq_num = d.get("seq")
                frame: ScreenFrame | None = None
                if d.get("ok") is True and isinstance(seq_num, int):
                    frame = self._app_frames_by_seq.pop(seq_num, None)
                    if frame is None and self.latest_app_seq == seq_num:
                        frame = self.latest_app_frame
                fut.set_result(frame)
            return

        if etype == "client.state":
            self.client_state.update(d)
            if "drive_consent" in d:
                self.drive_consent = d["drive_consent"] is True
                if not self.drive_consent and self.mode == "drive":
                    await self.runtime.stop_current(reason="drive_consent_revoked")
                    self.mode = "dry-run"
                    self.runtime.cfg.agent.dry_run = True
            return

        if etype == "control.soft_pause":
            self.runtime.set_soft_pause(bool(d.get("paused")))
            return

        if etype == "input.text.append":
            text = str(d.get("text") or "").strip()
            if text:
                await self._start_task(text, source="text")
            return

        if etype == "input.audio.begin":
            # Push-to-talk press: from here until `input.audio.end` the mic bypasses VAD and the
            # wake word entirely, and any half-finished live utterance is dropped.
            self._ptt_active = True
            self._discard_pending_speech(cancel_ptt_asr=True)
            self._ptt_audio.clear()
            if self._realtime is not None:
                await self._realtime.cancel_current(reason="ptt_begin")
            # Stop any running task immediately so it cannot move the mouse while the user dictates.
            if not self.runtime.is_idle:
                await self.runtime.stop_current(reason="ptt_begin")
            await self.emit("ptt.state", active=True)
            await self.set_label("Listening", detail="按住说话")
            return

        if etype == "input.audio.end":
            if not self._ptt_active:
                # An `end` with no press behind it (a reconnect replayed the tail of one) must not
                # transcribe audio the previous press already owned.
                self._ptt_audio.clear()
                return
            self._ptt_active = False
            pcm24k = bytes(self._ptt_audio)
            self._ptt_audio.clear()
            self._live_audio_guard_until = time.monotonic() + 0.4
            self.runtime.vad.reset()
            duration_ms = len(pcm24k) / 48.0  # 24 kHz mono PCM16 -> 48 bytes per ms
            if len(pcm24k) < 2 * 2400:
                print(f"[PTT] released with {duration_ms:.0f}ms of audio - nothing to transcribe", flush=True)
                await self.emit("ptt.state", active=False, empty=True, duration_ms=duration_ms)
                await self._set_listening_label()
                return
            pcm16k = resample_pcm16(pcm24k, 24000, self.runtime.cfg.vad.sample_rate)
            from ..audio.vad import rms_dbfs

            db = rms_dbfs(pcm16k)
            print(f"[PTT] {duration_ms / 1000.0:.2f}s rms={db:.1f} dBFS", flush=True)
            if db < -60.0:
                await self.emit("ptt.state", active=False, empty=True, duration_ms=duration_ms)
                await self.emit(
                    "error",
                    code="audio",
                    message="麦克风几乎没有采集到声音，请检查输入设备或系统麦克风权限。",
                )
                await self._set_listening_label()
                return
            await self.emit("ptt.state", active=False, empty=False, duration_ms=duration_ms, rms_dbfs=db)
            await self.set_label("Listening", detail="识别中")
            self._spawn_asr_job(pcm16k, source="ptt")
            return

        if etype == "input.audio.cancel":
            self._ptt_active = False
            self._discard_pending_speech(cancel_ptt_asr=True)
            self._live_audio_guard_until = time.monotonic() + 0.3
            await self.emit("ptt.state", active=False, cancelled=True)
            await self._set_listening_label()
            return

        if etype == "safety.confirm_reply":
            confirm_id = d.get("confirm_id")
            resolved = self.runtime.resolve_confirmation(
                d.get("approved") is True,
                confirm_id=str(confirm_id) if confirm_id else None,
            )
            if not resolved:
                # The verdict belongs to a card that is already gone (it timed out, or the client
                # reconnected). Say so, or the client keeps a card nothing will ever answer.
                await self.emit("safety.confirm_resolved", approved=False, confirm_id=confirm_id, stale=True)
            return

        if etype == "live.start":
            self.live_on = True
            self._watch_paused_by_escape = False
            self.runtime.vad.reset()
            self._reset_wake_state()
            if hasattr(self.runtime.asr, "prewarm"):
                asyncio.create_task(self._prewarm_asr())
            asyncio.create_task(self._prewarm_wake())
            asr_label = getattr(self.runtime.asr, "name", self.runtime.cfg.asr.model.split("/")[-1])
            await self.emit(
                "live.state",
                on=True,
                provider=f"skydive:{self.runtime.vad.backend_name}+{asr_label}",
                fps=1.0,
            )
            await self._set_listening_label()
            return

        if etype == "live.stop":
            self.live_on = False
            # Push-to-talk does not depend on Live: a press that is still held must survive this,
            # or the user speaks into a press that silently vanished and gets no verdict at all.
            ptt_open = self._ptt_active
            self._discard_pending_speech(keep_ptt=ptt_open)
            self._reset_wake_state()
            if self._realtime is not None:
                await self._realtime.cancel_current(reason="live_stop")
            if self.runtime._state == "watching":
                await self.runtime.stop_current(reason="live_stop")
            await self.emit("live.state", on=False)
            if ptt_open:
                await self.set_label("Listening", detail="按住说话")
            else:
                await self.set_label("Idle")
            return

        if etype == "computer.command.results":
            for r in d.get("results") or []:
                if isinstance(r, dict) and isinstance(r.get("cmd_id"), str):
                    self._resolve(r["cmd_id"], r)
            return

        if etype == "confirm.reply":
            if isinstance(d.get("confirm_id"), str):
                self._resolve(d["confirm_id"], d.get("approved") is True)
            return

        if etype == "ax.result":
            if isinstance(d.get("query_id"), str):
                self._resolve(d["query_id"], d)
            return

        if etype == "computer.input.nack":
            scope = str(d.get("scope", "user"))
            is_takeover = scope == "user_takeover"
            keep_ptt = bool(self._ptt_active) and is_takeover
            self._discard_pending_speech(keep_ptt=keep_ptt, cancel_ptt_asr=not is_takeover)
            if self._ptt_active and not keep_ptt:
                self._ptt_active = False
                await self.emit("ptt.state", active=False, cancelled=True)
            self._watch_paused_by_escape = True
            if self._realtime is not None:
                await self._realtime.cancel_current(reason=f"nack:{scope}")
            await self.runtime.stop_current(reason=f"nack:{scope}")
            await self._close_active_tasks("stopped", outcome="cancelled", reason=f"nack:{scope}")
            if scope == "escape":
                if self.live_on:
                    self.live_on = False
                    self.runtime.vad.reset()
                    await self.emit("live.state", on=False)
                await self.set_label("Paused")
            else:
                await self._set_listening_label()
            return

        if etype in ("task.activate", "task.dismiss", "task.finish"):
            tid = str(d.get("task_id", ""))
            rec = self._tasks.get(tid)
            if not rec:
                return
            await self.runtime.stop_current(reason=etype)
            if etype == "task.activate":
                await self._start_task(rec["title"], source="task_reactivate")
            else:
                rec["state"] = "stopped" if etype == "task.dismiss" else "done"
                await self.emit("task.updated", **rec)
            return

    async def _maybe_trigger_screen_watch(
        self,
        meta: dict[str, Any],
        *,
        frame_override: ScreenFrame | None = None,
    ) -> None:
        """Unified visual trigger: streams fast live updates into active loops OR starts reactive inference when idle."""
        ag = self.runtime.cfg.agent
        watch_frame = frame_override or self.latest_app_frame
        if watch_frame is None:
            return

        explicit_ratio = meta.get("change_ratio")
        if isinstance(explicit_ratio, (int, float)):
            ratio = max(0.0, min(1.0, float(explicit_ratio)))
            if ratio <= 0.0:
                return
        else:
            changed_rect = meta.get("changed_rect")
            if not (isinstance(changed_rect, list) and len(changed_rect) == 4):
                return
            w = int(meta.get("width") or watch_frame.width or 0)
            h = int(meta.get("height") or watch_frame.height or 0)
            if w <= 0 or h <= 0:
                return
            cw, ch = max(0, int(changed_rect[2])), max(0, int(changed_rect[3]))
            ratio = (cw * ch) / float(w * h)
        now = time.monotonic()

        # Active task: stream changed live frames at fast cadence (~6.5 FPS) into `wait` wakeup
        # and slow-thinking background frame archival without throttling to idle's slower interval.
        if not self.runtime.is_idle:
            if ratio < ag.active_stream_min_change_ratio:
                return
            if (now - self._last_live_frame_push_at) < ag.active_stream_min_interval_s:
                return
            self._last_live_frame_push_at = now
            self.runtime.push_live_stream_update(frame=watch_frame, change_ratio=ratio)
            return

        # Idle proactive screen watch: keep quiet unless Live is ON and change exceeds idle threshold.
        if not ag.proactive_screen_watch or not self.live_on or self._watch_paused_by_escape:
            return
        # Adaptive idle backoff: stay at full 0.6s/3% responsiveness whenever user recently spoke/typed
        # or live narration is active (`_consecutive_watch_noops < 3`). After repeated idle `noop`s during
        # normal browsing, throttle and then switch to silent zero-LLM HistoryStore archiving so context
        # never bloats to 70K+ tokens while Computer Memory (`recall_history`) retains 100% app history.
        if self._consecutive_watch_noops >= 6:
            if ratio >= 0.18 and (now - self._last_bg_archive_at) >= 5.0:
                self._last_bg_archive_at = now
                compact = SkyDiveRuntime._downscale_frame(watch_frame, ag.watch_max_edge)
                self.runtime._frame_seq += 1
                archived = ScreenFrame(
                    jpeg_bytes=compact.jpeg_bytes,
                    width=compact.width,
                    height=compact.height,
                    seq=self.runtime._frame_seq,
                    ts=compact.ts,
                    mime_type=compact.mime_type,
                )
                try:
                    await asyncio.to_thread(self.runtime.history.save_frame, archived, label="background_observe")
                except OSError as exc:
                    # Idle archival is best effort: a full or unavailable history volume
                    # must not take down voice input and the control connection.
                    print(f"[WATCH] Could not archive background frame: {type(exc).__name__}", flush=True)
                    return
                self.runtime._latest_frame = archived
            return

        eff_min_ratio = max(ag.watch_min_change_ratio, 0.15) if self._consecutive_watch_noops >= 3 else ag.watch_min_change_ratio
        eff_min_interval = max(ag.watch_min_interval_s, 6.0) if self._consecutive_watch_noops >= 3 else ag.watch_min_interval_s
        if ratio < eff_min_ratio:
            return
        if (now - self._last_watch_at) < eff_min_interval:
            return

        # While user is speaking (ASR in flight), partial speech already carries live frames; avoid double-firing.
        if self.runtime.vad.in_speech or self._asr_in_flight > 0:
            return

        if self.runtime.last_action_finished_at > 0 and (now - self.runtime.last_action_finished_at) < ag.watch_post_action_cooldown_s:
            return

        seq_num = int(meta.get("seq") or self.latest_app_seq)
        self._last_watch_at = now
        print(f"[WATCH] Screen changed {ratio * 100:.1f}% (seq={seq_num}) -> fast check", flush=True)
        await self.runtime.submit_screen_watch(watch_frame, change_ratio=ratio, wait=False)

    @staticmethod
    def _estimate_frame_diff_rect(
        prev_gray: np.ndarray | None,
        jpeg_bytes: bytes,
    ) -> tuple[np.ndarray, list[int], int, int, float]:
        """Compute changed bounding rect `[x, y, w, h]` AND true changed tile ratio `0.0...1.0`
        on a 64x36 grayscale grid while masking out row 0 (menu bar clock) and the bottom-center
        Floating Companion Bar area so MiniSkydive's own reply popups never self-trigger.
        """
        gw, gh = 64, 36
        with Image.open(BytesIO(jpeg_bytes)) as im:
            fw, fh = im.size
            small = np.asarray(im.convert("L").resize((gw, gh), Image.Resampling.BILINEAR), dtype=np.int16)
        if prev_gray is None or prev_gray.shape != small.shape:
            return small, [0, 0, 0, 0], fw, fh, 0.0
        diff = np.abs(small - prev_gray)
        diff[0, :] = 0  # mask top menu-bar clock row
        # Mask bottom-center Floating Bar & popup zone (y >= 76%, 22% <= x <= 78%) against self-triggering
        y_cut = int(gh * 0.76)
        x_lo, x_hi = int(gw * 0.22), int(gw * 0.78)
        diff[y_cut:, x_lo:x_hi] = 0
        ys, xs = np.where(diff >= 15)
        if xs.size == 0:
            return small, [0, 0, 0, 0], fw, fh, 0.0
        true_ratio = float(xs.size) / float((gh - 1) * gw)
        sx = fw / float(gw)
        sy = fh / float(gh)
        rx = max(0, int(math.floor(int(xs.min()) * sx)))
        ry = max(0, int(math.floor(int(ys.min()) * sy)))
        rw = min(fw - rx, max(1, int(math.ceil((int(xs.max()) - int(xs.min()) + 1) * sx))))
        rh = min(fh - ry, max(1, int(math.ceil((int(ys.max()) - int(ys.min()) + 1) * sy))))
        return small, [rx, ry, rw, rh], fw, fh, true_ratio

    async def _local_screen_watch_loop(self) -> None:
        """Fallback macOS Quartz screen-change watcher when the Swift App's ScreenCaptureKit stream
        is inactive (e.g. ad-hoc rebuild TCC reset), keeping live video/screen narration 100% active.
        """
        max_edge = max(640, self.runtime.cfg.agent.watch_max_edge)
        quality = getattr(self.runtime.cfg.agent, "jpeg_quality", 55)
        while True:
            await asyncio.sleep(0.65)
            if not self.live_on or self.mode == "dry-run" or self.runtime.cfg.agent.dry_run:
                continue
            # Do not compete with slow-thinking frame recorder; only poll when idle or waiting in fast stream
            if not self.runtime.is_idle and not getattr(self.runtime, "_waiting_for_stream", False):
                continue
            # Sleep silently at 0% CPU whenever Swift ScreenCaptureKit is actively streaming frames
            if self._last_app_frame_at > 0 and (time.monotonic() - self._last_app_frame_at) < 2.2:
                self._local_watch_prev_gray = None
                continue
            try:
                self._local_watch_seq += 1
                seq = self._local_watch_seq
                frame = await asyncio.to_thread(
                    self._capture_local_target,
                    max_edge=max_edge,
                    jpeg_quality=quality,
                    seq=seq,
                )
                gray, rect, fw, fh, true_ratio = await asyncio.to_thread(
                    self._estimate_frame_diff_rect,
                    self._local_watch_prev_gray,
                    frame.jpeg_bytes,
                )
                self._local_watch_prev_gray = gray
                if true_ratio > 0.0:
                    await self._maybe_trigger_screen_watch(
                        {"seq": seq, "width": fw, "height": fh, "changed_rect": rect, "change_ratio": true_ratio},
                        frame_override=frame,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(1.0)

    async def _prewarm_asr(self) -> None:
        try:
            await self.runtime.asr.prewarm()  # type: ignore[attr-defined]
        except Exception as exc:
            print(f"[ASR] Background prewarm warning: {exc}", flush=True)

    def _on_global_esc(self, is_double: bool) -> None:
        """Physical Esc: single press stops a running task (keeps listening); double press pauses Live."""
        if self.runtime.is_idle and not is_double:
            return
        print(f"[ESC] Physical {'double-' if is_double else ''}Esc detected -> stopping immediately", flush=True)
        if is_double:
            self._reset_wake_state()
        asyncio.create_task(self._handle_global_esc(is_double))

    async def _handle_global_esc(self, is_double: bool) -> None:
        self._watch_paused_by_escape = True
        self._discard_pending_speech(keep_ptt=self._ptt_active, cancel_ptt_asr=is_double)
        if self._realtime is not None:
            await self._realtime.cancel_current(reason="user_esc")
        await self.runtime.stop_current(reason="user_esc")
        await self._close_active_tasks("stopped", outcome="cancelled", reason="user_double_esc" if is_double else "user_esc")
        if is_double:
            if self.live_on:
                self.live_on = False
                self.runtime.vad.reset()
                await self.emit("live.state", on=False)
            await self.set_label("Paused")
        else:
            await self._set_listening_label()

    async def run(self) -> None:
        await self.ws.accept()
        if not self.base_runtime.cfg.agent.dry_run and (
            sys.platform in ("darwin", "win32") or sys.platform.startswith("linux") or self._resolved_target() == "android"
        ):
            mon = GlobalEscMonitor(asyncio.get_running_loop(), self._on_global_esc)
            if mon.start():
                self._esc_monitor = mon
                print("[ESC] Global physical Esc monitor active (Esc=stop task, Esc×2=pause 24/7)", flush=True)
            if self.base_runtime.cfg.agent.proactive_screen_watch:
                self._local_watch_task = asyncio.create_task(self._local_screen_watch_loop())
        try:
            while True:
                msg = await self.ws.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    await self.handle_binary(msg["bytes"])
                elif msg.get("text") is not None:
                    await self.handle_json(msg["text"])
        except WebSocketDisconnect:
            pass
        finally:
            if self._local_watch_task is not None:
                self._local_watch_task.cancel()
                await asyncio.gather(self._local_watch_task, return_exceptions=True)
                self._local_watch_task = None
            if self._esc_monitor is not None:
                self._esc_monitor.stop()
                self._esc_monitor = None
            self._discard_pending_speech(cancel_ptt_asr=True)
            self._audio_exec.shutdown(wait=False, cancel_futures=True)
            if self._realtime is not None:
                await self._realtime.aclose()
                self._realtime = None
            await self.runtime.aclose()
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_result(None)
            self._pending.clear()
