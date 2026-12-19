"""Cross-platform native system tray / menu bar icon & global hotkey quick capture.

- Windows (`win32`): pure Win32 `ctypes` (`Shell_NotifyIconW` + `RegisterHotKey` message pump).
- macOS (`darwin`): main-thread `AppKit.NSStatusBar` template icon + Carbon HIToolbox
  `RegisterEventHotKey` (zero TCC Accessibility prompt; graceful fallback if unavailable).
"""

from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
import threading
import time
import weakref
import zlib
from pathlib import Path
from typing import Any, Callable

# Win32 constants (also imported by cross-platform unit tests)
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_HOTKEY = 0x0312
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 0x0004
WM_WTSSESSION_CHANGE = 0x02B1
WTS_SESSION_LOCK = 0x0007
NOTIFY_FOR_THIS_SESSION = 0
WM_APP = 0x8000

WM_TRAYICON = WM_APP + 1
WM_APP_UPDATE_HOTKEY = WM_APP + 2
WM_APP_STOP = WM_APP + 3
WM_APP_ENSURE_ICON = WM_APP + 4

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
IDI_APPLICATION = 32512

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
TPM_LEFTALIGN = 0x0000
TPM_BOTTOMALIGN = 0x0020
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

# macOS Carbon HIToolbox modifier constants (Events.h)
CARBON_CMD_KEY = 0x0100
CARBON_SHIFT_KEY = 0x0200
CARBON_OPTION_KEY = 0x0800
CARBON_CONTROL_KEY = 0x1000

HOTKEY_ID = 1

MENU_SHOW = 1001
MENU_QUICK_CAPTURE = 1002
MENU_LOCK = 1003
MENU_QUIT = 1004
MENU_HIDE = 1005

_MODIFIER_MAP: dict[str, int] = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "opt": MOD_ALT,
    "option": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "cmd": MOD_WIN,
    "command": MOD_WIN,
    "super": MOD_WIN,
    "meta": MOD_WIN,
}

_SPECIAL_VK_MAP: dict[str, int] = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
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
}

# macOS Carbon ANSI Virtual Keycodes (`kVK_*` from HIToolbox/Events.h)
_CARBON_MODIFIER_MAP: dict[str, int] = {
    "ctrl": CARBON_CONTROL_KEY,
    "control": CARBON_CONTROL_KEY,
    "alt": CARBON_OPTION_KEY,
    "opt": CARBON_OPTION_KEY,
    "option": CARBON_OPTION_KEY,
    "shift": CARBON_SHIFT_KEY,
    "cmd": CARBON_CMD_KEY,
    "command": CARBON_CMD_KEY,
    "win": CARBON_CMD_KEY,
    "super": CARBON_CMD_KEY,
    "meta": CARBON_CMD_KEY,
}

_CARBON_KEYCODE_MAP: dict[str, int] = {
    "a": 0x00,
    "s": 0x01,
    "d": 0x02,
    "f": 0x03,
    "h": 0x04,
    "g": 0x05,
    "z": 0x06,
    "x": 0x07,
    "c": 0x08,
    "v": 0x09,
    "b": 0x0B,
    "q": 0x0C,
    "w": 0x0D,
    "e": 0x0E,
    "r": 0x0F,
    "y": 0x10,
    "t": 0x11,
    "1": 0x12,
    "2": 0x13,
    "3": 0x14,
    "4": 0x15,
    "6": 0x16,
    "5": 0x17,
    "9": 0x19,
    "7": 0x1A,
    "8": 0x1C,
    "0": 0x1D,
    "o": 0x1F,
    "u": 0x20,
    "i": 0x22,
    "p": 0x23,
    "l": 0x25,
    "j": 0x26,
    "k": 0x28,
    "n": 0x2D,
    "m": 0x2E,
    "return": 0x24,
    "enter": 0x24,
    "tab": 0x30,
    "space": 0x31,
    "delete": 0x33,
    "del": 0x75,
    "esc": 0x35,
    "escape": 0x35,
    "home": 0x73,
    "pageup": 0x74,
    "end": 0x77,
    "pagedown": 0x79,
    "left": 0x7B,
    "right": 0x7C,
    "down": 0x7D,
    "up": 0x7E,
    "f1": 0x7A,
    "f2": 0x78,
    "f3": 0x63,
    "f4": 0x76,
    "f5": 0x60,
    "f6": 0x61,
    "f7": 0x62,
    "f8": 0x64,
    "f9": 0x65,
    "f10": 0x6D,
    "f11": 0x67,
    "f12": 0x6F,
}


def parse_hotkey(hotkey_str: str) -> tuple[int, int]:
    """Parse hotkey string like 'Ctrl+Alt+N' or 'Ctrl+Shift+Space' into Win32 `(modifiers, vk)`."""
    if not isinstance(hotkey_str, str) or not hotkey_str.strip():
        raise ValueError("快捷键不能为空")

    parts = [p.strip() for p in hotkey_str.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError("快捷键至少需要一个修饰键和主按键")

    modifiers = 0
    vk = 0
    for part in parts:
        low = part.lower()
        if low in _MODIFIER_MAP:
            modifiers |= _MODIFIER_MAP[low]
        elif low in _SPECIAL_VK_MAP:
            if vk:
                raise ValueError(f"快捷键包含多个主按键：{hotkey_str}")
            vk = _SPECIAL_VK_MAP[low]
        elif len(part) == 1 and part.isascii() and part.isalnum():
            if vk:
                raise ValueError(f"快捷键包含多个主按键：{hotkey_str}")
            vk = ord(part.upper())
        else:
            raise ValueError(f"不支持的快捷键：{hotkey_str}")

    if not modifiers or not vk:
        raise ValueError(f"无效的快捷键格式：{hotkey_str}")
    return modifiers | MOD_NOREPEAT, vk


def parse_macos_carbon_hotkey(hotkey_str: str) -> tuple[int, int]:
    """Parse hotkey string into macOS Carbon `(modifiers, virtual_keycode)`."""
    if not isinstance(hotkey_str, str) or not hotkey_str.strip():
        raise ValueError("快捷键不能为空")

    parts = [p.strip() for p in hotkey_str.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError("快捷键至少需要一个修饰键和主按键")

    modifiers = 0
    keycode: int | None = None
    for part in parts:
        low = part.lower()
        if low in _CARBON_MODIFIER_MAP:
            modifiers |= _CARBON_MODIFIER_MAP[low]
        elif low in _CARBON_KEYCODE_MAP:
            if keycode is not None:
                raise ValueError(f"快捷键包含多个主按键：{hotkey_str}")
            keycode = _CARBON_KEYCODE_MAP[low]
        else:
            raise ValueError(f"不支持的快捷键：{hotkey_str}")

    if not modifiers or keycode is None:
        raise ValueError(f"无效的快捷键格式：{hotkey_str}")
    return modifiers, keycode


def make_template_tray_png(size: int = 36) -> bytes:
    """Generate a crisp monochrome RGBA PNG template icon with the RunNote monogram (zero deps)."""
    s = max(16, int(size))
    sc = s / 108.0
    lx, rx = 43.0 * sc, 65.0 * sc
    ty, by = 24.0 * sc, 84.0 * sc
    hx0, hx1, hy = 24.0 * sc, 84.0 * sc, 54.0 * sc
    half_w = max(1.2, 4.2 * sc)

    def _dist_seg(px: float, py: float, x0: float, y0: float, x1: float, y1: float) -> float:
        vx, vy = x1 - x0, y1 - y0
        l2 = vx * vx + vy * vy
        t = max(0.0, min(1.0, ((px - x0) * vx + (py - y0) * vy) / l2)) if l2 > 0 else 0.0
        return ((px - (x0 + t * vx)) ** 2 + (py - (y0 + t * vy)) ** 2) ** 0.5

    def _sample_q(p0, p1, p2, n=16):
        pts = []
        for i in range(n + 1):
            t = i / n
            mt = 1.0 - t
            pts.append((mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0], mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1]))
        return [(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) for i in range(n)]

    segs = [
        (lx, ty, lx, by),
        (rx, ty, rx, by),
        (hx0, hy, hx1, hy),
        *_sample_q((rx, ty), (75.0 * sc, 37.5 * sc), (hx1, hy)),
        *_sample_q((hx0, hy), (33.0 * sc, 70.5 * sc), (lx, by)),
    ]

    rows = bytearray()
    for y in range(s):
        rows.append(0)
        for x in range(s):
            d = min(_dist_seg(x + 0.5, y + 0.5, x0, y0, x1, y1) for x0, y0, x1, y1 in segs)
            cov = max(0.0, min(1.0, half_w + 0.6 - d))
            rows.extend((0, 0, 0, int(cov * 240)))

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", s, s, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + _chunk(b"IEND", b"")
    )


if sys.platform == "win32":
    import ctypes.wintypes as wt

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.UINT),
            ("style", wt.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wt.HINSTANCE),
            ("hIcon", wt.HICON),
            ("hCursor", wt.HANDLE),
            ("hbrBackground", wt.HANDLE),
            ("lpszMenuName", wt.LPCWSTR),
            ("lpszClassName", wt.LPCWSTR),
            ("hIconSm", wt.HICON),
        ]

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wt.DWORD),
            ("Data2", wt.WORD),
            ("Data3", wt.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("hWnd", wt.HWND),
            ("uID", wt.UINT),
            ("uFlags", wt.UINT),
            ("uCallbackMessage", wt.UINT),
            ("hIcon", wt.HICON),
            ("szTip", wt.WCHAR * 128),
            ("dwState", wt.DWORD),
            ("dwStateMask", wt.DWORD),
            ("szInfo", wt.WCHAR * 256),
            ("uVersion", wt.UINT),
            ("szInfoTitle", wt.WCHAR * 64),
            ("dwInfoFlags", wt.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", wt.HICON),
        ]

    _user32 = ctypes.windll.user32
    _shell32 = ctypes.windll.shell32
    _kernel32 = ctypes.windll.kernel32

    _kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wt.HMODULE

    _user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    _user32.DefWindowProcW.restype = LRESULT

    _user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    _user32.RegisterClassExW.restype = wt.ATOM

    _user32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
    _user32.UnregisterClassW.restype = wt.BOOL

    _user32.CreateWindowExW.argtypes = [
        wt.DWORD,
        wt.LPCWSTR,
        wt.LPCWSTR,
        wt.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wt.HWND,
        wt.HMENU,
        wt.HINSTANCE,
        wt.LPVOID,
    ]
    _user32.CreateWindowExW.restype = wt.HWND

    _user32.DestroyWindow.argtypes = [wt.HWND]
    _user32.DestroyWindow.restype = wt.BOOL

    _user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    _user32.PostMessageW.restype = wt.BOOL

    _user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    _user32.GetMessageW.restype = ctypes.c_int

    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    _user32.TranslateMessage.restype = wt.BOOL

    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    _user32.DispatchMessageW.restype = LRESULT

    _user32.PostQuitMessage.argtypes = [ctypes.c_int]
    _user32.PostQuitMessage.restype = None

    _user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
    _user32.RegisterWindowMessageW.restype = wt.UINT

    _user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
    _user32.RegisterHotKey.restype = wt.BOOL

    _user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
    _user32.UnregisterHotKey.restype = wt.BOOL

    _user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
    _user32.LoadImageW.restype = wt.HANDLE

    _user32.LoadIconW.argtypes = [wt.HINSTANCE, wt.LPCWSTR]
    _user32.LoadIconW.restype = wt.HICON

    _user32.DestroyIcon.argtypes = [wt.HICON]
    _user32.DestroyIcon.restype = wt.BOOL

    _user32.CreatePopupMenu.argtypes = []
    _user32.CreatePopupMenu.restype = wt.HMENU

    _user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
    _user32.AppendMenuW.restype = wt.BOOL

    _user32.TrackPopupMenu.argtypes = [
        wt.HMENU,
        wt.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wt.HWND,
        wt.LPVOID,
    ]
    _user32.TrackPopupMenu.restype = wt.BOOL

    _user32.DestroyMenu.argtypes = [wt.HMENU]
    _user32.DestroyMenu.restype = wt.BOOL

    _user32.SetForegroundWindow.argtypes = [wt.HWND]
    _user32.SetForegroundWindow.restype = wt.BOOL

    _user32.AllowSetForegroundWindow.argtypes = [wt.DWORD]
    _user32.AllowSetForegroundWindow.restype = wt.BOOL

    try:
        _user32.ChangeWindowMessageFilterEx.argtypes = [wt.HWND, wt.UINT, wt.DWORD, wt.LPVOID]
        _user32.ChangeWindowMessageFilterEx.restype = wt.BOOL
    except Exception:
        pass

    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    _user32.GetCursorPos.restype = wt.BOOL

    _shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    _shell32.Shell_NotifyIconW.restype = wt.BOOL

    try:
        _wtsapi32: Any = ctypes.WinDLL("wtsapi32", use_last_error=True)
        _wtsapi32.WTSRegisterSessionNotification.argtypes = [wt.HWND, wt.DWORD]
        _wtsapi32.WTSRegisterSessionNotification.restype = wt.BOOL
        _wtsapi32.WTSUnRegisterSessionNotification.argtypes = [wt.HWND]
        _wtsapi32.WTSUnRegisterSessionNotification.restype = wt.BOOL
    except Exception:
        _wtsapi32 = None
else:
    _wtsapi32 = None


# Cached PyObjC menu action target class & Carbon bindings for macOS
_MACOS_MENU_TARGET_CLS: Any = None
_CARBON_LIB: Any = None
_CARBON_INIT_DONE = False


class _CarbonEventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _CarbonEventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_CARBON_HANDLER_UPP = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
_K_EVENT_CLASS_KEYBOARD = 0x6B657962  # 'keyb'
_K_EVENT_HOTKEY_PRESSED = 5
_HOTKEY_SIGNATURE = 0x524E4854  # 'RNHT'


def _get_carbon_lib() -> Any | None:
    global _CARBON_LIB, _CARBON_INIT_DONE
    if sys.platform != "darwin":
        return None
    if _CARBON_INIT_DONE:
        return _CARBON_LIB
    _CARBON_INIT_DONE = True
    try:
        lib = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")
        lib.GetApplicationEventTarget.argtypes = []
        lib.GetApplicationEventTarget.restype = ctypes.c_void_p

        lib.InstallEventHandler.argtypes = [
            ctypes.c_void_p,
            _CARBON_HANDLER_UPP,
            ctypes.c_uint32,
            ctypes.POINTER(_CarbonEventTypeSpec),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.InstallEventHandler.restype = ctypes.c_int32

        lib.RemoveEventHandler.argtypes = [ctypes.c_void_p]
        lib.RemoveEventHandler.restype = ctypes.c_int32

        lib.RegisterEventHotKey.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            _CarbonEventHotKeyID,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.RegisterEventHotKey.restype = ctypes.c_int32

        lib.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
        lib.UnregisterEventHotKey.restype = ctypes.c_int32
        _CARBON_LIB = lib
    except Exception:
        _CARBON_LIB = None
    return _CARBON_LIB


def _get_macos_menu_target_cls() -> Any | None:
    global _MACOS_MENU_TARGET_CLS
    if sys.platform != "darwin":
        return None
    if _MACOS_MENU_TARGET_CLS is not None:
        return _MACOS_MENU_TARGET_CLS
    try:
        import Foundation  # type: ignore[import-not-found]
        import objc  # type: ignore[import-not-found]

        class RunNoteMacTrayMenuTarget(Foundation.NSObject):  # type: ignore[misc]
            def initWithTray_(self, tray_obj):
                self = objc.super(RunNoteMacTrayMenuTarget, self).init()
                if self is None:
                    return None
                self._tray_ref = weakref.ref(tray_obj) if tray_obj is not None else None
                return self

            def _get_tray(self):
                ref = getattr(self, "_tray_ref", None)
                return ref() if ref is not None else None

            @objc.IBAction
            def onShow_(self, sender):
                tray = self._get_tray()
                if tray is not None:
                    tray._dispatch_callback(tray._on_show)

            @objc.IBAction
            def onHide_(self, sender):
                tray = self._get_tray()
                if tray is not None:
                    tray._dispatch_callback(tray._on_hide)

            @objc.IBAction
            def onQuickCapture_(self, sender):
                tray = self._get_tray()
                if tray is not None:
                    tray._dispatch_callback(tray._on_quick_capture)

            @objc.IBAction
            def onLock_(self, sender):
                tray = self._get_tray()
                if tray is not None:
                    tray._dispatch_callback(tray._on_lock)

            @objc.IBAction
            def onQuit_(self, sender):
                tray = self._get_tray()
                if tray is not None:
                    tray._dispatch_callback(tray._on_quit)

        _MACOS_MENU_TARGET_CLS = RunNoteMacTrayMenuTarget
    except Exception:
        _MACOS_MENU_TARGET_CLS = None
    return _MACOS_MENU_TARGET_CLS


class RunNoteTray:
    """Native system tray / menu bar icon and global hotkey manager."""

    def __init__(
        self,
        icon_path: str | Path | None = None,
        on_show: Callable[[], None] | None = None,
        on_quick_capture: Callable[[], None] | None = None,
        on_lock: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
        hotkey: str = "Ctrl+Alt+N",
        auto_start: bool = True,
        *,
        on_hide: Callable[[], None] | None = None,
        on_session_lock: Callable[[], None] | None = None,
        instance_id: str = "",
        _notify_override: Callable[[str, str], Any] | None = None,
    ) -> None:
        self._icon_path = Path(icon_path) if icon_path else None
        self._on_show = on_show
        self._on_hide = on_hide
        self._on_quick_capture = on_quick_capture
        self._on_lock = on_lock
        self._on_quit = on_quit
        self._on_session_lock = on_session_lock
        self._instance_id = str(instance_id or "").strip()
        self._show_existing_msg = 0
        self._notify_override = _notify_override
        self._hotkey = hotkey or "Ctrl+Alt+N"

        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self._running = False
        self._starting = False
        self._stopping = False

        # Win32 state
        self._hwnd: int | None = None
        self._hicon: int | None = None
        self._owns_hicon = False
        self._tray_added = False
        self._hotkey_registered = False
        self._wts_registered = False
        self._taskbar_created_msg = 0
        self._class_name = f"RunNoteTrayWnd_{id(self)}_{int(time.time() * 1000)}"
        self._wndproc_ref: Any = None

        # macOS AppKit / Carbon state (kept alive by strong references)
        self._mac_status_item: Any = None
        self._mac_menu: Any = None
        self._mac_target: Any = None
        self._carbon_handler_upp: Any = None
        self._carbon_handler_ref: ctypes.c_void_p | None = None
        self._carbon_hotkey_ref: ctypes.c_void_p | None = None

        # Pending hotkey update synchronization (Win32)
        self._hotkey_update_lock = threading.Lock()
        self._pending_hotkey: str | None = None
        self._pending_hotkey_event: threading.Event | None = None
        self._pending_hotkey_result: dict[str, Any] = {"ok": False}

        if auto_start and sys.platform in ("win32", "darwin"):
            self.start()

    @property
    def is_running(self) -> bool:
        if sys.platform == "darwin":
            return self._running
        return self._running and self._thread is not None and self._thread.is_alive()

    @property
    def hotkey(self) -> str:
        return self._hotkey

    @property
    def hotkey_registered(self) -> bool:
        return self._hotkey_registered

    def start(self) -> bool:
        """Start tray / menu bar item and register global hotkey (idempotent)."""
        if sys.platform == "darwin":
            return self._start_darwin()
        if sys.platform != "win32":
            return False
        with self._lock:
            if self.is_running:
                return True
            self._stopping = False
            self._ready_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="RunNoteTrayThread", daemon=True)
            self._thread.start()
        self._ready_event.wait(timeout=3.0)
        return self._running

    def _dispatch_callback(self, cb: Callable[[], None] | None) -> None:
        if cb is None:
            return

        def _invoke() -> None:
            try:
                cb()
            except Exception:
                pass

        threading.Thread(target=_invoke, name="RunNoteTrayAction", daemon=True).start()

    # ---- macOS AppKit NSStatusBar & Carbon RegisterEventHotKey ----

    def _register_carbon_hotkey_on_main(self, hotkey_str: str) -> dict[str, Any]:
        try:
            mods, keycode = parse_macos_carbon_hotkey(hotkey_str)
        except ValueError as exc:
            return {"ok": False, "hotkey": self._hotkey, "error": str(exc)}

        carbon = _get_carbon_lib()
        if carbon is None:
            self._hotkey = hotkey_str
            self._hotkey_registered = False
            return {"ok": True, "hotkey": self._hotkey}

        try:
            target = carbon.GetApplicationEventTarget()
            if not target:
                self._hotkey = hotkey_str
                self._hotkey_registered = False
                return {"ok": True, "hotkey": self._hotkey}

            if self._carbon_handler_ref is None:

                def _on_carbon_event(_next_handler, _event_ref, _user_data) -> int:
                    self._dispatch_callback(self._on_quick_capture)
                    return 0

                self._carbon_handler_upp = _CARBON_HANDLER_UPP(_on_carbon_event)
                spec = _CarbonEventTypeSpec(_K_EVENT_CLASS_KEYBOARD, _K_EVENT_HOTKEY_PRESSED)
                handler_out = ctypes.c_void_p()
                status = carbon.InstallEventHandler(
                    target,
                    self._carbon_handler_upp,
                    1,
                    ctypes.byref(spec),
                    None,
                    ctypes.byref(handler_out),
                )
                if status == 0 and handler_out.value:
                    self._carbon_handler_ref = handler_out

            old_ref = self._carbon_hotkey_ref
            if old_ref is not None and old_ref.value:
                try:
                    carbon.UnregisterEventHotKey(old_ref)
                except Exception:
                    pass
                self._carbon_hotkey_ref = None
                self._hotkey_registered = False

            hk_id = _CarbonEventHotKeyID(_HOTKEY_SIGNATURE, HOTKEY_ID)
            hk_out = ctypes.c_void_p()
            rc = carbon.RegisterEventHotKey(
                ctypes.c_uint32(keycode),
                ctypes.c_uint32(mods),
                hk_id,
                target,
                0,
                ctypes.byref(hk_out),
            )
            if rc == 0 and hk_out.value:
                self._carbon_hotkey_ref = hk_out
                self._hotkey = hotkey_str
                self._hotkey_registered = True
                return {"ok": True, "hotkey": self._hotkey}

            # Attempt to restore previous hotkey if new registration conflicted
            if hotkey_str != self._hotkey:
                try:
                    prev_mods, prev_kc = parse_macos_carbon_hotkey(self._hotkey)
                    restore_out = ctypes.c_void_p()
                    if (
                        carbon.RegisterEventHotKey(
                            ctypes.c_uint32(prev_kc),
                            ctypes.c_uint32(prev_mods),
                            hk_id,
                            target,
                            0,
                            ctypes.byref(restore_out),
                        )
                        == 0
                        and restore_out.value
                    ):
                        self._carbon_hotkey_ref = restore_out
                        self._hotkey_registered = True
                except Exception:
                    pass
            return {"ok": False, "hotkey": self._hotkey, "error": "快捷键已被占用"}
        except Exception:
            self._hotkey = hotkey_str
            self._hotkey_registered = False
            return {"ok": True, "hotkey": self._hotkey}

    def _start_darwin(self) -> bool:
        with self._lock:
            if self._running:
                return True
            if self._starting:
                return False
            self._starting = True
            self._stopping = False

        from .mac_window import call_on_main_thread

        done = threading.Event()

        def _setup() -> None:
            try:
                with self._lock:
                    if self._stopping:
                        return
                import AppKit  # type: ignore[import-not-found]
                import Foundation  # type: ignore[import-not-found]

                target_cls = _get_macos_menu_target_cls()
                status_bar = AppKit.NSStatusBar.systemStatusBar()
                item = status_bar.statusItemWithLength_(-1.0)  # NSVariableStatusItemLength
                btn = item.button() if hasattr(item, "button") else None
                if btn is not None:
                    png_bytes: bytes | None = None
                    if (
                        self._icon_path is not None
                        and self._icon_path.suffix.lower() == ".png"
                        and self._icon_path.is_file()
                    ):
                        try:
                            raw_icon = self._icon_path.read_bytes()
                            if raw_icon.startswith(b"\x89PNG\r\n\x1a\n"):
                                png_bytes = raw_icon
                        except OSError:
                            png_bytes = None
                    if png_bytes is None:
                        png_bytes = make_template_tray_png(36)
                    ns_data = Foundation.NSData.dataWithBytes_length_(png_bytes, len(png_bytes))
                    ns_img = AppKit.NSImage.alloc().initWithData_(ns_data)
                    if ns_img is not None:
                        ns_img.setSize_((18.0, 18.0))
                        ns_img.setTemplate_(True)
                        btn.setImage_(ns_img)
                    else:
                        btn.setTitle_("润")
                    btn.setToolTip_("润记")

                if target_cls is not None:
                    target = target_cls.alloc().initWithTray_(self)
                    menu = AppKit.NSMenu.alloc().initWithTitle_("润记")
                    mac_items: list[tuple[str | None, str | None]] = [("打开润记", "onShow:")]
                    if self._on_hide is not None:
                        mac_items.append(("隐藏窗口", "onHide:"))
                    mac_items.extend(
                        [
                            ("速记", "onQuickCapture:"),
                            ("锁屏", "onLock:"),
                            (None, None),
                            ("退出", "onQuit:"),
                        ]
                    )
                    for title, action in mac_items:
                        if title is None:
                            menu.addItem_(AppKit.NSMenuItem.separatorItem())
                        else:
                            mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, "")
                            mi.setTarget_(target)
                            menu.addItem_(mi)
                    item.setMenu_(menu)
                    self._mac_target = target
                    self._mac_menu = menu

                self._mac_status_item = item
                if self._hotkey:
                    self._register_carbon_hotkey_on_main(self._hotkey)
                self._running = True
            except Exception:
                # Safe degradation in headless CI or non-GUI Python invocations
                self._running = False
            finally:
                with self._lock:
                    self._starting = False
                done.set()

        call_on_main_thread(_setup)
        done.wait(timeout=2.0)
        return self._running

    def _stop_darwin(self) -> None:
        from .mac_window import call_on_main_thread

        done = threading.Event()

        def _teardown() -> None:
            try:
                carbon = _get_carbon_lib()
                if carbon is not None:
                    if self._carbon_hotkey_ref is not None and self._carbon_hotkey_ref.value:
                        try:
                            carbon.UnregisterEventHotKey(self._carbon_hotkey_ref)
                        except Exception:
                            pass
                    if self._carbon_handler_ref is not None and self._carbon_handler_ref.value:
                        try:
                            carbon.RemoveEventHandler(self._carbon_handler_ref)
                        except Exception:
                            pass
                self._carbon_hotkey_ref = None
                self._carbon_handler_ref = None
                self._carbon_handler_upp = None
                self._hotkey_registered = False

                if self._mac_menu is not None:
                    try:
                        for idx in range(self._mac_menu.numberOfItems()):
                            mi = self._mac_menu.itemAtIndex_(idx)
                            if mi is not None and hasattr(mi, "setTarget_"):
                                mi.setTarget_(None)
                    except Exception:
                        pass

                if self._mac_status_item is not None:
                    try:
                        if hasattr(self._mac_status_item, "setMenu_"):
                            self._mac_status_item.setMenu_(None)
                    except Exception:
                        pass
                    try:
                        import AppKit  # type: ignore[import-not-found]

                        AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(self._mac_status_item)
                    except Exception:
                        pass
                self._mac_status_item = None
                self._mac_menu = None
                self._mac_target = None
            finally:
                with self._lock:
                    self._running = False
                    self._starting = False
                    self._stopping = False
                done.set()

        call_on_main_thread(_teardown)
        done.wait(timeout=2.0)

    # ---- Windows Win32 Shell_NotifyIconW & RegisterHotKey ----

    def _load_icon(self) -> tuple[int, bool]:
        if self._icon_path and self._icon_path.is_file():
            cx_sm = cy_sm = 0
            try:
                cx_sm = max(16, int(_user32.GetSystemMetrics(49)))
                cy_sm = max(16, int(_user32.GetSystemMetrics(50)))
            except Exception:
                cx_sm = cy_sm = 0
            if cx_sm > 0 and cy_sm > 0:
                hicon = _user32.LoadImageW(
                    None,
                    str(self._icon_path),
                    IMAGE_ICON,
                    cx_sm,
                    cy_sm,
                    LR_LOADFROMFILE,
                )
                if hicon:
                    return int(hicon), True
            hicon = _user32.LoadImageW(
                None,
                str(self._icon_path),
                IMAGE_ICON,
                0,
                0,
                LR_LOADFROMFILE | LR_DEFAULTSIZE,
            )
            if hicon:
                return int(hicon), True
        fallback = _user32.LoadIconW(None, ctypes.cast(ctypes.c_void_p(IDI_APPLICATION), wt.LPCWSTR))
        return int(fallback or 0), False

    def _make_nid(self, hwnd: int) -> Any:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self._hicon or 0
        nid.szTip = "润记"
        return nid

    def _add_tray_icon(self, hwnd: int) -> bool:
        nid = self._make_nid(hwnd)
        ok = bool(_shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        if not ok:
            ok = bool(_shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))
        if ok:
            self._tray_added = True
        return ok

    def _remove_tray_icon(self, hwnd: int) -> None:
        if not self._tray_added or not hwnd:
            return
        try:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        except Exception:
            pass
        finally:
            self._tray_added = False

    def _apply_hotkey_on_thread(self, hwnd: int, hotkey_str: str) -> dict[str, Any]:
        try:
            mods, vk = parse_hotkey(hotkey_str)
        except ValueError as exc:
            return {"ok": False, "hotkey": self._hotkey, "error": str(exc)}

        if self._hotkey_registered and hwnd:
            try:
                _user32.UnregisterHotKey(hwnd, HOTKEY_ID)
            except Exception:
                pass
            self._hotkey_registered = False

        if not hwnd:
            return {"ok": False, "hotkey": self._hotkey, "error": "托盘未启动"}

        ok = bool(_user32.RegisterHotKey(hwnd, HOTKEY_ID, mods, vk))
        if ok:
            self._hotkey = hotkey_str
            self._hotkey_registered = True
            return {"ok": True, "hotkey": self._hotkey}

        try:
            old_mods, old_vk = parse_hotkey(self._hotkey)
            if _user32.RegisterHotKey(hwnd, HOTKEY_ID, old_mods, old_vk):
                self._hotkey_registered = True
        except Exception:
            pass
        return {"ok": False, "hotkey": self._hotkey, "error": "快捷键已被占用"}

    def _show_context_menu(self, hwnd: int) -> None:
        hmenu = _user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            _user32.AppendMenuW(hmenu, MF_STRING, MENU_SHOW, "打开润记")
            if self._on_hide is not None:
                _user32.AppendMenuW(hmenu, MF_STRING, MENU_HIDE, "最小化到托盘")
            _user32.AppendMenuW(hmenu, MF_STRING, MENU_QUICK_CAPTURE, "速记")
            _user32.AppendMenuW(hmenu, MF_STRING, MENU_LOCK, "锁屏")
            _user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            _user32.AppendMenuW(hmenu, MF_STRING, MENU_QUIT, "退出")

            pt = wt.POINT()
            _user32.GetCursorPos(ctypes.byref(pt))
            _user32.SetForegroundWindow(hwnd)
            cmd = _user32.TrackPopupMenu(
                hmenu,
                TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD,
                pt.x,
                pt.y,
                0,
                hwnd,
                None,
            )
            _user32.PostMessageW(hwnd, 0, 0, 0)
            if cmd == MENU_SHOW:
                try:
                    _user32.AllowSetForegroundWindow(os.getpid())
                except Exception:
                    pass
                self._dispatch_callback(self._on_show)
            elif cmd == MENU_HIDE:
                self._dispatch_callback(self._on_hide)
            elif cmd == MENU_QUICK_CAPTURE:
                self._dispatch_callback(self._on_quick_capture)
            elif cmd == MENU_LOCK:
                self._dispatch_callback(self._on_lock)
            elif cmd == MENU_QUIT:
                self._dispatch_callback(self._on_quit)
        finally:
            _user32.DestroyMenu(hmenu)

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if self._taskbar_created_msg and msg == self._taskbar_created_msg:
            self._add_tray_icon(hwnd)
            return 0

        if self._show_existing_msg and msg == self._show_existing_msg:
            self._dispatch_callback(self._on_show)
            return 0

        if msg == WM_HOTKEY and int(wparam) == HOTKEY_ID:
            self._dispatch_callback(self._on_quick_capture)
            return 0

        if msg == WM_WTSSESSION_CHANGE:
            if int(wparam) == WTS_SESSION_LOCK and self._on_session_lock is not None:
                self._dispatch_callback(self._on_session_lock)
            return 0

        if msg == WM_POWERBROADCAST:
            if int(wparam) == PBT_APMSUSPEND and self._on_session_lock is not None:
                self._dispatch_callback(self._on_session_lock)
            return 1

        if msg == WM_TRAYICON:
            evt = int(lparam) & 0xFFFF
            if evt in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                try:
                    _user32.AllowSetForegroundWindow(os.getpid())
                except Exception:
                    pass
                self._dispatch_callback(self._on_show)
                return 0
            if evt in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_context_menu(hwnd)
                return 0
            return 0

        if msg == WM_APP_ENSURE_ICON:
            self._add_tray_icon(hwnd)
            return 0

        if msg == WM_APP_UPDATE_HOTKEY:
            hk = self._pending_hotkey or self._hotkey
            self._pending_hotkey_result = self._apply_hotkey_on_thread(hwnd, hk)
            ev = self._pending_hotkey_event
            if ev is not None:
                ev.set()
            return 0

        if msg in (WM_APP_STOP, WM_CLOSE):
            if self._wts_registered and _wtsapi32 is not None:
                try:
                    _wtsapi32.WTSUnRegisterSessionNotification(hwnd)
                except Exception:
                    pass
                self._wts_registered = False
            if self._hotkey_registered:
                try:
                    _user32.UnregisterHotKey(hwnd, HOTKEY_ID)
                except Exception:
                    pass
                self._hotkey_registered = False
            self._remove_tray_icon(hwnd)
            _user32.DestroyWindow(hwnd)
            return 0

        if msg == WM_DESTROY:
            if self._wts_registered and _wtsapi32 is not None:
                try:
                    _wtsapi32.WTSUnRegisterSessionNotification(hwnd)
                except Exception:
                    pass
                self._wts_registered = False
            if self._hotkey_registered:
                try:
                    _user32.UnregisterHotKey(hwnd, HOTKEY_ID)
                except Exception:
                    pass
                self._hotkey_registered = False
            self._remove_tray_icon(hwnd)
            _user32.PostQuitMessage(0)
            return 0

        return int(_user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _run_loop(self) -> None:
        hinstance = _kernel32.GetModuleHandleW(None)
        self._taskbar_created_msg = int(_user32.RegisterWindowMessageW("TaskbarCreated"))
        self._hicon, self._owns_hicon = self._load_icon()
        self._wndproc_ref = WNDPROC(self._wndproc)

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinstance
        wc.lpszClassName = self._class_name

        atom = _user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            if self._owns_hicon and self._hicon:
                try:
                    _user32.DestroyIcon(self._hicon)
                except Exception:
                    pass
                self._hicon = None
                self._owns_hicon = False
            self._running = False
            self._ready_event.set()
            return

        hwnd = _user32.CreateWindowExW(
            0,
            self._class_name,
            "RunNoteTray",
            0,
            0,
            0,
            0,
            0,
            None,
            None,
            hinstance,
            None,
        )
        if not hwnd:
            if self._owns_hicon and self._hicon:
                try:
                    _user32.DestroyIcon(self._hicon)
                except Exception:
                    pass
                self._hicon = None
                self._owns_hicon = False
            _user32.UnregisterClassW(self._class_name, hinstance)
            self._running = False
            self._ready_event.set()
            return

        self._hwnd = int(hwnd)
        if self._instance_id:
            try:
                self._show_existing_msg = int(_user32.RegisterWindowMessageW(f"RunNote_Show_{self._instance_id}"))
                if self._show_existing_msg and hasattr(_user32, "ChangeWindowMessageFilterEx"):
                    _user32.ChangeWindowMessageFilterEx(self._hwnd, self._show_existing_msg, 1, None)
            except Exception:
                self._show_existing_msg = 0
        self._add_tray_icon(self._hwnd)
        if _wtsapi32 is not None:
            try:
                self._wts_registered = bool(_wtsapi32.WTSRegisterSessionNotification(self._hwnd, NOTIFY_FOR_THIS_SESSION))
            except Exception:
                self._wts_registered = False
        if self._hotkey:
            self._apply_hotkey_on_thread(self._hwnd, self._hotkey)

        self._running = True
        self._ready_event.set()

        msg = wt.MSG()
        try:
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if self._wts_registered and _wtsapi32 is not None and self._hwnd:
                try:
                    _wtsapi32.WTSUnRegisterSessionNotification(self._hwnd)
                except Exception:
                    pass
                self._wts_registered = False
            if self._hotkey_registered and self._hwnd:
                try:
                    _user32.UnregisterHotKey(self._hwnd, HOTKEY_ID)
                except Exception:
                    pass
                self._hotkey_registered = False
            if self._hwnd:
                self._remove_tray_icon(self._hwnd)
            self._hwnd = None
            self._running = False
            ev = self._pending_hotkey_event
            if ev is not None:
                ev.set()
            if self._owns_hicon and self._hicon:
                try:
                    _user32.DestroyIcon(self._hicon)
                except Exception:
                    pass
                self._hicon = None
                self._owns_hicon = False
            try:
                _user32.UnregisterClassW(self._class_name, hinstance)
            except Exception:
                pass

    def ensure_visible(self) -> bool:
        """Ensure the tray / menu bar icon is running and present before hiding the main window."""
        if sys.platform == "darwin":
            return True if self._running else self.start()
        if sys.platform != "win32":
            return False
        if not self.is_running:
            return self.start()
        hwnd = self._hwnd
        if hwnd:
            try:
                _user32.PostMessageW(hwnd, WM_APP_ENSURE_ICON, 0, 0)
            except Exception:
                pass
        return self.is_running

    def update_hotkey(self, hotkey_str: str) -> dict[str, Any]:
        """Safely re-register the global hotkey across Windows or macOS."""
        if sys.platform == "darwin":
            try:
                parse_macos_carbon_hotkey(hotkey_str)
            except ValueError as exc:
                return {"ok": False, "hotkey": self._hotkey, "error": str(exc)}
            if not self._running:
                self._hotkey = hotkey_str
                return {"ok": True, "hotkey": self._hotkey}
            from .mac_window import call_on_main_thread

            res_holder: list[dict[str, Any]] = []
            ev = threading.Event()

            def _upd() -> None:
                try:
                    res_holder.append(self._register_carbon_hotkey_on_main(hotkey_str))
                finally:
                    ev.set()

            call_on_main_thread(_upd)
            ev.wait(timeout=2.0)
            return res_holder[0] if res_holder else {"ok": True, "hotkey": hotkey_str}

        try:
            parse_hotkey(hotkey_str)
        except ValueError as exc:
            return {"ok": False, "hotkey": self._hotkey, "error": str(exc)}

        if sys.platform != "win32":
            self._hotkey = hotkey_str
            return {"ok": True, "hotkey": self._hotkey}

        with self._hotkey_update_lock:
            hwnd = self._hwnd
            if not self.is_running or not hwnd:
                self._hotkey = hotkey_str
                return {"ok": True, "hotkey": self._hotkey}
            ev = threading.Event()
            self._pending_hotkey = hotkey_str
            self._pending_hotkey_event = ev
            self._pending_hotkey_result = {"ok": False, "hotkey": self._hotkey, "error": "快捷键更新超时"}
            posted = bool(_user32.PostMessageW(hwnd, WM_APP_UPDATE_HOTKEY, 0, 0))
            if not posted:
                return {"ok": False, "hotkey": self._hotkey, "error": "托盘未响应"}
            ev.wait(timeout=2.0)
            return dict(self._pending_hotkey_result)

    def show_notification(self, title: str, message: str = "") -> bool:
        """Display a native local tray / notification center banner without cloud push."""
        clean_title = str(title or "润记").replace("\r", " ").replace("\n", " ").strip()[:63] or "润记"
        clean_body = str(message or "").replace("\r", " ").replace("\n", " ").strip()[:255]
        if self._notify_override is not None:
            self._notify_override(clean_title, clean_body)
            return True

        if sys.platform == "win32":
            hwnd = self._hwnd
            if not hwnd or not self._tray_added:
                return False
            try:
                nid = NOTIFYICONDATAW()
                nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
                nid.hWnd = hwnd
                nid.uID = 1
                nid.uFlags = NIF_INFO
                nid.szInfoTitle = clean_title
                nid.szInfo = clean_body
                nid.dwInfoFlags = NIIF_INFO
                return bool(_shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))
            except Exception:
                return False

        if sys.platform == "darwin":
            esc_title = clean_title.replace("\\", "\\\\").replace('"', '\\"')
            esc_body = clean_body.replace("\\", "\\\\").replace('"', '\\"')
            try:
                subprocess.Popen(
                    ["osascript", "-e", f'display notification "{esc_body}" with title "{esc_title}"'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
            except Exception:
                return False

        return False

    def stop(self) -> None:
        """Unregister hotkey, remove tray/menu bar item cleanly, and stop loop."""
        if sys.platform == "darwin":
            with self._lock:
                if self._stopping:
                    return
                self._stopping = True
            self._stop_darwin()
            return

        if sys.platform != "win32":
            self._running = False
            return
        with self._lock:
            if self._stopping:
                return
            self._stopping = True
            hwnd = self._hwnd
            thread = self._thread

        if hwnd:
            try:
                _user32.PostMessageW(hwnd, WM_APP_STOP, 0, 0)
            except Exception:
                pass

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)

        with self._lock:
            self._thread = None
            self._running = False
            self._stopping = False
