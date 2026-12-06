"""macOS Cocoa NSWindow theme synchronization, main-thread dispatch, Edit menu, quit/sleep hooks, and Dock reopen."""

from __future__ import annotations

import sys
import time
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

_REQUIRED_EDIT_ENTRIES: tuple[tuple[str, str, str] | None, ...] = (
    ("撤销", "undo:", "z"),
    ("重做", "redo:", "Z"),
    None,
    ("剪切", "cut:", "x"),
    ("拷贝", "copy:", "c"),
    ("粘贴", "paste:", "v"),
    ("全选", "selectAll:", "a"),
)
_REQUIRED_EDIT_SELECTORS: frozenset[str] = frozenset(
    entry[1] for entry in _REQUIRED_EDIT_ENTRIES if entry is not None
)

_DOCK_REOPEN_CALLBACKS: list[Callable[[], None]] = []
_DOCK_HOOK_INSTALLED = False

_QUIT_CALLBACKS: list[Callable[[], None]] = []
_QUIT_HOOK_INSTALLED = False

_SLEEP_WAKE_CALLBACKS: list[Callable[[str, float], None]] = []
_SLEEP_OBSERVER_TARGET: Any = None
_LAST_SLEEP_TS: float = 0.0
_COCOA_PATCHED = False
_MIC_UI_DELEGATES: list[Any] = []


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

        is_main = bool(AppKit.NSThread.isMainThread())
    except Exception:
        fn()
        return
    if is_main:
        fn()
    else:
        def _safe_fn() -> None:
            try:
                fn()
            except Exception:
                pass

        try:
            AppHelper.callAfter(_safe_fn)
        except Exception:
            pass


def clamp_macos_window_size(width: int, height: int, min_w: int = 960, min_h: int = 640) -> tuple[int, int]:
    """Clamp restored window dimensions to `NSScreen.mainScreen().visibleFrame()` on macOS."""
    w = max(min_w, min(2560, int(width)))
    h = max(min_h, min(1600, int(height)))
    if sys.platform != "darwin":
        return w, h
    try:
        import AppKit  # type: ignore[import-not-found]

        screen = AppKit.NSScreen.mainScreen()
        if screen is not None and hasattr(screen, "visibleFrame"):
            vf = screen.visibleFrame()
            size_obj = getattr(vf, "size", None)
            max_w = int(getattr(size_obj, "width", 0) if size_obj is not None else vf[1][0])
            max_h = int(getattr(size_obj, "height", 0) if size_obj is not None else vf[1][1])
            if max_w > 0:
                w = max(min(min_w, max_w), min(w, max_w))
            if max_h > 0:
                h = max(min(min_h, max_h), min(h, max_h))
    except Exception:
        pass
    return w, h


def is_allowed_local_mic_origin(host: str, protocol: str = "", capture_type: int = 1) -> bool:
    """Return True iff `capture_type` is Microphone (1) and origin is loopback or local bundle."""
    try:
        if int(capture_type) != 1:
            return False
    except (TypeError, ValueError):
        return False
    h = str(host or "").strip().lower().strip("[]")
    p = str(protocol or "").strip().lower()
    if h in ("127.0.0.1", "localhost", "::1"):
        return True
    if h == "" and p in ("", "file", "about"):
        return True
    return False


def _find_wkwebview_in_window(ns_window: Any) -> Any | None:
    if ns_window is None:
        return None
    try:
        root_view = ns_window.contentView() if hasattr(ns_window, "contentView") else None
    except Exception:
        root_view = None
    if root_view is None:
        return None
    stack = [root_view]
    visited: set[int] = set()
    while stack:
        view = stack.pop()
        if view is None or id(view) in visited:
            continue
        visited.add(id(view))
        try:
            if hasattr(view, "configuration") and (hasattr(view, "UIDelegate") or hasattr(view, "setUIDelegate_")):
                return view
        except Exception:
            pass
        try:
            subs = view.subviews() if hasattr(view, "subviews") else None
            if subs:
                for child in subs:
                    stack.append(child)
        except Exception:
            pass
    return None


def enable_macos_wkwebview_microphone(window: Any) -> bool:
    """Auto-grant WKMediaCaptureTypeMicrophone (1) strictly for local RunNote WKWebView origins."""
    if sys.platform != "darwin" or window is None:
        return False
    installed = [False]

    def _setup() -> None:
        try:
            import Foundation  # type: ignore[import-not-found]
            import objc  # type: ignore[import-not-found]

            ns_win = window if hasattr(window, "contentView") else get_webview_nswindow(window)
            wk_view = _find_wkwebview_in_window(ns_win)
            if wk_view is None:
                return

            try:
                cfg = wk_view.configuration()
                prefs = cfg.preferences() if cfg is not None and hasattr(cfg, "preferences") else None
                if prefs is not None and hasattr(prefs, "setValue_forKey_"):
                    prefs.setValue_forKey_(True, "mediaDevicesEnabled")
            except Exception:
                pass

            sel_name = b"webView:requestMediaCapturePermissionForOrigin:initiatedByFrame:type:decisionHandler:"
            ns_int_sig = getattr(objc, "_C_NSInteger", b"q")
            sig = b"v@:@@@" + ns_int_sig + b"@?"

            def _media_perm(self, webview_obj, origin, frame, capture_type, decision_handler):
                try:
                    host = str(origin.host() or "") if (origin is not None and hasattr(origin, "host")) else ""
                    proto = str(origin.protocol() or "") if (origin is not None and hasattr(origin, "protocol")) else ""
                    if is_allowed_local_mic_origin(host, proto, int(capture_type)):
                        decision_handler(1)
                    else:
                        decision_handler(2)
                except Exception:
                    try:
                        decision_handler(0)
                    except Exception:
                        pass

            ui_del = wk_view.UIDelegate() if hasattr(wk_view, "UIDelegate") else None
            if ui_del is not None:
                cls = type(ui_del)
                if not getattr(cls, "_runnote_mic_hooked", False):
                    try:
                        objc.classAddMethod(cls, sel_name, objc.selector(_media_perm, signature=sig))
                    except Exception:
                        pass
                    setattr(cls, "_runnote_mic_hooked", True)
                installed[0] = True
            elif hasattr(wk_view, "setUIDelegate_"):
                class _RunNoteWKUIDelegate(Foundation.NSObject):  # type: ignore[misc]
                    pass

                try:
                    objc.classAddMethod(_RunNoteWKUIDelegate, sel_name, objc.selector(_media_perm, signature=sig))
                    new_del = _RunNoteWKUIDelegate.alloc().init()
                    _MIC_UI_DELEGATES.append(new_del)
                    wk_view.setUIDelegate_(new_del)
                    installed[0] = True
                except Exception:
                    pass
        except Exception:
            pass

    call_on_main_thread(_setup)
    return installed[0]


def patch_pywebview_cocoa() -> bool:
    """Guard pywebview Cocoa `FileFilterChooser` (`*.*` -> `None`) and `WebKitHost.keyDown_` (`selectedRange` & `Cmd+Q`)."""
    global _COCOA_PATCHED
    if sys.platform != "darwin":
        return False
    if _COCOA_PATCHED:
        return True
    try:
        import AppKit  # type: ignore[import-not-found]
        import objc  # type: ignore[import-not-found]
        import webview.platforms.cocoa as cocoa  # type: ignore[import-not-found]

        bv = getattr(cocoa, "BrowserView", None)
        if bv is None:
            return False

        chooser_cls = getattr(bv, "FileFilterChooser", None)
        if chooser_cls is not None and not getattr(chooser_cls, "_runnote_patched", False):
            def _safe_on_change(self, sender):
                try:
                    idx = int(sender.indexOfSelectedItem())
                    exts = self.filter[idx][1] if (0 <= idx < len(self.filter)) else None
                    if hasattr(self, "file_dlg") and self.file_dlg is not None:
                        self.file_dlg.setAllowedFileTypes_(exts if exts else None)
                except Exception:
                    pass

            try:
                chooser_cls.onChange_ = _safe_on_change
                setattr(chooser_cls, "_runnote_patched", True)
            except Exception:
                pass

        orig_cfd = getattr(cocoa, "create_file_dialog", None)
        if callable(orig_cfd) and not getattr(cocoa, "_runnote_cfd_patched", False):
            parse_ft = getattr(cocoa, "parse_file_type", None)
            if callable(parse_ft):
                def _patched_create_file_dialog(dialog_type, directory, allow_multiple, save_filename, file_types, uid):
                    file_filter = []
                    for s in file_types or ():
                        desc, extensions = parse_ft(s)
                        exts = [i.lstrip("*.") for i in extensions.split(";") if i and i != "*.*"]
                        file_filter.append([desc, exts if exts else None])
                    inst = bv.instances.get(uid)
                    if inst is None:
                        return None
                    return inst.create_file_dialog(dialog_type, directory, allow_multiple, save_filename, file_filter)

                cocoa.create_file_dialog = _patched_create_file_dialog
                setattr(cocoa, "_runnote_cfd_patched", True)

        wk_host_cls = getattr(bv, "WebKitHost", None)
        if wk_host_cls is not None and not getattr(wk_host_cls, "_runnote_keydown_patched", False):
            cmd_mask = int(getattr(AppKit, "NSCommandKeyMask", getattr(AppKit, "NSEventModifierFlagCommand", 1 << 20)))
            shift_mask = int(getattr(AppKit, "NSShiftKeyMask", getattr(AppKit, "NSEventModifierFlagShift", 1 << 17)))

            def _safe_key_down(self, event):
                try:
                    flags = int(event.modifierFlags())
                    if flags & cmd_mask:
                        raw_ch = event.charactersIgnoringModifiers() if hasattr(event, "charactersIgnoringModifiers") else event.characters()
                        ch = str(raw_ch or "").lower()
                        win = self.window()
                        responder = win.firstResponder() if win is not None else None
                        if ch == "q":
                            app = AppKit.NSApplication.sharedApplication()
                            if app is not None:
                                app.terminate_(self)
                            return
                        if ch == "w" and win is not None:
                            win.performClose_(event)
                            return
                        if responder is not None and ch in ("x", "c", "v", "a", "z"):
                            has_sel = True
                            try:
                                if hasattr(responder, "respondsToSelector_") and responder.respondsToSelector_(b"selectedRange"):
                                    rng = responder.selectedRange()
                                    has_sel = len(rng) > 0
                            except Exception:
                                has_sel = True
                            if ch == "x" and has_sel and hasattr(responder, "cut_"):
                                responder.cut_(self)
                                return
                            if ch == "c" and has_sel and hasattr(responder, "copy_"):
                                responder.copy_(self)
                                return
                            if ch == "v" and hasattr(responder, "paste_"):
                                responder.paste_(self)
                                return
                            if ch == "a" and hasattr(responder, "selectAll_"):
                                responder.selectAll_(self)
                                return
                            if ch == "z":
                                um = responder.undoManager() if hasattr(responder, "undoManager") else None
                                if flags & shift_mask:
                                    if hasattr(responder, "redo_"):
                                        responder.redo_(self)
                                    elif um is not None and um.canRedo():
                                        um.redo()
                                else:
                                    if hasattr(responder, "undo_"):
                                        responder.undo_(self)
                                    elif um is not None and um.canUndo():
                                        um.undo()
                                return
                except Exception:
                    pass
                try:
                    objc.super(wk_host_cls, self).keyDown_(event)
                except Exception:
                    pass

            try:
                wk_host_cls.keyDown_ = _safe_key_down
                setattr(wk_host_cls, "_runnote_keydown_patched", True)
            except Exception:
                pass

        _COCOA_PATCHED = True
    except Exception:
        pass
    return _COCOA_PATCHED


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
                _sync_wkwebview_underpage_color(ns_window, color)
                changed = True
    except Exception:
        pass

    return changed


def _sync_wkwebview_underpage_color(ns_window: Any, color: Any) -> None:
    """Sync WKWebView `underPageBackgroundColor` so live resize/overscroll never flashes white in Dark Mode."""
    if ns_window is None or color is None:
        return
    try:
        root_view = ns_window.contentView() if hasattr(ns_window, "contentView") else None
    except Exception:
        root_view = None
    if root_view is None:
        return

    stack = [root_view]
    visited: set[int] = set()
    while stack:
        view = stack.pop()
        if view is None or id(view) in visited:
            continue
        visited.add(id(view))
        try:
            if hasattr(view, "setUnderPageBackgroundColor_"):
                view.setUnderPageBackgroundColor_(color)
        except Exception:
            pass
        try:
            subs = view.subviews() if hasattr(view, "subviews") else None
            if subs:
                for child in subs:
                    stack.append(child)
        except Exception:
            pass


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

            # Locate existing Edit submenu (if pywebview created a partial one without undo:/redo:)
            # and verify all 6 Responder-Chain selectors exist across the menu bar.
            existing_actions: set[str] = set()
            target_edit_menu = None
            for i in range(main_menu.numberOfItems()):
                sub = main_menu.itemAtIndex_(i).submenu()
                if sub is None:
                    continue
                sub_title = str(sub.title() or "").strip().lower()
                sub_actions: set[str] = set()
                for j in range(sub.numberOfItems()):
                    act = str(sub.itemAtIndex_(j).action() or "")
                    if act:
                        existing_actions.add(act)
                        sub_actions.add(act)
                if target_edit_menu is None and (
                    sub_title in ("edit", "编辑") or bool(sub_actions & _REQUIRED_EDIT_SELECTORS)
                ):
                    target_edit_menu = sub

            if _REQUIRED_EDIT_SELECTORS.issubset(existing_actions):
                result[0] = True
                return

            if target_edit_menu is None:
                edit_item = AppKit.NSMenuItem.alloc().init()
                edit_menu = AppKit.NSMenu.alloc().initWithTitle_("编辑")
                for entry in _REQUIRED_EDIT_ENTRIES:
                    if entry is None:
                        edit_menu.addItem_(AppKit.NSMenuItem.separatorItem())
                    else:
                        title, selector, key_eq = entry
                        mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, selector, key_eq)
                        mi.setTarget_(None)  # nil target -> First Responder (WKWebView)
                        edit_menu.addItem_(mi)
                edit_item.setSubmenu_(edit_menu)
                main_menu.addItem_(edit_item)
            else:
                # Prepend missing undo:/redo: at top of Edit menu, append any other missing selectors
                prepend_idx = 0
                added_top = False
                for entry in _REQUIRED_EDIT_ENTRIES:
                    if entry is None:
                        continue
                    title, selector, key_eq = entry
                    if selector in existing_actions:
                        continue
                    mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, selector, key_eq)
                    mi.setTarget_(None)
                    if selector in ("undo:", "redo:") and hasattr(target_edit_menu, "insertItem_atIndex_"):
                        target_edit_menu.insertItem_atIndex_(mi, prepend_idx)
                        prepend_idx += 1
                        added_top = True
                    else:
                        target_edit_menu.addItem_(mi)
                if added_top and hasattr(target_edit_menu, "insertItem_atIndex_"):
                    if target_edit_menu.numberOfItems() > prepend_idx:
                        target_edit_menu.insertItem_atIndex_(AppKit.NSMenuItem.separatorItem(), prepend_idx)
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


def install_macos_quit_handler(on_quit_requested: Callable[[], None]) -> bool:
    """Hook `applicationShouldTerminate:` so Cmd+Q / Menu Quit / Dock Quit bypass minimize-to-tray."""
    global _QUIT_HOOK_INSTALLED
    if sys.platform != "darwin":
        return False
    if on_quit_requested not in _QUIT_CALLBACKS:
        _QUIT_CALLBACKS.append(on_quit_requested)
    if _QUIT_HOOK_INSTALLED:
        return True

    def _hook() -> None:
        global _QUIT_HOOK_INSTALLED
        if _QUIT_HOOK_INSTALLED:
            return
        try:
            import AppKit  # type: ignore[import-not-found]
            import objc  # type: ignore[import-not-found]

            app = AppKit.NSApplication.sharedApplication()
            delegate = app.delegate() if app is not None else None
            if delegate is None:
                return
            cls = type(delegate)
            if not getattr(cls, "_runnote_quit_hooked", False):
                orig_method = getattr(cls, "applicationShouldTerminate_", None)

                def _fire_quit_callbacks() -> None:
                    for cb in list(_QUIT_CALLBACKS):
                        try:
                            cb()
                        except Exception:
                            pass

                if orig_method is not None:
                    sig = getattr(orig_method, "signature", b"L@:@")

                    def _wrapped_terminate(self, sender):
                        _fire_quit_callbacks()
                        return orig_method(self, sender)

                    setattr(
                        cls,
                        "applicationShouldTerminate_",
                        objc.selector(_wrapped_terminate, signature=sig),
                    )
                else:
                    sel_name = b"applicationShouldTerminate:"

                    def _fallback_terminate(self, sender):
                        _fire_quit_callbacks()
                        return 1  # NSTerminateNow

                    objc.classAddMethod(
                        cls,
                        sel_name,
                        objc.selector(_fallback_terminate, signature=b"L@:@"),
                    )
                setattr(cls, "_runnote_quit_hooked", True)
            _QUIT_HOOK_INSTALLED = True
        except Exception:
            pass

    call_on_main_thread(_hook)
    return _QUIT_HOOK_INSTALLED


def stop_macos_event_loop() -> None:
    """Stop Cocoa `NSApp.run()` cleanly and post a synthetic wakeup event so main loop unblocks immediately."""
    if sys.platform != "darwin":
        return

    def _stop() -> None:
        try:
            import AppKit  # type: ignore[import-not-found]

            app = AppKit.NSApplication.sharedApplication()
            if app is not None and app.isRunning():
                app.stop_(None)
                ev = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                    15,  # NSEventTypeApplicationDefined
                    (0.0, 0.0),
                    0,
                    0.0,
                    0,
                    None,
                    0,
                    0,
                    0,
                )
                if ev is not None:
                    app.postEvent_atStart_(ev, True)
        except Exception:
            pass
        try:
            from PyObjCTools import AppHelper  # type: ignore[import-not-found]

            AppHelper.stopEventLoop()
        except Exception:
            pass

    call_on_main_thread(_stop)


def install_macos_sleep_wake_observer(on_event: Callable[[str, float], None]) -> bool:
    """Observe macOS system sleep/wake and screen-lock notifications using wall-clock elapsed duration."""
    global _SLEEP_OBSERVER_TARGET
    if sys.platform != "darwin":
        return False
    if on_event not in _SLEEP_WAKE_CALLBACKS:
        _SLEEP_WAKE_CALLBACKS.append(on_event)
    if _SLEEP_OBSERVER_TARGET is not None:
        return True

    def _install() -> None:
        global _SLEEP_OBSERVER_TARGET
        if _SLEEP_OBSERVER_TARGET is not None:
            return
        try:
            import AppKit  # type: ignore[import-not-found]
            import Foundation  # type: ignore[import-not-found]
            import objc  # type: ignore[import-not-found]

            def _notify(kind: str, elapsed: float) -> None:
                for cb in list(_SLEEP_WAKE_CALLBACKS):
                    try:
                        cb(kind, elapsed)
                    except Exception:
                        pass

            class RunNoteMacSleepObserver(Foundation.NSObject):  # type: ignore[misc]
                @objc.IBAction
                def onWillSleep_(self, notification):
                    global _LAST_SLEEP_TS
                    _LAST_SLEEP_TS = time.time()
                    _notify("sleep", 0.0)

                @objc.IBAction
                def onDidWake_(self, notification):
                    global _LAST_SLEEP_TS
                    now = time.time()
                    elapsed = max(0.0, now - _LAST_SLEEP_TS) if _LAST_SLEEP_TS > 0 else 0.0
                    _LAST_SLEEP_TS = 0.0
                    _notify("wake", elapsed)

                @objc.IBAction
                def onScreenLocked_(self, notification):
                    _notify("screen_locked", 0.0)

            observer = RunNoteMacSleepObserver.alloc().init()
            ws = AppKit.NSWorkspace.sharedWorkspace()
            ws_nc = ws.notificationCenter() if ws is not None else None
            if ws_nc is not None:
                sleep_name = getattr(AppKit, "NSWorkspaceWillSleepNotification", "NSWorkspaceWillSleepNotification")
                wake_name = getattr(AppKit, "NSWorkspaceDidWakeNotification", "NSWorkspaceDidWakeNotification")
                ws_nc.addObserver_selector_name_object_(observer, "onWillSleep:", sleep_name, None)
                ws_nc.addObserver_selector_name_object_(observer, "onDidWake:", wake_name, None)

            dist_nc = Foundation.NSDistributedNotificationCenter.defaultCenter()
            if dist_nc is not None:
                dist_nc.addObserver_selector_name_object_(
                    observer,
                    "onScreenLocked:",
                    "com.apple.screenIsLocked",
                    None,
                )
            _SLEEP_OBSERVER_TARGET = observer
        except Exception:
            pass

    call_on_main_thread(_install)
    return _SLEEP_OBSERVER_TARGET is not None
