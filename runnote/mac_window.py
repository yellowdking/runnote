"""macOS Cocoa NSWindow theme synchronization, main-thread dispatch, Edit menu, and Dock reopen."""

from __future__ import annotations

import sys
from typing import Any, Callable

THEME_MACOS_COLORS: dict[str, dict[str, Any]] = {
    "light": {
        "dark_mode": False,
        "hex": "#F4F2EC",
        "srgb": (244 / 255.0, 242 / 255.0, 236 / 255.0, 1.0),
    },
    "dark": {
        "dark_mode": True,
        "hex": "#161B19",
        "srgb": (22 / 255.0, 27 / 255.0, 25 / 255.0, 1.0),
    },
}

_DOCK_REOPEN_CALLBACKS: list[Callable[[], None]] = []
_DOCK_HOOK_INSTALLED = False


def hex_to_srgb_tuple(hex_color: str) -> tuple[float, float, float, float]:
    """Convert '#RRGGBB' into normalized `(r, g, b, 1.0)` floats."""
    h = (hex_color or "#F4F2EC").strip().lstrip("#")
    if len(h) != 6:
        return (244 / 255.0, 242 / 255.0, 236 / 255.0, 1.0)
    r = int(h[0:2], 16) / 255.0
    g = int(h[2:4], 16) / 255.0
    b = int(h[4:6], 16) / 255.0
    return (r, g, b, 1.0)


def call_on_main_thread(fn: Callable[[], Any]) -> None:
    """Execute `fn` on the Cocoa main thread when running on macOS; run inline elsewhere."""
    if sys.platform != "darwin":
        fn()
        return
    try:
        import AppKit  # type: ignore[import-not-found]
        from PyObjCTools import AppHelper  # type: ignore[import-not-found]

        if AppKit.NSThread.isMainThread():
            fn()
        else:
            AppHelper.callAfter(fn)
    except Exception:
        fn()


def get_webview_nswindow(window: Any) -> Any | None:
    """Extract the underlying PyObjC `AppKit.NSWindow` from a pywebview Window."""
    if window is None:
        return None
    try:
        return getattr(window, "native", None)
    except Exception:
        return None


def _apply_nswindow_theme_now(ns_window: Any, theme: str) -> bool:
    try:
        import AppKit  # type: ignore[import-not-found]
    except Exception:
        AppKit = None  # type: ignore[assignment]

    palette = THEME_MACOS_COLORS.get(theme, THEME_MACOS_COLORS["light"])
    is_dark = bool(palette["dark_mode"])
    r, g, b, a = palette["srgb"]
    changed = False

    try:
        if AppKit is not None and hasattr(ns_window, "setAppearance_"):
            app_name = "NSAppearanceNameDarkAqua" if is_dark else "NSAppearanceNameAqua"
            appearance = AppKit.NSAppearance.appearanceNamed_(app_name)
            if appearance is not None:
                ns_window.setAppearance_(appearance)
                changed = True
    except Exception:
        pass

    try:
        if hasattr(ns_window, "setTitlebarAppearsTransparent_"):
            ns_window.setTitlebarAppearsTransparent_(True)
            changed = True
        if hasattr(ns_window, "setTitlebarSeparatorStyle_"):
            # NSTitlebarSeparatorStyleNone = 0
            ns_window.setTitlebarSeparatorStyle_(0)
    except Exception:
        pass

    try:
        if AppKit is not None and hasattr(ns_window, "setBackgroundColor_"):
            color = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, a)
            if color is not None:
                ns_window.setBackgroundColor_(color)
                changed = True
    except Exception:
        pass

    return changed


def apply_macos_window_theme(window_or_nswindow: Any, theme: str = "light") -> bool:
    """Sync macOS NSWindow appearance and seamless titlebar color without covering traffic lights."""
    if sys.platform != "darwin" or window_or_nswindow is None:
        return False
    ns_window = (
        window_or_nswindow
        if hasattr(window_or_nswindow, "setTitlebarAppearsTransparent_")
        else get_webview_nswindow(window_or_nswindow)
    )
    if ns_window is None:
        return False

    clean_theme = "dark" if theme == "dark" else "light"
    try:
        import AppKit  # type: ignore[import-not-found]

        if not AppKit.NSThread.isMainThread():
            call_on_main_thread(lambda: _apply_nswindow_theme_now(ns_window, clean_theme))
            return True
    except Exception:
        pass
    return _apply_nswindow_theme_now(ns_window, clean_theme)


def activate_macos_window(window: Any) -> None:
    """Restore, show, and bring the Cocoa NSWindow to front safely on the main thread."""
    if window is None:
        return

    def _do() -> None:
        try:
            window.restore()
        except Exception:
            pass
        try:
            window.show()
        except Exception:
            pass
        if sys.platform != "darwin":
            return
        try:
            import AppKit  # type: ignore[import-not-found]

            app = AppKit.NSApplication.sharedApplication()
            if app is not None:
                app.activateIgnoringOtherApps_(True)
            ns_win = get_webview_nswindow(window)
            if ns_win is not None:
                if hasattr(ns_win, "deminiaturize_") and getattr(ns_win, "isMiniaturized", lambda: False)():
                    ns_win.deminiaturize_(None)
                if hasattr(ns_win, "makeKeyAndOrderFront_"):
                    ns_win.makeKeyAndOrderFront_(None)
        except Exception:
            pass

    call_on_main_thread(_do)


def ensure_macos_edit_menu() -> bool:
    """Ensure standard Responder-Chain Edit menu exists so Cmd+C/V/X/A/Z work inside WKWebView."""
    if sys.platform != "darwin":
        return False

    result = [False]

    def _install() -> None:
        try:
            import AppKit  # type: ignore[import-not-found]

            app = AppKit.NSApplication.sharedApplication()
            if app is None:
                return
            main_menu = app.mainMenu()
            if main_menu is None:
                main_menu = AppKit.NSMenu.alloc().init()
                app_item = AppKit.NSMenuItem.alloc().init()
                app_menu = AppKit.NSMenu.alloc().initWithTitle_("润记")
                app_menu.addItemWithTitle_action_keyEquivalent_("隐藏润记", "hide:", "h")
                app_menu.addItem_(AppKit.NSMenuItem.separatorItem())
                app_menu.addItemWithTitle_action_keyEquivalent_("退出润记", "terminate:", "q")
                app_item.setSubmenu_(app_menu)
                main_menu.addItem_(app_item)
                app.setMainMenu_(main_menu)

            # Check whether a submenu already exposes `copy:` and `paste:`
            for i in range(main_menu.numberOfItems()):
                sub = main_menu.itemAtIndex_(i).submenu()
                if sub is None:
                    continue
                for j in range(sub.numberOfItems()):
                    act = str(sub.itemAtIndex_(j).action() or "")
                    if act in ("copy:", "paste:"):
                        result[0] = True
                        return

            edit_item = AppKit.NSMenuItem.alloc().init()
            edit_menu = AppKit.NSMenu.alloc().initWithTitle_("编辑")
            entries = [
                ("撤销", "undo:", "z"),
                ("重做", "redo:", "Z"),
                None,
                ("剪切", "cut:", "x"),
                ("拷贝", "copy:", "c"),
                ("粘贴", "paste:", "v"),
                ("全选", "selectAll:", "a"),
            ]
            for entry in entries:
                if entry is None:
                    edit_menu.addItem_(AppKit.NSMenuItem.separatorItem())
                else:
                    title, selector, key_eq = entry
                    mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, selector, key_eq)
                    mi.setTarget_(None)  # nil target -> First Responder (WKWebView)
                    edit_menu.addItem_(mi)

            edit_item.setSubmenu_(edit_menu)
            main_menu.addItem_(edit_item)
            result[0] = True
        except Exception:
            result[0] = False

    call_on_main_thread(_install)
    return result[0]


def install_macos_dock_reopen_handler(on_reopen: Callable[[], None]) -> bool:
    """Restore hidden window when user clicks the RunNote icon in the macOS Dock."""
    global _DOCK_HOOK_INSTALLED
    if sys.platform != "darwin":
        return False
    if on_reopen not in _DOCK_REOPEN_CALLBACKS:
        _DOCK_REOPEN_CALLBACKS.append(on_reopen)
    if _DOCK_HOOK_INSTALLED:
        return True

    def _hook() -> None:
        global _DOCK_HOOK_INSTALLED
        if _DOCK_HOOK_INSTALLED:
            return
        try:
            import AppKit  # type: ignore[import-not-found]
            import objc  # type: ignore[import-not-found]

            app = AppKit.NSApplication.sharedApplication()
            delegate = app.delegate() if app is not None else None
            if delegate is None:
                return
            cls = type(delegate)
            sel_name = b"applicationShouldHandleReopen:hasVisibleWindows:"
            if not delegate.respondsToSelector_(sel_name):

                def _reopen_method(self, sender, has_visible):
                    for cb in list(_DOCK_REOPEN_CALLBACKS):
                        try:
                            cb()
                        except Exception:
                            pass
                    return True

                objc.classAddMethod(
                    cls,
                    sel_name,
                    objc.selector(_reopen_method, signature=b"Z@:@Z"),
                )
            _DOCK_HOOK_INSTALLED = True
        except Exception:
            pass

    call_on_main_thread(_hook)
    return _DOCK_HOOK_INSTALLED
