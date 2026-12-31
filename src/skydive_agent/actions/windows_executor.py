"""Native Windows 10/11 executor (`WindowsExecutor`) and GDI/MSS screen capture.

Zero mandatory extra C extensions beyond standard Python `ctypes` (`user32`, `gdi32`, `shcore`) + `Pillow`:
  - Per-Monitor DPI Awareness v2 (`SetProcessDpiAwarenessContext`) so 125%/150%/200% displays have 0px drift
  - Fast GDI `BitBlt` + `CreateDIBSection` capture (with optional `mss` fast path when installed)
  - 64-bit safe Win32 `SendInput` mouse & keyboard injection (virtual-desktop multi-monitor normalized 0..65535)
  - Direct UTF-16LE `KEYEVENTF_UNICODE` text injection (Chinese/CJK, emoji surrogate pairs, and code symbols)
  - Cross-platform shortcut normalization (`cmd+c` -> `ctrl+c` on Windows) with guaranteed modifier release
  - Start Menu `.lnk` + Program Files + URI scheme app launcher (`open_app`, `open_url`)
"""
from __future__ import annotations

import asyncio
import ctypes
import io
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from ..types import ActionCommand, ActionResult, ScreenFrame
from .risk import ElementInfo

SYNTHETIC_WIN_TAG = 0x534B5944  # "SKYD"
_LAST_SYNTHETIC_ESC_AT: float = 0.0


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


# --- click precision / capture speed knobs (env overrides are read once at import) -----
# `MINISKYDIVE_UIA_SNAP=0` disables UIA click snapping, `MINISKYDIVE_CLICK_VERIFY=0`
# disables post-click verification, `MINISKYDIVE_CLICK_INVOKE_FALLBACK=0` disables the
# Invoke() retry, `MINISKYDIVE_JPEG_OPTIMIZE=1` restores the slower smaller JPEG encode.
UIA_SNAP_ENABLED = _env_flag("MINISKYDIVE_UIA_SNAP", True)
CLICK_VERIFY_ENABLED = _env_flag("MINISKYDIVE_CLICK_VERIFY", True)
CLICK_INVOKE_FALLBACK = _env_flag("MINISKYDIVE_CLICK_INVOKE_FALLBACK", True)
CAPTURE_JPEG_OPTIMIZE = _env_flag("MINISKYDIVE_JPEG_OPTIMIZE", False)
UIA_SNAP_MAX_SHIFT_PX = 60.0
CLICK_VERIFY_BUDGET_MS = 250
CLICK_VERIFY_REGION_PX = 64
CLICK_VERIFY_MIN_CHANGED_PX = 6
# One screen readback costs a fixed ~16.5 ms on this class of machine (vsync-locked BitBlt,
# measured identical for fresh/cached DC+DIB, CAPTUREBLT and mss), so the happy path spends
# one grab before the click and one after: ~33 ms plus a 4 ms settle delay, inside the
# ~40 ms budget. Larger regions do not get slower but they do pick up unrelated animation,
# so the region stays small and the threshold stays absolute (never claim success on noise).
CLICK_VERIFY_FIRST_POLL_MS = 4
CLICK_VERIFY_POLL_GAP_MS = 4
_UIA_PREWARMED = False

# Win32 constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0
BI_RGB = 0

WHEEL_DELTA = 120

WINDOWS_VK: dict[str, int] = {
    "backspace": 0x08,
    "bksp": 0x08,
    "tab": 0x09,
    "clear": 0x0C,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "opt": 0x12,
    "option": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "spacebar": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "arrowleft": 0x25,
    "up": 0x26,
    "arrowup": 0x26,
    "right": 0x27,
    "arrowright": 0x27,
    "down": 0x28,
    "arrowdown": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "forwarddelete": 0x2E,
    "win": 0x5B,
    "lwin": 0x5B,
    "super": 0x5B,
    "meta": 0x5B,
    "apps": 0x5D,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
    "volume_mute": 0xAD,
    "mute": 0xAD,
    "volume_down": 0xAE,
    "volumedown": 0xAE,
    "volume_up": 0xAF,
    "volumeup": 0xAF,
    "media_next": 0xB0,
    "media_prev": 0xB1,
    "media_stop": 0xB2,
    "play_pause": 0xB3,
    "media_play_pause": 0xB3,
    ";": 0xBA,
    "=": 0xBB,
    "+": 0xBB,
    ",": 0xBC,
    "-": 0xBD,
    ".": 0xBE,
    "/": 0xBF,
    "`": 0xC0,
    "[": 0xDB,
    "\\": 0xDC,
    "]": 0xDD,
    "'": 0xDE,
}

EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D,
}

WINDOWS_APP_ALIASES: dict[str, str] = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "谷歌浏览器": "chrome",
    "浏览器": "msedge",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "firefox": "firefox",
    "notepad": "notepad.exe",
    "记事本": "notepad.exe",
    "备忘录": "notepad.exe",
    "notes": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "计算器": "calc.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "画图": "mspaint.exe",
    "画板": "mspaint.exe",
    "白板": "mspaint.exe",
    "freeform": "mspaint.exe",
    "explorer": "explorer.exe",
    "finder": "explorer.exe",
    "访达": "explorer.exe",
    "文件资源管理器": "explorer.exe",
    "文件管理器": "explorer.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "终端": "wt.exe",
    "vscode": "code",
    "vs code": "code",
    "visual studio code": "code",
    "code": "code",
    "task manager": "taskmgr.exe",
    "任务管理器": "taskmgr.exe",
    "settings": "ms-settings:",
    "system settings": "ms-settings:",
    "系统设置": "ms-settings:",
    "设置": "ms-settings:",
    "control panel": "control.exe",
    "控制面板": "control.exe",
    "wechat": "WeChat",
    "微信": "WeChat",
    "qq": "QQ",
    "feishu": "Feishu",
    "lark": "Feishu",
    "飞书": "Feishu",
    "dingtalk": "DingTalk",
    "钉钉": "DingTalk",
    "网易云音乐": "cloudmusic",
    "netease music": "cloudmusic",
}

_ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_int32),
        ("dy", ctypes.c_int32),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("u", _INPUT_UNION),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", ctypes.c_uint32)]


class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", _SID_AND_ATTRIBUTES)]


class WindowsUIPIError(RuntimeError):
    """Raised before calling `SendInput` when Windows UIPI would silently drop input to a higher-integrity window."""


class WindowsTakeoverError(RuntimeError):
    """Raised instead of injecting input once `abort_check` says the user has taken over."""


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_INFORMATION_INTEGRITY_LEVEL = 25
TOKEN_INFORMATION_UIACCESS = 26
GA_ROOT = 2
ERROR_ACCESS_DENIED = 5
SECURITY_MANDATORY_LOW_RID = 0x1000
SECURITY_MANDATORY_MEDIUM_RID = 0x2000
SECURITY_MANDATORY_HIGH_RID = 0x3000
SECURITY_MANDATORY_SYSTEM_RID = 0x4000


def _integrity_label(rid: int | None) -> str:
    if rid is None:
        return "Unknown"
    if rid >= SECURITY_MANDATORY_SYSTEM_RID:
        return f"System ({rid})"
    if rid >= SECURITY_MANDATORY_HIGH_RID:
        return f"High/Admin ({rid})"
    if rid >= SECURITY_MANDATORY_MEDIUM_RID:
        return f"Medium ({rid})"
    if rid >= SECURITY_MANDATORY_LOW_RID:
        return f"Low ({rid})"
    return f"Untrusted ({rid})"


_UIPI_DLL_CACHE: tuple[Any, Any, Any, Any] | None = None


def _configure_uipi_dll_prototypes(kernel32: Any, advapi32: Any, user32: Any, shell32: Any) -> None:
    """Declare explicit 64-bit safe argtypes/restype on private WinDLL instances (Issue #24)."""
    if hasattr(kernel32, "GetCurrentProcess"):
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    if hasattr(kernel32, "OpenProcess"):
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
    if hasattr(kernel32, "CloseHandle"):
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
    if hasattr(kernel32, "QueryFullProcessImageNameW"):
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        kernel32.QueryFullProcessImageNameW.restype = ctypes.c_int

    if hasattr(advapi32, "OpenProcessToken"):
        advapi32.OpenProcessToken.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        advapi32.OpenProcessToken.restype = ctypes.c_int
    if hasattr(advapi32, "GetTokenInformation"):
        advapi32.GetTokenInformation.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        advapi32.GetTokenInformation.restype = ctypes.c_int
    if hasattr(advapi32, "GetSidSubAuthorityCount"):
        advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        advapi32.GetSidSubAuthorityCount.restype = ctypes.c_void_p
    if hasattr(advapi32, "GetSidSubAuthority"):
        advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        advapi32.GetSidSubAuthority.restype = ctypes.c_void_p

    if hasattr(user32, "WindowFromPoint"):
        user32.WindowFromPoint.argtypes = [_POINT]
        user32.WindowFromPoint.restype = ctypes.c_void_p
    if hasattr(user32, "GetForegroundWindow"):
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = ctypes.c_void_p
    if hasattr(user32, "GetAncestor"):
        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        user32.GetAncestor.restype = ctypes.c_void_p
    if hasattr(user32, "GetWindowThreadProcessId"):
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
    if hasattr(user32, "GetWindowTextW"):
        user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

    if hasattr(shell32, "ShellExecuteW"):
        shell32.ShellExecuteW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_int,
        ]
        shell32.ShellExecuteW.restype = ctypes.c_void_p


def _get_uipi_dlls() -> tuple[Any, Any, Any, Any, bool]:
    """Return `(kernel32, advapi32, user32, shell32, use_ctypes_last_error)`.

    On real Windows, lazily creates private `ctypes.WinDLL(..., use_last_error=True)`
    instances with explicit 64-bit safe `argtypes`/`restype` so `HANDLE`/`HWND`/`PSID`
    pointers are never truncated to 32-bit `c_int`. In unit tests where `ctypes.windll`
    is monkeypatched to a fake object, transparently uses that fake object.
    """
    global _UIPI_DLL_CACHE
    windll = getattr(ctypes, "windll", None)
    win_dll_cls = getattr(ctypes, "WinDLL", None)
    lib_loader_cls = getattr(ctypes, "LibraryLoader", None)
    is_real_windll = (
        win_dll_cls is not None
        and lib_loader_cls is not None
        and isinstance(windll, lib_loader_cls)
    )
    if is_real_windll:
        if _UIPI_DLL_CACHE is None:
            k32 = win_dll_cls("kernel32", use_last_error=True)
            a32 = win_dll_cls("advapi32", use_last_error=True)
            u32 = win_dll_cls("user32", use_last_error=True)
            s32 = win_dll_cls("shell32", use_last_error=True)
            _configure_uipi_dll_prototypes(k32, a32, u32, s32)
            _UIPI_DLL_CACHE = (k32, a32, u32, s32)
        k32, a32, u32, s32 = _UIPI_DLL_CACHE
        return (k32, a32, u32, s32, True)

    return (
        getattr(windll, "kernel32", None),
        getattr(windll, "advapi32", None),
        getattr(windll, "user32", None),
        getattr(windll, "shell32", None),
        False,
    )


def _last_win32_error(kernel32: Any, use_ctypes_last_error: bool, default: int = 0) -> int:
    if use_ctypes_last_error and hasattr(ctypes, "get_last_error"):
        return int(ctypes.get_last_error())
    if kernel32 is not None and hasattr(kernel32, "GetLastError"):
        return int(kernel32.GetLastError())
    return default


def _read_token_integrity_and_uiaccess(
    token_handle: int,
    *,
    kernel32: Any = None,
    advapi32: Any = None,
    use_ctypes_last_error: bool | None = None,
) -> tuple[int | None, bool, int]:
    """Return `(integrity_rid, uiaccess, last_error)` for an open Win32 process token."""
    if kernel32 is None or advapi32 is None or use_ctypes_last_error is None:
        k32, a32, _, _, use_le = _get_uipi_dlls()
        kernel32 = k32 if kernel32 is None else kernel32
        advapi32 = a32 if advapi32 is None else advapi32
        use_ctypes_last_error = use_le if use_ctypes_last_error is None else use_ctypes_last_error
    if advapi32 is None or kernel32 is None or not hasattr(advapi32, "GetTokenInformation"):
        return (None, False, 0)

    rid: int | None = None
    uiaccess = False
    needed = ctypes.c_uint32(0)
    advapi32.GetTokenInformation(token_handle, TOKEN_INFORMATION_INTEGRITY_LEVEL, None, 0, ctypes.byref(needed))
    if needed.value > 0:
        buf = ctypes.create_string_buffer(needed.value)
        ok = advapi32.GetTokenInformation(token_handle, TOKEN_INFORMATION_INTEGRITY_LEVEL, buf, needed.value, ctypes.byref(needed))
        if ok:
            label = ctypes.cast(buf, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents
            sid_ptr = label.Label.Sid
            if sid_ptr and hasattr(advapi32, "GetSidSubAuthorityCount") and hasattr(advapi32, "GetSidSubAuthority"):
                cnt_ptr = advapi32.GetSidSubAuthorityCount(sid_ptr)
                if cnt_ptr:
                    cnt = ctypes.cast(cnt_ptr, ctypes.POINTER(ctypes.c_ubyte)).contents.value
                    if cnt > 0:
                        rid_ptr = advapi32.GetSidSubAuthority(sid_ptr, cnt - 1)
                        if rid_ptr:
                            rid = int(ctypes.cast(rid_ptr, ctypes.POINTER(ctypes.c_uint32)).contents.value)
        else:
            err = _last_win32_error(kernel32, use_ctypes_last_error, 0)
            if err:
                return (None, False, err)
    else:
        err = _last_win32_error(kernel32, use_ctypes_last_error, 0)
        if err:
            return (None, False, err)

    ui_val = ctypes.c_uint32(0)
    ui_len = ctypes.c_uint32(ctypes.sizeof(ui_val))
    if advapi32.GetTokenInformation(
        token_handle,
        TOKEN_INFORMATION_UIACCESS,
        ctypes.byref(ui_val),
        ui_len,
        ctypes.byref(ui_len),
    ):
        uiaccess = bool(ui_val.value)
    return (rid, uiaccess, 0)


def get_process_integrity_info(pid: int | None = None) -> tuple[int | None, bool, int, str]:
    """Return `(integrity_rid, uiaccess, win32_err, exe_basename)` for `pid` (or current process when `pid is None`)."""
    if sys.platform != "win32":
        return (None, False, 0, "")
    kernel32, advapi32, _, _, use_le = _get_uipi_dlls()
    if kernel32 is None or advapi32 is None:
        return (None, False, 0, "")
    if not all(hasattr(kernel32, fn) for fn in ("OpenProcess", "CloseHandle", "GetCurrentProcess")) or not hasattr(advapi32, "OpenProcessToken"):
        return (None, False, 0, "")

    close_proc = False
    if pid is None:
        hproc = kernel32.GetCurrentProcess()
    else:
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not hproc:
            err = _last_win32_error(kernel32, use_le, ERROR_ACCESS_DENIED)
            return (None, False, err, "")
        close_proc = True

    exe_name = ""
    htok = ctypes.c_void_p(0)
    try:
        if hasattr(kernel32, "QueryFullProcessImageNameW"):
            buf_len = ctypes.c_uint32(260)
            name_buf = ctypes.create_unicode_buffer(260)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, name_buf, ctypes.byref(buf_len)):
                raw_path = name_buf.value.strip()
                if raw_path:
                    exe_name = raw_path.replace("\\", "/").rsplit("/", 1)[-1]
        if not advapi32.OpenProcessToken(hproc, TOKEN_QUERY, ctypes.byref(htok)):
            err = _last_win32_error(kernel32, use_le, ERROR_ACCESS_DENIED)
            return (None, False, err, exe_name)
        rid, uiaccess, err = _read_token_integrity_and_uiaccess(
            htok.value,
            kernel32=kernel32,
            advapi32=advapi32,
            use_ctypes_last_error=use_le,
        )
        return (rid, uiaccess, err, exe_name)
    finally:
        if htok.value:
            kernel32.CloseHandle(htok.value)
        if close_proc and hproc:
            kernel32.CloseHandle(hproc)


def is_windows_admin_or_high_integrity() -> bool:
    """Return True when running on Windows at High/System integrity (or with UIAccess=1)."""
    if sys.platform != "win32":
        return False
    rid, uiaccess, _, _ = get_process_integrity_info(None)
    if uiaccess:
        return True
    return rid is not None and rid >= SECURITY_MANDATORY_HIGH_RID


def relaunch_windows_as_admin(executable: str | None = None, args: list[str] | None = None) -> bool:
    """Prompt Windows UAC (`ShellExecuteW(..., 'runas', ...)`) to relaunch OceanDive elevated."""
    if sys.platform != "win32":
        return False
    _, _, _, shell32, _ = _get_uipi_dlls()
    if shell32 is None or not hasattr(shell32, "ShellExecuteW"):
        return False
    exe = executable or sys.executable
    arg_list = list(sys.argv) if args is None else list(args)
    params = subprocess.list2cmdline(arg_list) if arg_list else ""
    rc = int(shell32.ShellExecuteW(None, "runas", exe, params, None, 1) or 0)
    return rc > 32


def check_windows_uipi_target(px: int | None = None, py: int | None = None) -> tuple[bool, str]:
    """Check whether Windows UIPI would silently block `SendInput` to the target child/root window.

    Checks both the hit child window (`WindowFromPoint`) and its top-level root window (`GetAncestor(..., GA_ROOT)`),
    or the active foreground window for pure keyboard input when `(px, py)` is omitted.
    """
    if sys.platform != "win32":
        return (True, "")
    _, _, user32, _, _ = _get_uipi_dlls()
    if user32 is None or not hasattr(user32, "GetWindowThreadProcessId"):
        return (True, "")

    self_rid, self_uiaccess, _, _ = get_process_integrity_info(None)
    if self_uiaccess or self_rid is None or self_rid >= SECURITY_MANDATORY_HIGH_RID:
        return (True, "")

    hwnds: list[int] = []
    if px is not None and py is not None and hasattr(user32, "WindowFromPoint"):
        h_hit = int(user32.WindowFromPoint(_POINT(int(px), int(py))) or 0)
        if h_hit:
            hwnds.append(h_hit)
    elif hasattr(user32, "GetForegroundWindow"):
        h_fg = int(user32.GetForegroundWindow() or 0)
        if h_fg:
            hwnds.append(h_fg)

    if hwnds and hasattr(user32, "GetAncestor"):
        h_root = int(user32.GetAncestor(hwnds[0], GA_ROOT) or 0)
        if h_root and h_root not in hwnds:
            hwnds.append(h_root)

    my_pid = os.getpid()
    seen_pids: set[int] = set()
    for hwnd in hwnds:
        pid_val = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)
        if not pid or pid == my_pid or pid in seen_pids:
            continue
        seen_pids.add(pid)
        t_rid, _, err, exe_name = get_process_integrity_info(pid)
        blocked = (err == ERROR_ACCESS_DENIED) or (t_rid is not None and t_rid > self_rid)
        if blocked:
            title = ""
            if hasattr(user32, "GetWindowTextW"):
                tbuf = ctypes.create_unicode_buffer(128)
                if user32.GetWindowTextW(hwnd, tbuf, 128) > 0:
                    title = tbuf.value.strip()
            target_desc = exe_name or title or f"pid={pid}"
            if exe_name and title and exe_name.lower() not in title.lower():
                target_desc = f"{exe_name} ({title})"
            t_lbl = "High/Admin (access denied)" if err == ERROR_ACCESS_DENIED and t_rid is None else _integrity_label(t_rid)
            return (
                False,
                f"Windows UIPI blocked: target window '{target_desc}' runs at {t_lbl}, "
                f"higher than OceanDive ({_integrity_label(self_rid)}, UIAccess=0). "
                "Please take over this step manually or click 'Restart as Admin' in Settings.",
            )
    return (True, "")


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", ctypes.c_uint32 * 3),
    ]


_DPI_INITIALIZED = False


def enable_windows_dpi_awareness() -> None:
    """Enable Per-Monitor DPI Awareness v2 on Windows so physical pixels == SendInput coordinates."""
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED or sys.platform != "win32":
        return
    _DPI_INITIALIZED = True
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4 & ((1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1))):
                return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # type: ignore[attr-defined]
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()  # type: ignore[attr-defined]
    except Exception:
        pass


def get_windows_primary_bounds() -> tuple[int, int, int, int]:
    """Return `(0, 0, width, height)` of the primary Windows display in physical pixels."""
    if sys.platform != "win32":
        sim = os.environ.get("MINISKYDIVE_PRIMARY_BOUNDS", "").strip().lower()
        if "x" in sim:
            try:
                sw, sh = (int(p) for p in sim.split("x", 1))
                if sw > 0 and sh > 0:
                    return (0, 0, sw, sh)
            except Exception:
                pass
        return (0, 0, 1920, 1080)
    enable_windows_dpi_awareness()
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    w = max(1, int(user32.GetSystemMetrics(SM_CXSCREEN)))
    h = max(1, int(user32.GetSystemMetrics(SM_CYSCREEN)))
    return (0, 0, w, h)


def get_windows_virtual_bounds() -> tuple[int, int, int, int]:
    """Return `(vx, vy, vw, vh)` across the entire Windows virtual desktop."""
    if sys.platform != "win32":
        return (0, 0, 1920, 1080)
    enable_windows_dpi_awareness()
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    vx = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    if vw <= 0 or vh <= 0:
        return get_windows_primary_bounds()
    return (vx, vy, vw, vh)


def check_windows_permissions() -> dict[str, Any]:
    """Report Windows Win32 availability and primary screen dimensions."""
    info: dict[str, Any] = {
        "platform": sys.platform,
        "win32_available": sys.platform == "win32",
        "screen_recording": False,
        "accessibility": False,
        "logical_width": None,
        "logical_height": None,
    }
    if sys.platform != "win32":
        return info
    try:
        _, _, w, h = get_windows_primary_bounds()
        info["screen_recording"] = True
        info["accessibility"] = True
        info["logical_width"] = float(w)
        info["logical_height"] = float(h)
    except Exception as exc:
        info["win32_error"] = str(exc)
    return info


def recent_synthetic_esc(window_s: float = 0.20) -> bool:
    return (time.monotonic() - _LAST_SYNTHETIC_ESC_AT) <= window_s


# --------------------------------------------------------------------------- GDI helpers
_GDI_DLL_CACHE: tuple[Any, Any] | None = None


def _configure_gdi_prototypes(user32: Any, gdi32: Any) -> None:
    """Declare explicit 64-bit safe argtypes/restype for the small-region verification grab."""
    if hasattr(user32, "GetDC"):
        user32.GetDC.argtypes = [ctypes.c_void_p]
        user32.GetDC.restype = ctypes.c_void_p
    if hasattr(user32, "ReleaseDC"):
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.ReleaseDC.restype = ctypes.c_int
    if hasattr(user32, "GetForegroundWindow"):
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = ctypes.c_void_p
    if hasattr(gdi32, "CreateCompatibleDC"):
        gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
    if hasattr(gdi32, "CreateDIBSection"):
        gdi32.CreateDIBSection.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        gdi32.CreateDIBSection.restype = ctypes.c_void_p
    if hasattr(gdi32, "SelectObject"):
        gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi32.SelectObject.restype = ctypes.c_void_p
    if hasattr(gdi32, "BitBlt"):
        gdi32.BitBlt.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint32,
        ]
        gdi32.BitBlt.restype = ctypes.c_int
    if hasattr(gdi32, "DeleteObject"):
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi32.DeleteObject.restype = ctypes.c_int
    if hasattr(gdi32, "DeleteDC"):
        gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
        gdi32.DeleteDC.restype = ctypes.c_int


def _get_gdi_dlls() -> tuple[Any, Any] | None:
    """Return `(user32, gdi32)` with 64-bit safe prototypes.

    Mirrors `_get_uipi_dlls()`: on real Windows lazily creates private
    `ctypes.WinDLL(..., use_last_error=True)` instances, while unit tests that monkeypatch
    `ctypes.windll` transparently get the fake object (whose missing entry points simply
    disable verification).
    """
    global _GDI_DLL_CACHE
    windll = getattr(ctypes, "windll", None)
    win_dll_cls = getattr(ctypes, "WinDLL", None)
    lib_loader_cls = getattr(ctypes, "LibraryLoader", None)
    is_real_windll = (
        win_dll_cls is not None
        and lib_loader_cls is not None
        and isinstance(windll, lib_loader_cls)
    )
    if is_real_windll:
        if _GDI_DLL_CACHE is None:
            u32 = win_dll_cls("user32", use_last_error=True)
            g32 = win_dll_cls("gdi32", use_last_error=True)
            _configure_gdi_prototypes(u32, g32)
            _GDI_DLL_CACHE = (u32, g32)
        return _GDI_DLL_CACHE
    u32 = getattr(windll, "user32", None)
    g32 = getattr(windll, "gdi32", None)
    if u32 is None or g32 is None:
        return None
    return (u32, g32)


def _grab_region_bgra(x: int, y: int, w: int, h: int) -> bytes | None:
    """Grab a small top-down 32bpp BGRA region from the screen DC (verification only)."""
    if sys.platform != "win32" or w <= 0 or h <= 0:
        return None
    dlls = _get_gdi_dlls()
    if dlls is None:
        return None
    user32, gdi32 = dlls
    needed_u = ("GetDC", "ReleaseDC")
    needed_g = ("CreateCompatibleDC", "CreateDIBSection", "SelectObject", "BitBlt", "DeleteObject", "DeleteDC")
    if not all(hasattr(user32, n) for n in needed_u) or not all(hasattr(gdi32, n) for n in needed_g):
        return None
    try:
        hdc_screen = user32.GetDC(0)
        if not hdc_screen:
            return None
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = int(w)
        bmi.bmiHeader.biHeight = -int(h)
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(
            hdc_mem,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
            ctypes.byref(bits_ptr),
            None,
            0,
        )
        if not hbmp or not bits_ptr.value:
            if hdc_mem:
                gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(0, hdc_screen)
            return None
        old_obj = gdi32.SelectObject(hdc_mem, hbmp)
        try:
            if not gdi32.BitBlt(hdc_mem, 0, 0, int(w), int(h), hdc_screen, int(x), int(y), SRCCOPY):
                return None
            return ctypes.string_at(bits_ptr.value, int(w) * int(h) * 4)
        finally:
            gdi32.SelectObject(hdc_mem, old_obj)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(0, hdc_screen)
    except Exception:
        return None


def _foreground_hwnd() -> int:
    """Current foreground window handle (0 when unavailable, e.g. under a faked user32)."""
    if sys.platform != "win32":
        return 0
    dlls = _get_gdi_dlls()
    if dlls is None or not hasattr(dlls[0], "GetForegroundWindow"):
        return 0
    try:
        return int(dlls[0].GetForegroundWindow() or 0)
    except Exception:
        return 0


def _regions_differ(before: bytes, after: bytes, *, min_changed: int = CLICK_VERIFY_MIN_CHANGED_PX) -> bool:
    """True when at least `min_changed` pixels differ (alpha ignored; GDI alpha is undefined)."""
    if before == after:
        return False
    if len(before) != len(after):
        return True
    try:
        import numpy as _np  # local import: only the verification path needs it
    except Exception:  # noqa: BLE001
        _np = None  # type: ignore[assignment]
    if _np is not None and len(before) % 4 == 0:
        try:
            a = _np.frombuffer(before, dtype=_np.uint8).reshape(-1, 4)[:, :3]
            b = _np.frombuffer(after, dtype=_np.uint8).reshape(-1, 4)[:, :3]
            return int(_np.count_nonzero(_np.any(a != b, axis=1))) >= min_changed
        except Exception:  # noqa: BLE001
            pass
    changed = 0
    for i in range(0, len(before) - 3, 4):
        if before[i : i + 3] != after[i : i + 3]:
            changed += 1
            if changed >= min_changed:
                return True
    return False


def _verify_region(px: int, py: int, bounds: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Clip a `CLICK_VERIFY_REGION_PX` square centred on the click point to `bounds`."""
    ox, oy, ow, oh = bounds
    half = max(4, CLICK_VERIFY_REGION_PX // 2)
    x0 = max(ox, min(ox + ow - 1, int(px) - half))
    y0 = max(oy, min(oy + oh - 1, int(py) - half))
    w = max(2, min(CLICK_VERIFY_REGION_PX, ox + ow - x0))
    h = max(2, min(CLICK_VERIFY_REGION_PX, oy + oh - y0))
    return (x0, y0, w, h)


def _verify_click(
    px: int,
    py: int,
    before: bytes | None,
    fg_before: int,
    *,
    bounds: tuple[int, int, int, int],
    budget_ms: int = CLICK_VERIFY_BUDGET_MS,
    first_poll_ms: int = CLICK_VERIFY_FIRST_POLL_MS,
) -> tuple[bool, float]:
    """Poll a small region + the foreground window for up to `budget_ms`. Returns `(changed, ms)`.

    A screen readback is vsync-locked (~16.5 ms) so polling faster than that is pointless:
    the loop simply re-reads as fast as the display allows, with a tiny gap between reads.
    The first read happens `first_poll_ms` after the click (long enough for the target app
    to process the injected input, short enough to stay inside the happy-path budget); the
    cheap foreground-window check runs first so a window activation costs ~0.01 ms.
    """
    t0 = time.perf_counter()
    deadline = t0 + max(0.0, budget_ms / 1000.0)
    rx, ry, rw, rh = _verify_region(px, py, bounds)
    gap = max(0.0, CLICK_VERIFY_POLL_GAP_MS / 1000.0)
    wait = max(0.0, first_poll_ms / 1000.0)
    polls = 0
    while True:
        now = time.perf_counter()
        if wait > 0.0 and now + wait < deadline:
            time.sleep(wait)
        polls += 1
        fg_after = _foreground_hwnd()
        if fg_before and fg_after and fg_after != fg_before:
            return (True, (time.perf_counter() - t0) * 1000.0)
        if before is not None:
            after = _grab_region_bgra(rx, ry, rw, rh)
            if after is not None and _regions_differ(before, after):
                return (True, (time.perf_counter() - t0) * 1000.0)
        if time.perf_counter() >= deadline:
            return (False, (time.perf_counter() - t0) * 1000.0)
        wait = gap


def _snap_click_point(
    px: int,
    py: int,
    *,
    bounds: tuple[int, int, int, int],
    enabled: bool,
    max_shift_px: float = UIA_SNAP_MAX_SHIFT_PX,
) -> Any:
    """UIA snap wrapper. Returns a `uia_snap.SnapResult` or None; never raises."""
    if not enabled:
        return None
    try:
        from . import uia_snap

        return uia_snap.snap_point(
            px,
            py,
            screen_bounds=bounds,
            max_shift_px=max_shift_px,
            enabled=enabled,
            prepare=enable_windows_dpi_awareness,
        )
    except Exception:
        return None


_UIA_CONTROL_TYPE_NAMES: dict[int, str] = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit",
    50005: "Hyperlink", 50006: "Image", 50007: "ListItem", 50008: "List", 50009: "Menu",
    50010: "MenuBar", 50011: "MenuItem", 50012: "ProgressBar", 50013: "RadioButton",
    50014: "ScrollBar", 50015: "Slider", 50016: "Spinner", 50017: "StatusBar", 50018: "Tab",
    50019: "TabItem", 50020: "Text", 50021: "ToolBar", 50022: "ToolTip", 50023: "Tree",
    50024: "TreeItem", 50025: "Custom", 50026: "Group", 50027: "Thumb", 50028: "DataGrid",
    50029: "DataItem", 50030: "Document", 50031: "SplitButton", 50032: "Window", 50033: "Pane",
    50034: "Header", 50035: "HeaderItem", 50036: "Table", 50037: "TitleBar", 50038: "Separator",
}


def _element_info_from_probe(probe: Any) -> ElementInfo | None:
    if probe is None:
        return None
    names = tuple(str(n) for n in (getattr(probe, "names", ()) or ()) if str(n).strip())
    control_type = int(getattr(probe, "control_type", 0) or 0)
    return ElementInfo(
        name=" / ".join(names)[:200],
        control_type=_UIA_CONTROL_TYPE_NAMES.get(control_type, str(control_type) if control_type else ""),
        class_name=str(getattr(probe, "class_name", "") or "")[:80],
        is_password=bool(getattr(probe, "is_password", False)),
        leaf_name=(names[0][:120] if names else ""),
        is_container=bool(getattr(probe, "is_container", False)),
    )


def probe_physical_point(px: int, py: int) -> ElementInfo | None:
    """Read-only UIA lookup at an already-physical desktop point. Never raises, never injects input."""
    if sys.platform != "win32":
        return None
    try:
        from . import uia_snap

        probe = uia_snap.probe_point(int(px), int(py), prepare=enable_windows_dpi_awareness)
    except Exception:
        return None
    return _element_info_from_probe(probe)


def probe_focused_element() -> ElementInfo | None:
    """Read-only UIA lookup for whatever currently owns keyboard focus (used before `type`)."""
    if sys.platform != "win32":
        return None
    try:
        from . import uia_snap

        probe = uia_snap.probe_focused(prepare=enable_windows_dpi_awareness)
    except Exception:
        return None
    return _element_info_from_probe(probe)


def capture_windows_screen(
    *,
    max_edge: int = 1280,
    jpeg_quality: int = 65,
    seq: int = 0,
    jpeg_optimize: bool | None = None,
) -> ScreenFrame:
    """Capture the primary Windows display via `mss` (if installed) or native Win32 GDI `BitBlt`.

    `jpeg_optimize=None` uses the module-level `CAPTURE_JPEG_OPTIMIZE` default (off: the
    optimized Huffman pass costs ~6 ms for ~7 % fewer bytes and the frame is transient).
    Output dimensions and the `ScreenFrame` contract are unchanged.
    """
    if sys.platform != "win32" and os.environ.get("MINISKYDIVE_ALLOW_MSS_SIM") != "1":
        raise RuntimeError("capture_windows_screen is only available on Windows")
    enable_windows_dpi_awareness()

    global _UIA_PREWARMED
    if UIA_SNAP_ENABLED and not _UIA_PREWARMED:
        _UIA_PREWARMED = True
        try:  # start the UIA worker off the action path (non-blocking, read-only warm-up)
            from . import uia_snap

            uia_snap.prewarm(prepare=enable_windows_dpi_awareness, blocking=False)
        except Exception:
            pass

    rgb: Image.Image | None = None
    try:
        import mss  # type: ignore[import-not-found]

        mss_cls = getattr(mss, "MSS", None) or getattr(mss, "mss", None)
        with mss_cls() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            raw = sct.grab(mon)
            rgb = Image.frombuffer("RGB", raw.size, raw.bgra, "raw", "BGRX", 0, 1)
    except Exception:
        rgb = None

    if rgb is None:
        _, _, w, h = get_windows_primary_bounds()
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        gdi32 = ctypes.windll.gdi32  # type: ignore[attr-defined]
        hdc_screen = user32.GetDC(0)
        if not hdc_screen:
            raise RuntimeError("Win32 GetDC(0) failed (desktop may be locked / UAC secure desktop active)")
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # negative = top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(
            hdc_mem,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
            ctypes.byref(bits_ptr),
            None,
            0,
        )
        if not hbmp or not bits_ptr.value:
            if hdc_mem:
                gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(0, hdc_screen)
            raise RuntimeError("Win32 CreateDIBSection failed")
        old_obj = gdi32.SelectObject(hdc_mem, hbmp)
        try:
            ok = gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, 0, 0, SRCCOPY | CAPTUREBLT)
            if not ok:
                raise RuntimeError("Win32 BitBlt failed")
            buf_bytes = ctypes.string_at(bits_ptr.value, w * h * 4)
            rgb = Image.frombuffer("RGB", (w, h), buf_bytes, "raw", "BGRX", 0, 1)
        finally:
            gdi32.SelectObject(hdc_mem, old_obj)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(0, hdc_screen)

    pw, ph = rgb.size
    longest = max(pw, ph)
    if max_edge > 0 and longest > max_edge:
        scale = max_edge / float(longest)
        out_w = max(2, int(round(pw * scale)))
        out_h = max(2, int(round(ph * scale)))
        rgb = rgb.resize((out_w, out_h), Image.Resampling.BILINEAR)
    else:
        out_w, out_h = pw, ph

    out_buf = io.BytesIO()
    optimize = CAPTURE_JPEG_OPTIMIZE if jpeg_optimize is None else bool(jpeg_optimize)
    rgb.save(
        out_buf,
        format="JPEG",
        quality=max(20, min(95, int(jpeg_quality))),
        optimize=optimize,
    )
    return ScreenFrame(jpeg_bytes=out_buf.getvalue(), width=out_w, height=out_h, seq=seq)


def map_windows_coords(
    x: int | float,
    y: int | float,
    *,
    frame: ScreenFrame | None,
    primary_bounds: tuple[int, int, int, int],
    coord_space: str = "pixel",
) -> tuple[int, int]:
    """Map model coordinates (`0..frame.width` or `0..1000`) to primary Windows display pixels."""
    ox, oy, pw, ph = primary_bounds
    pw, ph = max(1, pw), max(1, ph)
    if coord_space == "pixel" and frame is not None and frame.width > 0 and frame.height > 0:
        # The wire protocol maps 1000 to the last pixel, not the frame extent.
        # Use the same inclusive interval on both sides so 1:1 maps are exact.
        nx = max(0.0, min(1.0, float(x) / max(1, frame.width - 1)))
        ny = max(0.0, min(1.0, float(y) / max(1, frame.height - 1)))
    elif coord_space == "pixel":
        return (
            ox + max(0, min(pw - 1, int(round(float(x))))),
            oy + max(0, min(ph - 1, int(round(float(y))))),
        )
    else:
        nx = max(0.0, min(1.0, float(x) / 1000.0))
        ny = max(0.0, min(1.0, float(y) / 1000.0))
    return (
        ox + max(0, min(pw - 1, int(round(nx * (pw - 1))))),
        oy + max(0, min(ph - 1, int(round(ny * (ph - 1))))),
    )


def normalize_to_win32_absolute(
    px: int,
    py: int,
    virtual_bounds: tuple[int, int, int, int],
) -> tuple[int, int]:
    """Convert virtual-desktop pixel `(px, py)` into `0..65535` `MOUSEEVENTF_VIRTUALDESK` coordinates."""
    vx, vy, vw, vh = virtual_bounds
    vw, vh = max(2, vw), max(2, vh)
    ax = int(round(((px - vx) * 65535.0) / float(vw - 1)))
    ay = int(round(((py - vy) * 65535.0) / float(vh - 1)))
    return (max(0, min(65535, ax)), max(0, min(65535, ay)))


def scroll_pixels_to_ticks(delta_pixels: int) -> int:
    """Convert a protocol pixel scroll delta into Windows wheel notches (1..20).

    Mirrors the Linux executor's pixel->tick mapping (`agent/prompts.py` defines `scroll X Y DX DY`
    in pixels). Small deltas (<= 20) are treated as one notch per unit; larger pixel deltas are
    converted at ~60 px per notch and capped at 20 notches per event.
    """
    n = abs(int(delta_pixels))
    if n == 0:
        return 0
    return max(1, min(20, n if n <= 20 else max(1, n // 60)))


def resolve_windows_vk(key_name: str, *, in_combo: bool = False) -> int | None:
    """Resolve a key name into a Win32 Virtual-Key code (`VK_*`)."""
    k = key_name.strip().lower()
    if not k:
        return None
    # On Windows, models often emit `cmd+c`/`cmd+v`/`cmd+a` out of habit; map `cmd`/`command` in combos
    # to `VK_CONTROL` unless it is a Windows-shell shortcut (`cmd+d`, `cmd+e`), while standalone `cmd` opens Start.
    if k in ("cmd", "command"):
        return 0x11 if in_combo else 0x5B
    if k in WINDOWS_VK:
        return WINDOWS_VK[k]
    if len(k) == 1 and "a" <= k <= "z":
        return ord(k.upper())
    if len(k) == 1 and "0" <= k <= "9":
        return ord(k)
    return None


def _find_windows_shortcut(name: str) -> str | None:
    """Search Windows Start Menu `.lnk` entries and common Program Files directories."""
    target_low = name.strip().lower()
    if not target_low:
        return None
    roots = [
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("USERPROFILE", "")) / "Desktop",
    ]
    best_partial: str | None = None
    for root in roots:
        if not str(root) or not root.is_dir():
            continue
        try:
            for lnk in root.rglob("*.lnk"):
                stem = lnk.stem.lower()
                if stem == target_low:
                    return str(lnk)
                if best_partial is None and target_low in stem:
                    best_partial = str(lnk)
        except OSError:
            continue
    return best_partial


class WindowsExecutor:
    """Real Windows 10/11 desktop executor via Win32 `SendInput`."""

    def __init__(
        self,
        *,
        app_open_wait_ms: int = 200,
        coord_space: str = "pixel",
        dry_run: bool = False,
        uia_snap: bool | None = None,
        verify_clicks: bool | None = None,
        invoke_fallback: bool | None = None,
    ) -> None:
        self.app_open_wait_ms = app_open_wait_ms
        self.coord_space = coord_space
        self.dry_run = bool(dry_run) or _env_flag("MINISKYDIVE_DRY_RUN", False)
        self.uia_snap = UIA_SNAP_ENABLED if uia_snap is None else bool(uia_snap)
        self.verify_clicks = CLICK_VERIFY_ENABLED if verify_clicks is None else bool(verify_clicks)
        self.invoke_fallback = CLICK_INVOKE_FALLBACK if invoke_fallback is None else bool(invoke_fallback)
        # Set by the caller: returns True once the user has taken the mouse/keyboard, so nothing
        # more may be injected. Checked immediately before input, never in the middle of a
        # down/up pair (that would leave a button or a modifier key stuck).
        self.abort_check: Callable[[], bool] | None = None
        # Physical point the safety gate already snapped and probed for this command. When set,
        # the click goes there verbatim instead of snapping again, so the gate and the click can
        # never disagree - even across processes.
        self.gate_point: tuple[int, int] | None = None
        self._resolved_lock = threading.Lock()
        self._resolved_pointer: tuple[str, int, int, int, int, Any] | None = None

    @property
    def resolved_pointer(self) -> tuple[str, int, int, int, int] | None:
        """What the last `probe_element` resolved, as `(verb, raw_x, raw_y, x, y)`."""
        with self._resolved_lock:
            cached = self._resolved_pointer
        return None if cached is None else cached[:5]

    def _aborted(self) -> bool:
        check = self.abort_check
        if check is None:
            return False
        try:
            return bool(check())
        except Exception:
            return False

    def _refuse_if_aborted(self) -> None:
        if self._aborted():
            raise WindowsTakeoverError("user_takeover")

    def _resolved_click_point(
        self,
        verb: str,
        px: int,
        py: int,
        *,
        bounds: tuple[int, int, int, int],
        frame: ScreenFrame | None,
    ) -> tuple[int, int, Any]:
        """Where will this click really land?

        The safety gate probes the point the click lands on, and the click must reuse that same
        point: snapping twice could put the gate on one control and the click on another.
        """
        forced = self.gate_point
        if forced is not None:
            return int(forced[0]), int(forced[1]), None
        key = (verb, int(px), int(py))
        with self._resolved_lock:
            cached = self._resolved_pointer
        if cached is not None and cached[:3] == key:
            return cached[3], cached[4], cached[5]
        snap = None
        out_x, out_y = int(px), int(py)
        if self.uia_snap and frame is not None and not self.dry_run:
            snap = _snap_click_point(px, py, bounds=bounds, enabled=self.uia_snap)
            if snap is not None and getattr(snap, "snapped", False):
                out_x, out_y = int(snap.x), int(snap.y)
        with self._resolved_lock:
            self._resolved_pointer = (verb, int(px), int(py), out_x, out_y, snap)
        return out_x, out_y, snap

    def _forget_resolved_pointer(self) -> None:
        with self._resolved_lock:
            self._resolved_pointer = None

    def _send_inputs(self, items: list[_INPUT]) -> None:
        if not items or sys.platform != "win32":
            return
        arr = (_INPUT * len(items))(*items)
        sent = ctypes.windll.user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT))  # type: ignore[attr-defined]
        if sent == 0:
            raise RuntimeError("Win32 SendInput returned 0 (target window may be running elevated as Administrator)")

    def _mouse_input(self, flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> _INPUT:
        inp = _INPUT()
        inp.type = INPUT_MOUSE
        inp.u.mi = _MOUSEINPUT(
            dx=dx,
            dy=dy,
            mouseData=ctypes.c_uint32(data & 0xFFFFFFFF).value,
            dwFlags=flags,
            time=0,
            dwExtraInfo=SYNTHETIC_WIN_TAG,
        )
        return inp

    def _vk_input(self, vk: int, *, up: bool = False) -> _INPUT:
        global _LAST_SYNTHETIC_ESC_AT
        if vk == 0x1B:
            _LAST_SYNTHETIC_ESC_AT = time.monotonic()
        flags = KEYEVENTF_KEYUP if up else 0
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        inp = _INPUT()
        inp.type = INPUT_KEYBOARD
        inp.u.ki = _KEYBDINPUT(
            wVk=vk,
            wScan=0,
            dwFlags=flags,
            time=0,
            dwExtraInfo=SYNTHETIC_WIN_TAG,
        )
        return inp

    def _unicode_inputs(self, text: str) -> list[_INPUT]:
        """Encode arbitrary Unicode (including CJK & surrogate-pair emoji) into `KEYEVENTF_UNICODE` events."""
        events: list[_INPUT] = []
        for ch in text:
            if ch == "\r":
                continue
            if ch == "\n":
                events.append(self._vk_input(0x0D, up=False))
                events.append(self._vk_input(0x0D, up=True))
                continue
            if ch == "\t":
                events.append(self._vk_input(0x09, up=False))
                events.append(self._vk_input(0x09, up=True))
                continue
            utf16 = ch.encode("utf-16-le")
            for i in range(0, len(utf16), 2):
                unit = int.from_bytes(utf16[i : i + 2], "little")
                down = _INPUT()
                down.type = INPUT_KEYBOARD
                down.u.ki = _KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=SYNTHETIC_WIN_TAG)
                up = _INPUT()
                up.type = INPUT_KEYBOARD
                up.u.ki = _KEYBDINPUT(
                    wVk=0,
                    wScan=unit,
                    dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                    time=0,
                    dwExtraInfo=SYNTHETIC_WIN_TAG,
                )
                events.extend((down, up))
        return events

    def _move_abs(self, px: int, py: int) -> None:
        ax, ay = normalize_to_win32_absolute(px, py, get_windows_virtual_bounds())
        self._send_inputs([self._mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay)])

    def _exec_win32_sync(self, cmd: ActionCommand, frame: ScreenFrame | None) -> dict[str, Any] | None:
        enable_windows_dpi_awareness()
        verb = cmd.verb.lower()
        pbounds = get_windows_primary_bounds()
        vbounds = get_windows_virtual_bounds()

        def _pt(rx: Any, ry: Any) -> tuple[int, int]:
            return map_windows_coords(rx, ry, frame=frame, primary_bounds=pbounds, coord_space=self.coord_space)

        def _guard_uipi(tx: int | None = None, ty: int | None = None) -> None:
            allowed, reason = check_windows_uipi_target(tx, ty)
            if not allowed:
                raise WindowsUIPIError(reason)

        # Nothing at all may be injected once the user has taken over. Releasing a button the
        # agent pressed earlier is the one exception: refusing it would leave it stuck down.
        if verb != "mouse_up":
            self._refuse_if_aborted()

        if verb == "move":
            px, py = _pt(cmd.args["x"], cmd.args["y"])
            self._move_abs(px, py)
            return

        if verb in ("click", "right_click", "double_click"):
            px, py = _pt(cmd.args["x"], cmd.args["y"])
            px, py, snap = self._resolved_click_point(verb, px, py, bounds=pbounds, frame=frame)
            # Snapping can take tens of milliseconds: ask again before touching the pointer.
            self._refuse_if_aborted()
            _guard_uipi(px, py)
            self._move_abs(px, py)
            time.sleep(0.01)

            verify = self.verify_clicks and not self.dry_run
            before: bytes | None = None
            fg_before = 0
            if verify:
                rx, ry, rw, rh = _verify_region(px, py, pbounds)
                before = _grab_region_bgra(rx, ry, rw, rh)
                fg_before = _foreground_hwnd()
                if before is None and fg_before == 0:
                    verify = False  # nothing observable -> never claim verification, never Invoke()

            btn = "right" if verb == "right_click" else str(cmd.args.get("button", "left")).lower()
            if btn == "right":
                down_f, up_f = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
            elif btn == "middle":
                down_f, up_f = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
            else:
                down_f, up_f = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
            # Verification has just spent ~20 ms grabbing a region: the button is the last thing
            # that may still be withheld, and it must be if the user grabbed the mouse meanwhile.
            self._refuse_if_aborted()
            self._send_inputs([self._mouse_input(down_f), self._mouse_input(up_f)])
            if verb == "double_click":
                time.sleep(0.035)
                self._refuse_if_aborted()
                self._send_inputs([self._mouse_input(down_f), self._mouse_input(up_f)])

            verified: bool | None = None
            verify_ms = 0.0
            invoked = False
            if verify:
                verified, verify_ms = _verify_click(px, py, before, fg_before, bounds=pbounds)
                handle = int(getattr(snap, "handle", -1)) if snap is not None else -1
                if not verified and self.invoke_fallback and handle < 0 and self.gate_point is not None:
                    # The gate resolved this point in another process, so its snap handle is not
                    # ours: re-read the control under the very point we clicked, never a neighbour.
                    from . import uia_snap as _uia

                    handle = int(_uia.handle_at_point(px, py))
                if not verified and self.invoke_fallback and handle >= 0:
                    # Verification already spent its budget: never act a second time on a desktop
                    # the user has grabbed in the meantime.
                    self._refuse_if_aborted()
                    try:
                        from . import uia_snap as _uia

                        # `snap.invoke` is only probed for unnamed elements, so ask lazily here
                        # (this branch already spent the whole verification budget).
                        can_invoke = bool(getattr(snap, "invoke", False)) or bool(
                            _uia.element_has_invoke(handle)
                        )
                        invoked = can_invoke and bool(_uia.invoke_element(handle))
                    except Exception:
                        invoked = False
                    if invoked:
                        v2, ms2 = _verify_click(px, py, before, fg_before, bounds=pbounds, budget_ms=120)
                        verify_ms += ms2
                        verified = v2
            return {
                "click_point": (int(px), int(py)),
                "verified": verified,
                "verify_ms": verify_ms,
                "invoked": invoked,
                "snap": None
                if snap is None
                else {
                    "snapped": bool(getattr(snap, "snapped", False)),
                    "raw": (int(getattr(snap, "raw_x", px)), int(getattr(snap, "raw_y", py))),
                    "name": str(getattr(snap, "name", "")),
                    "rect": getattr(snap, "rect", None),
                    "invoke": bool(getattr(snap, "invoke", False)),
                    "reason": str(getattr(snap, "reason", "")),
                    "cost_ms": float(getattr(snap, "cost_ms", 0.0)),
                },
            }

        if verb == "mouse_down":
            px, py = _pt(cmd.args["x"], cmd.args["y"])
            _guard_uipi(px, py)
            self._move_abs(px, py)
            self._refuse_if_aborted()
            self._send_inputs([self._mouse_input(MOUSEEVENTF_LEFTDOWN)])
            return

        if verb == "mouse_up":
            px, py = _pt(cmd.args["x"], cmd.args["y"])
            if self._aborted():
                # The user owns the pointer now: release the button where it is instead of
                # dragging it back to a point they never aimed at.
                self._send_inputs([self._mouse_input(MOUSEEVENTF_LEFTUP)])
                return
            _guard_uipi(px, py)
            self._move_abs(px, py)
            self._send_inputs([self._mouse_input(MOUSEEVENTF_LEFTUP)])
            return

        if verb == "drag":
            x1, y1 = _pt(cmd.args["x1"], cmd.args["y1"])
            x2, y2 = _pt(cmd.args["x2"], cmd.args["y2"])
            _guard_uipi(x1, y1)
            self._move_abs(x1, y1)
            time.sleep(0.015)
            self._refuse_if_aborted()
            self._send_inputs([self._mouse_input(MOUSEEVENTF_LEFTDOWN)])
            try:
                steps = 14
                for i in range(1, steps + 1):
                    # The `finally` below always releases the button, so stopping mid-drag is safe.
                    self._refuse_if_aborted()
                    t = i / float(steps)
                    ix = int(round(x1 + (x2 - x1) * t))
                    iy = int(round(y1 + (y2 - y1) * t))
                    ax, ay = normalize_to_win32_absolute(ix, iy, vbounds)
                    self._send_inputs([self._mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay)])
                    time.sleep(0.01)
            finally:
                self._send_inputs([self._mouse_input(MOUSEEVENTF_LEFTUP)])
            return

        if verb in ("stroke", "circle", "ellipse"):
            from .executor import _catmull_rom_smooth

            pts: list[tuple[float, float]] = []
            if verb == "stroke":
                raw_pts = [_pt(p[0], p[1]) for p in cmd.args.get("points", []) if len(p) >= 2]
                pts = _catmull_rom_smooth([(float(a), float(b)) for a, b in raw_pts])
            elif verb == "circle":
                cx, cy = _pt(cmd.args["cx"], cmd.args["cy"])
                rx_pt, _ = _pt(float(cmd.args["cx"]) + float(cmd.args["r"]), cmd.args["cy"])
                r = max(2.0, abs(float(rx_pt - cx)))
                segs = max(16, min(64, int(cmd.args.get("segments", 36))))
                pts = [(cx + r * math.cos(2 * math.pi * i / segs), cy + r * math.sin(2 * math.pi * i / segs)) for i in range(segs + 1)]
            elif verb == "ellipse":
                cx, cy = _pt(cmd.args["cx"], cmd.args["cy"])
                rx_pt, _ = _pt(float(cmd.args["cx"]) + float(cmd.args["rx"]), cmd.args["cy"])
                _, ry_pt = _pt(cmd.args["cx"], float(cmd.args["cy"]) + float(cmd.args["ry"]))
                rx, ry = max(2.0, abs(float(rx_pt - cx))), max(2.0, abs(float(ry_pt - cy)))
                rad = math.radians(float(cmd.args.get("angle", 0.0)))
                ca, sa = math.cos(rad), math.sin(rad)
                segs = max(16, min(64, int(cmd.args.get("segments", 36))))
                for i in range(segs + 1):
                    th = 2 * math.pi * i / segs
                    lx, ly = rx * math.cos(th), ry * math.sin(th)
                    pts.append((cx + lx * ca - ly * sa, cy + lx * sa + ly * ca))
            if len(pts) >= 2:
                _guard_uipi(int(round(pts[0][0])), int(round(pts[0][1])))
                self._move_abs(int(round(pts[0][0])), int(round(pts[0][1])))
                time.sleep(0.015)
                self._refuse_if_aborted()
                self._send_inputs([self._mouse_input(MOUSEEVENTF_LEFTDOWN)])
                try:
                    for fx, fy in pts[1:]:
                        self._refuse_if_aborted()
                        ax, ay = normalize_to_win32_absolute(int(round(fx)), int(round(fy)), vbounds)
                        self._send_inputs([self._mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay)])
                        time.sleep(0.006)
                finally:
                    self._send_inputs([self._mouse_input(MOUSEEVENTF_LEFTUP)])
            return

        if verb == "scroll":
            px, py = _pt(cmd.args["x"], cmd.args["y"])
            _guard_uipi(px, py)
            self._move_abs(px, py)
            dx = int(cmd.args.get("dx", 0))
            dy = int(cmd.args.get("dy", 0))
            events: list[_INPUT] = []
            # Protocol convention (agent/prompts.py): DY>0 scrolls DOWN, DY<0 scrolls UP, DX>0 scrolls RIGHT
            # (pixels). Windows wheel deltas are positive for "rotated forward, away from the user"
            # (= scroll UP), so the vertical sign is flipped; MOUSEEVENTF_HWHEEL positive = tilted right.
            if dy != 0:
                ticks = scroll_pixels_to_ticks(dy)
                events.append(self._mouse_input(MOUSEEVENTF_WHEEL, data=(-ticks if dy > 0 else ticks) * WHEEL_DELTA))
            if dx != 0:
                ticks = scroll_pixels_to_ticks(dx)
                events.append(self._mouse_input(MOUSEEVENTF_HWHEEL, data=(ticks if dx > 0 else -ticks) * WHEEL_DELTA))
            if events:
                self._refuse_if_aborted()
                self._send_inputs(events)
            return

        if verb == "type":
            _guard_uipi(None, None)
            text = str(cmd.args.get("text", ""))
            events = self._unicode_inputs(text)
            # Chunk into batches of 64 events so large text pastes never overflow UIPI input queue
            for idx in range(0, len(events), 64):
                self._refuse_if_aborted()
                self._send_inputs(events[idx : idx + 64])
                if idx + 64 < len(events):
                    time.sleep(0.008)
            return

        if verb in ("press", "hotkey"):
            _guard_uipi(None, None)
            raw_keys = [str(k).strip() for k in cmd.args.get("keys", []) if str(k).strip()]
            if not raw_keys:
                return
            in_combo = len(raw_keys) >= 2
            vks: list[int] = []
            for k in raw_keys:
                vk = resolve_windows_vk(k, in_combo=in_combo)
                if vk is not None:
                    vks.append(vk)
            if not vks and len(raw_keys) == 1:
                self._send_inputs(self._unicode_inputs(raw_keys[0]))
                return
            pressed: list[int] = []
            try:
                for vk in vks:
                    # Refusing here leaves the `finally` to release whatever is already down, so
                    # an interrupted combo can never strand a modifier key.
                    self._refuse_if_aborted()
                    self._send_inputs([self._vk_input(vk, up=False)])
                    pressed.append(vk)
                    time.sleep(0.006)
            finally:
                for vk in reversed(pressed):
                    self._send_inputs([self._vk_input(vk, up=True)])
            return

    async def _open_app(self, raw_name: str) -> None:
        cleaned = raw_name.strip().strip('"').strip("'")
        if not cleaned:
            return
        if any(ch in cleaned for ch in "&|<>^;`\r\n\x00"):
            raise ValueError(f"Unsafe Windows application name: {raw_name!r}")
        mapped = WINDOWS_APP_ALIASES.get(cleaned.lower(), WINDOWS_APP_ALIASES.get(cleaned, cleaned))
        if any(ch in mapped for ch in "&|<>^;`\r\n\x00"):
            raise ValueError(f"Unsafe Windows application target: {mapped!r}")
        # Direct URI scheme (e.g. `ms-settings:` or `ms-settings:privacy-microphone`, excluding `C:\...` drive paths)
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", mapped) and not re.match(r"^[a-zA-Z]:[\\/]", mapped):
            os.startfile(mapped)  # type: ignore[attr-defined]
            if self.app_open_wait_ms > 0:
                await asyncio.sleep(self.app_open_wait_ms / 1000.0)
            return

        target: str | None = shutil.which(mapped)
        if not target and not mapped.lower().endswith(".exe"):
            target = shutil.which(mapped + ".exe")
        if not target:
            target = _find_windows_shortcut(mapped) or _find_windows_shortcut(cleaned)

        launch_target = target or mapped
        if hasattr(os, "startfile"):
            os.startfile(launch_target)  # type: ignore[attr-defined]
        else:
            raise RuntimeError(f"Failed to open Windows application {raw_name!r}: os.startfile unavailable")
        if self.app_open_wait_ms > 0:
            await asyncio.sleep(self.app_open_wait_ms / 1000.0)

    async def _open_url(self, raw_url: str) -> None:
        url = raw_url.strip()
        if not url:
            return
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
            url = "https://" + url
        if hasattr(os, "startfile"):
            os.startfile(url)  # type: ignore[attr-defined]
        else:
            webbrowser.open(url)
        if self.app_open_wait_ms > 0:
            await asyncio.sleep(self.app_open_wait_ms / 1000.0)

    def probe_element(self, cmd: ActionCommand, frame: ScreenFrame | None) -> ElementInfo | None:
        """Safety-gate hook: what is this action about to hit? Read-only, never injects input.

        Pointer verbs are probed at the physical point the click would land on - after the same
        snap the click itself uses, so the gate can never approve one control while the click
        lands on another. `type` is probed against whatever owns keyboard focus. Returns `None`
        whenever UIA cannot answer so the gate degrades to its command-only rules instead of
        blocking.
        """
        # Whatever a previous probe resolved must never be read as this command's resolution.
        self._forget_resolved_pointer()
        if sys.platform != "win32" or self.dry_run:
            return None
        verb = cmd.verb.lower()
        args = cmd.args or {}
        if verb == "type":
            return probe_focused_element()
        if verb in ("click", "double_click", "right_click", "mouse_down"):
            raw_x, raw_y = args.get("x"), args.get("y")
        elif verb == "drag":
            raw_x, raw_y = args.get("x1"), args.get("y1")
        else:
            return None
        if raw_x is None or raw_y is None:
            return None
        try:
            enable_windows_dpi_awareness()
            bounds = get_windows_primary_bounds()
            px, py = map_windows_coords(
                raw_x,
                raw_y,
                frame=frame,
                primary_bounds=bounds,
                coord_space=self.coord_space,
            )
        except Exception:
            return None
        if verb in ("click", "double_click", "right_click"):
            px, py, _ = self._resolved_click_point(verb, px, py, bounds=bounds, frame=frame)
        return probe_physical_point(px, py)

    def probe_drop_element(self, cmd: ActionCommand, frame: ScreenFrame | None) -> ElementInfo | None:
        """Safety-gate hook: what would this drag drop onto? Read-only, never injects input.

        A drag's consequence is where it ends, not where it starts, so the gate has to ask about
        both ends. A drag is never snapped, so this deliberately leaves the click resolution cache
        alone.
        """
        if sys.platform != "win32" or self.dry_run:
            return None
        if cmd.verb.lower() != "drag":
            return None
        args = cmd.args or {}
        raw_x, raw_y = args.get("x2"), args.get("y2")
        if raw_x is None or raw_y is None:
            return None
        try:
            enable_windows_dpi_awareness()
            bounds = get_windows_primary_bounds()
            px, py = map_windows_coords(
                raw_x,
                raw_y,
                frame=frame,
                primary_bounds=bounds,
                coord_space=self.coord_space,
            )
        except Exception:
            return None
        return probe_physical_point(px, py)

    async def execute(self, cmd: ActionCommand, frame: ScreenFrame | None) -> ActionResult:
        t0 = time.perf_counter()
        verb = cmd.verb.lower()
        if verb in ("noop", "done", "say", "escalate", "pen", "marker", "label", "caption", "clear"):
            return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0)
        if sys.platform != "win32":
            return ActionResult(
                command=cmd,
                ok=False,
                error="WindowsExecutor only runs on Windows",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                simulated=False,
            )
        if self.dry_run:
            # A dry run must never touch the desktop. Everything below either injects input or
            # launches something (`open_app` / `open_url`), so nothing below may run.
            return ActionResult(
                command=cmd,
                ok=True,
                simulated=True,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
        try:
            if verb == "wait":
                ms = max(0, min(2_000, int(cmd.args.get("ms", 200))))
                await asyncio.sleep(ms / 1000.0)
                return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0)
            if verb == "open_app":
                await self._open_app(str(cmd.args.get("text", "")))
                return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0)
            if verb == "open_url":
                await self._open_url(str(cmd.args.get("text", "")))
                return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0)
            info = await asyncio.to_thread(self._exec_win32_sync, cmd, frame)
            extra: dict[str, Any] = {}
            if isinstance(info, dict):
                cp = info.get("click_point")
                if cp is not None:
                    extra["click_point"] = (int(cp[0]), int(cp[1]))
                if "verified" in info:
                    extra["verified"] = info.get("verified")
            return ActionResult(
                command=cmd,
                ok=True,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                **extra,
            )
        except Exception as exc:
            return ActionResult(
                command=cmd,
                ok=False,
                error=str(exc),
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )
