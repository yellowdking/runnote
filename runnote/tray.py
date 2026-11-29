"""Windows native system tray icon & global hotkey quick capture (pure Win32 ctypes)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

# Win32 constants
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_HOTKEY = 0x0312
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_APP = 0x8000

WM_TRAYICON = WM_APP + 1
WM_APP_UPDATE_HOTKEY = WM_APP + 2
WM_APP_STOP = WM_APP + 3

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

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

HOTKEY_ID = 1

MENU_SHOW = 1001
MENU_QUICK_CAPTURE = 1002
MENU_LOCK = 1003
MENU_QUIT = 1004

_MODIFIER_MAP: dict[str, int] = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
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


def parse_hotkey(hotkey_str: str) -> tuple[int, int]:
    """Parse hotkey string like 'Ctrl+Alt+N' or 'Ctrl+Shift+Space' into (modifiers, vk)."""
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


if sys.platform == "win32":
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

    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    _user32.GetCursorPos.restype = wt.BOOL

    _shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    _shell32.Shell_NotifyIconW.restype = wt.BOOL


class RunNoteTray:
    """Windows native system tray icon and global hotkey manager."""

    def __init__(
        self,
        icon_path: str | Path | None = None,
        on_show: Callable[[], None] | None = None,
        on_quick_capture: Callable[[], None] | None = None,
        on_lock: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
        hotkey: str = "Ctrl+Alt+N",
        auto_start: bool = True,
    ) -> None:
        self._icon_path = Path(icon_path) if icon_path else None
        self._on_show = on_show
        self._on_quick_capture = on_quick_capture
        self._on_lock = on_lock
        self._on_quit = on_quit
        self._hotkey = hotkey or "Ctrl+Alt+N"

        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self._running = False
        self._stopping = False

        self._hwnd: int | None = None
        self._hicon: int | None = None
        self._owns_hicon = False
        self._tray_added = False
        self._hotkey_registered = False
        self._taskbar_created_msg = 0
        self._class_name = f"RunNoteTrayWnd_{id(self)}_{int(time.time() * 1000)}"
        self._wndproc_ref: Any = None

        # Pending hotkey update synchronization
        self._hotkey_update_lock = threading.Lock()
        self._pending_hotkey: str | None = None
        self._pending_hotkey_event: threading.Event | None = None
        self._pending_hotkey_result: dict[str, Any] = {"ok": False}

        if auto_start and sys.platform == "win32":
            self.start()

    @property
    def is_running(self) -> bool:
        return self._running and self._thread is not None and self._thread.is_alive()

    @property
    def hotkey(self) -> str:
        return self._hotkey

    @property
    def hotkey_registered(self) -> bool:
        return self._hotkey_registered

    def start(self) -> bool:
        """Start the dedicated daemon message-pump thread (idempotent)."""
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

    def _load_icon(self) -> tuple[int, bool]:
        if self._icon_path and self._icon_path.is_file():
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
        self._tray_added = ok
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

        # Try restoring previous hotkey if new registration conflicted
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
            _user32.AppendMenuW(hmenu, MF_STRING, MENU_QUICK_CAPTURE, "全局速记")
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
                self._dispatch_callback(self._on_show)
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

        if msg == WM_HOTKEY and int(wparam) == HOTKEY_ID:
            self._dispatch_callback(self._on_quick_capture)
            return 0

        if msg == WM_TRAYICON:
            evt = int(lparam) & 0xFFFF
            if evt in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self._dispatch_callback(self._on_show)
                return 0
            if evt in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_context_menu(hwnd)
                return 0
            return 0

        if msg == WM_APP_UPDATE_HOTKEY:
            hk = self._pending_hotkey or self._hotkey
            self._pending_hotkey_result = self._apply_hotkey_on_thread(hwnd, hk)
            ev = self._pending_hotkey_event
            if ev is not None:
                ev.set()
            return 0

        if msg in (WM_APP_STOP, WM_CLOSE):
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
        self._add_tray_icon(self._hwnd)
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

    def update_hotkey(self, hotkey_str: str) -> dict[str, Any]:
        """Safely re-register the global hotkey on the tray message-pump thread."""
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

    def stop(self) -> None:
        """Unregister hotkey, delete tray icon cleanly, and stop the message pump."""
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
