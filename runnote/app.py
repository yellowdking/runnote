"""Desktop launcher for 润记 (RunNote) using Edge WebView2 via pywebview + Win32 tray."""

from __future__ import annotations

import argparse
import atexit
import ctypes
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import __app_name__
from .api import RunNoteApi
from .vault import VaultManager, resolve_app_dir
from .win_dwm import apply_window_theme, get_webview_hwnd

TEMP_PREFIX = "RunNote_wv2_"


def resolve_web_dir() -> Path:
    """Resolve bundled `web/` folder for both PyInstaller onefile/onedir builds and dev runs."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "web"
        if candidate.is_dir():
            return candidate
    candidate = resolve_app_dir() / "web"
    if candidate.is_dir():
        return candidate
    return Path(__file__).resolve().parent.parent / "web"


def resolve_icon_path() -> Path | None:
    """Locate bundled runnote.ico for the Windows system tray."""
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "runnote.ico")
    app_dir = resolve_app_dir()
    candidates.extend(
        [
            app_dir / "runnote.ico",
            app_dir / "_internal" / "runnote.ico",
            app_dir / "build" / "runnote.ico",
        ]
    )
    for c in candidates:
        if c.is_file():
            return c
    return None


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        SYNCHRONIZE = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == 259
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def sweep_stale_webview_temps() -> None:
    """Remove leftover %TEMP%\\RunNote_wv2_<pid> folders from prior crashed runs."""
    temp_root = Path(tempfile.gettempdir())
    my_pid = os.getpid()
    for item in temp_root.glob(f"{TEMP_PREFIX}*"):
        if not item.is_dir():
            continue
        suffix = item.name[len(TEMP_PREFIX) :]
        pid_str = suffix.split("_")[0]
        try:
            pid = int(pid_str)
        except ValueError:
            pid = -1
        if pid == my_pid:
            continue
        if pid < 0 or not _pid_is_alive(pid):
            shutil.rmtree(item, ignore_errors=True)


def create_ephemeral_webview_dir() -> Path:
    path = Path(tempfile.gettempdir()) / f"{TEMP_PREFIX}{os.getpid()}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _bring_window_to_front(window) -> None:
    try:
        window.restore()
    except Exception:
        pass
    try:
        window.show()
    except Exception:
        pass
    if sys.platform == "win32":
        hwnd = get_webview_hwnd(window)
        if hwnd:
            try:
                user32 = ctypes.windll.user32
                user32.ShowWindow(ctypes.c_void_p(hwnd), 9)  # SW_RESTORE
                user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="润记 (RunNote)")
    parser.add_argument("--data-dir", type=str, default=None, help="Override sibling RunNoteConfig directory")
    parser.add_argument("--debug", action="store_true", help="Enable WebView2 developer tools")
    parser.add_argument("--no-tray", action="store_true", help="Disable Windows system tray & global hotkey")
    args = parser.parse_args(argv)

    sweep_stale_webview_temps()
    ephemeral_dir = create_ephemeral_webview_dir()

    # VaultManager.__init__ immediately creates sibling RunNoteConfig/ (and migrates legacy RunNoteData/)
    vault = VaultManager(data_dir=args.data_dir)
    api = RunNoteApi(vault)
    tray_state: dict = {
        "minimize_to_tray": False,
        "quitting": False,
        "closing_flushed": False,
        "tray": None,
        "last_size": (1280, 820),
    }
    cleaned = threading.Event()
    close_lock = threading.Lock()

    def _cleanup():
        if cleaned.is_set():
            return
        cleaned.set()
        tray = tray_state.get("tray")
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        api.shutdown()
        vault.force_clear_memory()
        shutil.rmtree(ephemeral_dir, ignore_errors=True)

    atexit.register(_cleanup)

    web_dir = resolve_web_dir()
    index_html = web_dir / "index.html"
    if not index_html.is_file():
        raise FileNotFoundError(f"找不到前端入口文件: {index_html}")

    import webview

    window = webview.create_window(
        title=__app_name__,
        url=str(index_html),
        js_api=api,
        width=1280,
        height=820,
        min_size=(960, 640),
        background_color="#F4F2EC",
        text_select=True,
    )
    api.attach_window(window)

    def _flush_frontend_save(timeout: float = 0.6) -> None:
        """Run frontend flush off the WinForms STA thread with a strict timeout."""
        done = threading.Event()

        def _invoke():
            try:
                window.evaluate_js("window.__runnoteFlushSave && window.__runnoteFlushSave()")
            except Exception:
                pass
            finally:
                done.set()

        t = threading.Thread(target=_invoke, daemon=True)
        t.start()
        done.wait(timeout=timeout)
        # Brief grace period for any in-flight save_note IPC call to finish
        time.sleep(0.05)

    def _capture_and_persist_window_size() -> None:
        try:
            w = getattr(window, "width", None) or tray_state["last_size"][0]
            h = getattr(window, "height", None) or tray_state["last_size"][1]
            if w and h and w >= 960 and h >= 640:
                tray_state["last_size"] = (int(w), int(h))
                api.persist_window_size(int(w), int(h))
        except Exception:
            pass

    def _finish_close_async() -> None:
        _flush_frontend_save(timeout=0.6)
        _capture_and_persist_window_size()
        tray = tray_state.get("tray")
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        try:
            window.destroy()
        except Exception:
            pass

    def _on_tray_show():
        _bring_window_to_front(window)

    def _on_tray_quick_capture():
        _bring_window_to_front(window)
        try:
            window.evaluate_js("window.__runnoteOpenQuickCapture && window.__runnoteOpenQuickCapture()")
        except Exception:
            pass

    def _on_tray_lock():
        _bring_window_to_front(window)
        try:
            window.evaluate_js(
                "window.dispatchEvent(new KeyboardEvent('keydown', { key: 'l', ctrlKey: true, bubbles: true }))"
            )
        except Exception:
            pass

    def _on_tray_quit():
        with close_lock:
            if tray_state["closing_flushed"]:
                return
            tray_state["quitting"] = True
            tray_state["closing_flushed"] = True
        threading.Thread(target=_finish_close_async, daemon=True).start()

    def _handle_tray_settings(minimize_to_tray: bool, hotkey: str) -> dict:
        tray_state["minimize_to_tray"] = bool(minimize_to_tray)
        tray = tray_state.get("tray")
        if tray is not None and hotkey:
            return tray.update_hotkey(hotkey)
        return {"ok": True, "hotkey": hotkey}

    api.set_tray_callback(_handle_tray_settings)

    def _on_resized(width, height):
        try:
            if width and height and int(width) >= 960 and int(height) >= 640:
                tray_state["last_size"] = (int(width), int(height))
        except Exception:
            pass

    def _on_closing():
        # Never call window.evaluate_js() synchronously on the WinForms STA UI thread!
        with close_lock:
            if tray_state["closing_flushed"]:
                return True
            if not tray_state["quitting"] and tray_state["minimize_to_tray"] and tray_state.get("tray") is not None:
                try:
                    window.hide()
                except Exception:
                    pass
                threading.Thread(
                    target=lambda: (_flush_frontend_save(timeout=0.6), _capture_and_persist_window_size()),
                    daemon=True,
                ).start()
                return False
            tray_state["quitting"] = True
            tray_state["closing_flushed"] = True
        threading.Thread(target=_finish_close_async, daemon=True).start()
        return False

    window.events.resized += _on_resized
    window.events.closing += _on_closing

    def _on_shown_or_loaded():
        hwnd = get_webview_hwnd(window)
        if hwnd:
            apply_window_theme(hwnd, api._current_theme)
        # Apply saved window size once unlocked if available
        if vault.is_unlocked:
            try:
                cfg = vault.get_config()
                sw = int(cfg.get("windowWidth") or 1280)
                sh = int(cfg.get("windowHeight") or 820)
                if 960 <= sw <= 2560 and 640 <= sh <= 1600 and (sw != 1280 or sh != 820):
                    window.resize(sw, sh)
            except Exception:
                pass

    window.events.shown += _on_shown_or_loaded
    window.events.loaded += _on_shown_or_loaded

    if sys.platform == "win32" and not args.no_tray:
        try:
            from .tray import RunNoteTray

            tray_state["tray"] = RunNoteTray(
                icon_path=resolve_icon_path(),
                on_show=_on_tray_show,
                on_quick_capture=_on_tray_quick_capture,
                on_lock=_on_tray_lock,
                on_quit=_on_tray_quit,
                hotkey="Ctrl+Alt+N",
                auto_start=True,
            )
        except Exception:
            tray_state["tray"] = None

    try:
        webview.start(
            gui="edgechromium",
            http_server=True,
            debug=args.debug,
            private_mode=True,
            storage_path=str(ephemeral_dir),
        )
    finally:
        _cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
