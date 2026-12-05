"""Desktop launcher for 润记 (RunNote) across Windows (Edge WebView2) and macOS (Cocoa WKWebView)."""

from __future__ import annotations

import argparse
import atexit
import ctypes
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import __app_name__
from .api import RunNoteApi
from .mac_window import (
    activate_macos_window,
    apply_macos_window_theme,
    call_on_main_thread,
    ensure_macos_edit_menu,
    install_macos_dock_reopen_handler,
    install_macos_quit_handler,
    install_macos_sleep_wake_observer,
    stop_macos_event_loop,
)
from .vault import VaultManager, resolve_app_dir
from .win_dwm import apply_window_theme, get_webview_hwnd

TEMP_PREFIX = "RunNote_wv2_"
STALE_TEMP_PREFIXES: tuple[str, ...] = (
    "RunNote_wv2_",
    "RunNote_sync_",
    "RunNote_send_",
    "RunNote_recv_",
    "RunNote_pull_",
    "RunNote_prof_",
    "RunNote_burn_",
    "RunNote_pdf_",
)
_ZERO_WIPE_CHUNK = b"\x00" * 65536
_MAX_WIPE_FILE_BYTES = 64 * 1024 * 1024


def resolve_web_dir() -> Path:
    """Resolve bundled `web/` folder for PyInstaller onefile/onedir/.app builds and dev runs."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "web"
        if candidate.is_dir():
            return candidate
    app_dir = resolve_app_dir()
    for candidate in (
        app_dir / "web",
        app_dir.parent / "Resources" / "web",
        app_dir.parent / "Frameworks" / "web",
    ):
        if candidate.is_dir():
            return candidate
    return Path(__file__).resolve().parent.parent / "web"


def resolve_icon_path() -> Path | None:
    """Locate bundled tray icon (`runnote.ico` on Windows, monochrome `runnote_tray.png` on macOS)."""
    names = ("runnote_tray.png",) if sys.platform == "darwin" else ("runnote.ico",)
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    app_dir = resolve_app_dir()
    for name in names:
        if meipass:
            candidates.append(Path(meipass) / name)
        candidates.extend(
            [
                app_dir / name,
                app_dir / "_internal" / name,
                app_dir.parent / "Resources" / name,
                app_dir.parent / "Frameworks" / name,
                app_dir / "build" / name,
            ]
        )
    for c in candidates:
        if c.is_file():
            return c
    return None


def _raise_posix_nofile_limit(target_soft: int = 4096) -> int | None:
    """Raise POSIX soft RLIMIT_NOFILE (default 256 in macOS Finder apps) up to `min(hard, target_soft)`."""
    if sys.platform == "win32":
        return None
    try:
        import resource  # type: ignore[import-not-found]

        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        inf = getattr(resource, "RLIM_INFINITY", -1)
        desired = target_soft if (hard < 0 or hard == inf) else min(hard, target_soft)
        if soft < desired:
            resource.setrlimit(resource.RLIMIT_NOFILE, (desired, hard))
            return int(desired)
        return int(soft)
    except Exception:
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
    except PermissionError:
        return True
    except OSError:
        return False


def _secure_wipe_file(file_path: Path) -> None:
    """Best-effort zero-overwrite and unlink of a single stale temporary file."""
    try:
        if file_path.is_symlink() or not file_path.is_file():
            file_path.unlink(missing_ok=True)
            return
        try:
            os.chmod(file_path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        size = min(file_path.stat().st_size, _MAX_WIPE_FILE_BYTES)
        if size > 0:
            with open(file_path, "r+b") as f:
                remaining = size
                while remaining > 0:
                    step = min(len(_ZERO_WIPE_CHUNK), remaining)
                    f.write(_ZERO_WIPE_CHUNK[:step])
                    remaining -= step
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
    except OSError:
        pass
    try:
        file_path.unlink(missing_ok=True)
    except OSError:
        pass


def _secure_remove_path(target: Path) -> None:
    """Securely wipe files inside a stale temp directory/file before removal."""
    try:
        if target.is_symlink() or target.is_file():
            _secure_wipe_file(target)
            return
        if not target.is_dir():
            return
        for root_str, _dirs, files in os.walk(target, topdown=False):
            root_p = Path(root_str)
            for fn in files:
                _secure_wipe_file(root_p / fn)
    except OSError:
        pass
    shutil.rmtree(target, ignore_errors=True)


def sweep_stale_webview_temps(temp_root: Path | None = None) -> None:
    """Securely wipe leftover `RunNote_{wv2,sync,send,recv,pull,prof,burn,pdf}_<pid>*` items from dead runs."""
    root = Path(temp_root) if temp_root is not None else Path(tempfile.gettempdir())
    my_pid = os.getpid()
    now_ts = time.time()
    for prefix in STALE_TEMP_PREFIXES:
        for item in root.glob(f"{prefix}*"):
            suffix = item.name[len(prefix) :]
            pid_token = suffix.split("_", 1)[0].split(".", 1)[0]
            try:
                pid = int(pid_token)
            except ValueError:
                pid = -1
            if pid == my_pid:
                continue
            if pid > 0:
                if not _pid_is_alive(pid):
                    _secure_remove_path(item)
            else:
                try:
                    if now_ts - item.stat().st_mtime > 21600:
                        _secure_remove_path(item)
                except OSError:
                    pass


def create_ephemeral_webview_dir() -> Path:
    path = Path(tempfile.gettempdir()) / f"{TEMP_PREFIX}{os.getpid()}"
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def _ui_call(fn) -> None:
    """Dispatch window mutations onto Cocoa main thread on macOS; call directly elsewhere."""
    if sys.platform == "darwin":
        call_on_main_thread(fn)
    else:
        try:
            fn()
        except Exception:
            pass


def _bring_window_to_front(window) -> None:
    if sys.platform == "darwin":
        activate_macos_window(window)
        return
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


def run_self_test() -> int:
    """Headless startup & packaging self-test (imports, vault crypto roundtrip, synctool probe)."""
    import cryptography  # noqa: F401
    import pypdfium2 as pdfium  # noqa: F401
    import webview  # noqa: F401

    from . import lan_scan, ocr_client, pdf_tools, qr_codec, tray  # noqa: F401
    from .sync_engine import SyncEngine

    if sys.platform == "darwin":
        import AppKit  # type: ignore[import-not-found]  # noqa: F401
        import WebKit  # type: ignore[import-not-found]  # noqa: F401
        from PyObjCTools import AppHelper  # type: ignore[import-not-found]  # noqa: F401

    web_dir = resolve_web_dir()
    if not (web_dir / "index.html").is_file():
        raise RuntimeError(f"Missing bundled frontend index.html in {web_dir}")

    fast_kdf = {
        "algorithm": "argon2id",
        "memory_cost": 8192,
        "iterations": 1,
        "lanes": 1,
        "key_len": 32,
    }
    with tempfile.TemporaryDirectory(prefix="RunNote_selftest_") as tmp:
        vm = VaultManager(data_dir=Path(tmp) / "vault", kdf_params=fast_kdf)
        vm.init_vault(mode="local", password="")
        note, _ = vm.create_note({"type": "text", "title": "SelfTest", "content": {"html": "<p>ok</p>"}})
        loaded = vm.get_note(note["id"])
        if loaded.get("title") != "SelfTest":
            raise RuntimeError("Vault note roundtrip mismatch")
        vm.set_or_change_password("", "pass1234")
        vm.lock()
        vm.unlock("pass1234")
        bak_path = Path(tmp) / "test.rnbak"
        if vm.export_backup(bak_path) < 1 or not bak_path.is_file():
            raise RuntimeError("Backup export failed")

        engine = SyncEngine(vm)
        bin_path = engine.bin_path
        if getattr(sys, "frozen", False) and bin_path is None:
            raise RuntimeError("Bundled synctool binary missing in frozen package")
        if bin_path is not None:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
            proc = subprocess.run(
                [str(bin_path), "version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                creationflags=creationflags,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"synctool version check failed: rc={proc.returncode}")
        engine.close()
        vm.force_clear_memory()

    print("SELF_TEST_OK", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="润记 (RunNote)")
    parser.add_argument("--data-dir", type=str, default=None, help="Override data directory")
    parser.add_argument("--debug", action="store_true", help="Enable WebView developer tools")
    parser.add_argument("--no-tray", action="store_true", help="Disable system tray & global hotkey")
    parser.add_argument("--self-test", action="store_true", help="Run headless self-test and exit")
    args = parser.parse_args(argv)

    _raise_posix_nofile_limit(4096)

    if args.self_test:
        return run_self_test()

    sweep_stale_webview_temps()
    ephemeral_dir = create_ephemeral_webview_dir()

    vault = VaultManager(data_dir=args.data_dir)
    api = RunNoteApi(vault)
    tray_state: dict = {
        "minimize_to_tray": False,
        "quitting": False,
        "closing_flushed": False,
        "tray": None,
        "tray_started": False,
        "size_restored": False,
        "last_size": (1280, 820),
    }
    cleaned = threading.Event()
    close_lock = threading.Lock()
    lock_guard = threading.Lock()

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
        _secure_remove_path(ephemeral_dir)

    atexit.register(_cleanup)

    prev_signals: dict[int, object] = {}
    if threading.current_thread() is threading.main_thread():
        def _on_signal(signum, _frame):
            with close_lock:
                tray_state["quitting"] = True
                tray_state["closing_flushed"] = True
            _cleanup()
            if sys.platform == "darwin":
                stop_macos_event_loop()
            raise SystemExit(128 + int(signum))

        for sig_name in ("SIGTERM", "SIGINT", "SIGHUP"):
            sig_num = getattr(signal, sig_name, None)
            if sig_num is None:
                continue
            try:
                prev_signals[sig_num] = signal.getsignal(sig_num)
                signal.signal(sig_num, _on_signal)
            except (OSError, ValueError):
                pass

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

    def _flush_frontend_save(timeout: float = 1.5) -> None:
        """Await frontend async save Promise off the UI thread with a strict timeout."""
        done = threading.Event()

        def _on_settled(_result=None) -> None:
            done.set()

        def _invoke() -> None:
            try:
                window.evaluate_js(
                    "Promise.resolve(window.__runnoteFlushSave ? window.__runnoteFlushSave() : true)",
                    callback=_on_settled,
                )
            except TypeError:
                try:
                    window.evaluate_js("window.__runnoteFlushSave && window.__runnoteFlushSave()")
                except Exception:
                    pass
                done.set()
            except Exception:
                done.set()

        t = threading.Thread(target=_invoke, daemon=True)
        t.start()
        done.wait(timeout=timeout)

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
        _flush_frontend_save(timeout=1.5)
        _capture_and_persist_window_size()
        tray = tray_state.get("tray")
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        _ui_call(window.destroy)
        if sys.platform == "darwin":
            stop_macos_event_loop()

    def _on_tray_show():
        _bring_window_to_front(window)

    def _on_tray_quick_capture():
        _bring_window_to_front(window)
        try:
            window.evaluate_js("window.__runnoteOpenQuickCapture && window.__runnoteOpenQuickCapture()")
        except Exception:
            pass

    def _lock_vault_safely(bring_front_if_no_password: bool = False) -> None:
        if not lock_guard.acquire(blocking=False):
            return
        try:
            has_password = False
            try:
                st = vault.status()
                has_password = st.get("authMode") == "password" or bool(st.get("hasPassword"))
            except Exception:
                has_password = False

            if vault.is_unlocked and has_password:
                _flush_frontend_save(timeout=0.4)
                try:
                    api.lock_vault()
                except Exception:
                    pass
                try:
                    window.evaluate_js("window.__runnoteLock && window.__runnoteLock();")
                except Exception:
                    pass
            else:
                if bring_front_if_no_password:
                    _bring_window_to_front(window)
                try:
                    window.evaluate_js("window.__runnoteLock && window.__runnoteLock();")
                except Exception:
                    pass
        finally:
            lock_guard.release()

    def _on_tray_lock():
        _lock_vault_safely(bring_front_if_no_password=True)

    def _on_macos_sleep_or_lock(event_kind: str, elapsed_sec: float) -> None:
        if not vault.is_unlocked:
            return
        try:
            st = vault.status()
            if not (st.get("authMode") == "password" or bool(st.get("hasPassword"))):
                return
            cfg = vault.get_config()
            idle_min = int(cfg.get("idleLockMin") or 0)
        except Exception:
            return
        if idle_min <= 0:
            return
        if event_kind == "screen_locked" or (event_kind == "wake" and elapsed_sec >= idle_min * 60.0):
            threading.Thread(target=_lock_vault_safely, daemon=True).start()

    def _mark_macos_quitting() -> None:
        with close_lock:
            tray_state["quitting"] = True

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
        with close_lock:
            if tray_state["closing_flushed"]:
                return True
            if not tray_state["quitting"] and tray_state["minimize_to_tray"] and tray_state.get("tray") is not None:
                _ui_call(window.hide)
                threading.Thread(
                    target=lambda: (_flush_frontend_save(timeout=1.5), _capture_and_persist_window_size()),
                    daemon=True,
                ).start()
                return False
            tray_state["quitting"] = True
            tray_state["closing_flushed"] = True
        threading.Thread(target=_finish_close_async, daemon=True).start()
        return False

    window.events.resized += _on_resized
    window.events.closing += _on_closing

    def _start_macos_tray_once() -> None:
        if sys.platform != "darwin" or args.no_tray or tray_state["tray_started"]:
            return
        tray_state["tray_started"] = True
        try:
            from .tray import RunNoteTray

            init_hk = "Ctrl+Alt+N"
            if vault.is_unlocked:
                try:
                    cfg = vault.get_config()
                    tray_state["minimize_to_tray"] = bool(cfg.get("minimizeToTray", False))
                    init_hk = str(cfg.get("quickCaptureHotkey") or "Ctrl+Alt+N")
                except Exception:
                    pass
            tray_state["tray"] = RunNoteTray(
                icon_path=resolve_icon_path(),
                on_show=_on_tray_show,
                on_quick_capture=_on_tray_quick_capture,
                on_lock=_on_tray_lock,
                on_quit=_on_tray_quit,
                hotkey=init_hk,
                auto_start=True,
            )
        except Exception:
            tray_state["tray"] = None

    def _on_shown_or_loaded():
        if sys.platform == "win32":
            hwnd = get_webview_hwnd(window)
            if hwnd:
                apply_window_theme(hwnd, api._current_theme)
            from .voice_client import enable_windows_webview2_microphone

            enable_windows_webview2_microphone(window)
        elif sys.platform == "darwin":
            apply_macos_window_theme(window, api._current_theme)
            ensure_macos_edit_menu()
            install_macos_dock_reopen_handler(lambda: _bring_window_to_front(window))
            install_macos_quit_handler(_mark_macos_quitting)
            install_macos_sleep_wake_observer(_on_macos_sleep_or_lock)
            _start_macos_tray_once()

        if not tray_state["size_restored"] and vault.is_unlocked:
            tray_state["size_restored"] = True
            try:
                cfg = vault.get_config()
                sw = int(cfg.get("windowWidth") or 1280)
                sh = int(cfg.get("windowHeight") or 820)
                if 960 <= sw <= 2560 and 640 <= sh <= 1600 and (sw != 1280 or sh != 820):
                    _ui_call(lambda: window.resize(sw, sh))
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

    gui_backend = "edgechromium" if sys.platform == "win32" else ("cocoa" if sys.platform == "darwin" else None)

    try:
        webview.start(
            gui=gui_backend,
            http_server=True,
            debug=args.debug,
            private_mode=True,
            storage_path=str(ephemeral_dir),
        )
    finally:
        for sig_num, prev_handler in prev_signals.items():
            try:
                signal.signal(sig_num, prev_handler)  # type: ignore[arg-type]
            except (OSError, ValueError, TypeError):
                pass
        _cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
