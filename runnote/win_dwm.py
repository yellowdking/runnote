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
        "caption": "#F4F2EC",
        "text": "#232B27",
        "border": "#E3E0D7",
    },
    "dark": {
        "dark_mode": 1,
        "caption": "#161B19",
        "text": "#E7EFEA",
        "border": "#26302B",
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


def get_webview_hwnd(window) -> int | None:
    """Extract native Windows HWND from a pywebview Window instance."""
    if window is None:
        return None
    try:
        native = getattr(window, "native", None)
        if native is None:
            return None
        handle = getattr(native, "Handle", None)
        if handle is None:
            return None
        if hasattr(handle, "ToInt64"):
            return int(handle.ToInt64())
        return int(handle)
    except Exception:
        return None
