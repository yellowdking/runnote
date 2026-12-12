"""Windows 11 DWM rounded corner & live theme titlebar synchronization."""

from __future__ import annotations

import ctypes
import sys

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36

DWMWCP_ROUND = 2

THEME_DWM_COLORS = {
    "light": {
        "dark_mode": 0,
        "caption": "#DCE5E6",
        "text": "#162A2E",
        "border": "#B8CCCE",
    },
    "dark": {
        "dark_mode": 1,
        "caption": "#0F1A1D",
        "text": "#E6F4F5",
        "border": "#22383E",
    },
}


def hex_to_colorref(hex_color: str) -> int:
    """Convert '#RRGGBB' to Windows COLORREF (0x00BBGGRR)."""
    h = hex_color.lstrip("#")
    r = int(h[0:2], 16)
    g = int(h[2:4], 16)
    b = int(h[4:6], 16)
    return (b << 16) | (g << 8) | r


def _set_dwm_attr(hwnd: int, attr: int, value: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        dwmapi = ctypes.windll.dwmapi
        val = ctypes.c_int(value)
        hr = dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(attr),
            ctypes.byref(val),
            ctypes.sizeof(val),
        )
        return hr == 0
    except Exception:
        return False


def apply_window_theme(hwnd: int | None, theme: str = "light") -> bool:
    """Apply rounded corners + synced light/dark caption colors to a Win11 HWND."""
    if sys.platform != "win32" or not hwnd:
        return False
    palette = THEME_DWM_COLORS.get(theme, THEME_DWM_COLORS["light"])
    ok_round = _set_dwm_attr(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND)
    ok_dark = _set_dwm_attr(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, palette["dark_mode"])
    ok_cap = _set_dwm_attr(hwnd, DWMWA_CAPTION_COLOR, hex_to_colorref(palette["caption"]))
    ok_txt = _set_dwm_attr(hwnd, DWMWA_TEXT_COLOR, hex_to_colorref(palette["text"]))
    _set_dwm_attr(hwnd, DWMWA_BORDER_COLOR, hex_to_colorref(palette["border"]))
    return any((ok_round, ok_dark, ok_cap, ok_txt))


def call_on_winforms_ui(window, fn) -> bool:
    """Asynchronously dispatch `fn()` onto the WinForms STA UI thread via `BeginInvoke` (non-blocking, GIL-safe)."""
    if window is None:
        return False
    native = getattr(window, "native", None)
    if native is None:
        try:
            fn()
            return True
        except Exception:
            return False
    try:
        if getattr(native, "InvokeRequired", False) and hasattr(native, "BeginInvoke"):
            from System import Action  # type: ignore[import-not-found]

            pending = getattr(native, "_runnote_pending_actions", None)
            if not isinstance(pending, set):
                pending = set()
                setattr(native, "_runnote_pending_actions", pending)
            holder: list = []

            def _wrapped() -> None:
                try:
                    fn()
                except Exception:
                    pass
                finally:
                    for item in holder:
                        pending.discard(item)

            delegate = Action(_wrapped)
            holder.append(delegate)
            pending.add(delegate)
            native.BeginInvoke(delegate)
            return True
    except Exception:
        return False
    try:
        fn()
        return True
    except Exception:
        return False


def get_webview_hwnd(window) -> int | None:
    """Extract native Windows HWND from a pywebview Window instance without cross-thread STA access."""
    if window is None:
        return None
    try:
        native = getattr(window, "native", None)
        if native is None:
            return None
        cached = getattr(native, "_runnote_hwnd", None)
        if isinstance(cached, int) and cached > 0:
            return cached
        if getattr(native, "InvokeRequired", False):
            return None
        handle = getattr(native, "Handle", None)
        if handle is None:
            return None
        hwnd = int(handle.ToInt64()) if hasattr(handle, "ToInt64") else int(handle)
        if hwnd > 0:
            try:
                setattr(native, "_runnote_hwnd", hwnd)
            except Exception:
                pass
            return hwnd
        return None
    except Exception:
        return None


def apply_webview_window_theme(window, theme: str = "light") -> None:
    """Apply Win11 DWM rounded corners, caption theme & WinForms BackColor safely on the STA UI thread."""
    if sys.platform != "win32" or window is None:
        return

    def _apply_on_sta() -> None:
        palette = THEME_DWM_COLORS.get(theme, THEME_DWM_COLORS["light"])
        native = getattr(window, "native", None)
        if native is not None:
            try:
                from System.Drawing import ColorTranslator  # type: ignore[import-not-found]

                native.BackColor = ColorTranslator.FromHtml(palette["caption"])
            except Exception:
                pass
        hwnd = get_webview_hwnd(window)
        if hwnd:
            apply_window_theme(hwnd, theme)

    call_on_winforms_ui(window, _apply_on_sta)
