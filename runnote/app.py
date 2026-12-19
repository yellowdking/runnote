"""Desktop launcher for 润记 (RunNote) across Windows (Edge WebView2) and macOS (Cocoa WKWebView)."""

from __future__ import annotations

import argparse
import atexit
import ctypes
import hashlib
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
    clamp_macos_window_size,
    enable_macos_wkwebview_microphone,
    ensure_macos_edit_menu,
    install_macos_dock_reopen_handler,
    install_macos_quit_handler,
    install_macos_sleep_wake_observer,
    patch_pywebview_cocoa,
    stop_macos_event_loop,
)
from .vault import VaultManager, resolve_app_dir
from .win_dwm import apply_webview_window_theme, apply_window_theme, call_on_winforms_ui, get_webview_hwnd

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
    "RunNote_doc_",
    "RunNote_ocr_",
)
WEBVIEW_LOCALIZATION: dict[str, str] = {
    "global.quitConfirmation": "确定要退出润记吗？",
    "global.ok": "确定",
    "global.quit": "退出",
    "global.cancel": "取消",
    "global.saveFile": "保存文件",
    "cocoa.menu.about": "关于润记",
    "cocoa.menu.services": "服务",
    "cocoa.menu.view": "视图",
    "cocoa.menu.edit": "编辑",
    "cocoa.menu.window": "窗口",
    "cocoa.menu.help": "帮助",
    "cocoa.menu.hide": "隐藏润记",
    "cocoa.menu.hideOthers": "隐藏其他",
    "cocoa.menu.showAll": "全部显示",
    "cocoa.menu.quit": "退出润记",
}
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
        app_dir / "_internal" / "web",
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


_WIN32_KERNEL32 = None


def _get_win32_kernel32():
    global _WIN32_KERNEL32
    if _WIN32_KERNEL32 is None:
        import ctypes.wintypes as wt

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.OpenProcess.restype = wt.HANDLE
        k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        k32.GetExitCodeProcess.restype = wt.BOOL
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL
        _WIN32_KERNEL32 = k32
    return _WIN32_KERNEL32


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes.wintypes as wt

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        k32 = _get_win32_kernel32()
        ctypes.set_last_error(0)
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            exit_code = wt.DWORD(0)
            if k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == 259
            return True
        finally:
            k32.CloseHandle(handle)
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


def _ui_call(fn, window=None) -> None:
    """Dispatch window mutations onto Cocoa/WinForms UI thread without blocking background callers."""
    if sys.platform == "darwin":
        call_on_main_thread(fn)
    elif sys.platform == "win32" and window is not None:
        call_on_winforms_ui(window, fn)
    else:
        try:
            fn()
        except Exception:
            pass


def _bring_win32_hwnd_to_front(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd_p = ctypes.c_void_p(hwnd)
        if user32.IsIconic(hwnd_p):
            user32.ShowWindow(hwnd_p, 9)  # SW_RESTORE
        else:
            user32.ShowWindow(hwnd_p, 5)  # SW_SHOW

        fg_hwnd = user32.GetForegroundWindow()
        cur_tid = int(kernel32.GetCurrentThreadId())
        fg_tid = int(user32.GetWindowThreadProcessId(ctypes.c_void_p(fg_hwnd), None)) if fg_hwnd else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(wt.DWORD(fg_tid), wt.DWORD(cur_tid), wt.BOOL(True)))
        try:
            user32.BringWindowToTop(hwnd_p)
            user32.SetForegroundWindow(hwnd_p)
        finally:
            if attached:
                user32.AttachThreadInput(wt.DWORD(fg_tid), wt.DWORD(cur_tid), wt.BOOL(False))
    except Exception:
        pass


def _bring_window_to_front(window) -> None:
    if sys.platform == "darwin":
        activate_macos_window(window)
        return
    if sys.platform == "win32" and getattr(window, "native", None) is not None:
        def _do_show_win32() -> None:
            native = getattr(window, "native", None)
            if native is not None:
                try:
                    native.Show()
                except Exception:
                    pass
                try:
                    # FormWindowState: Normal=0, Minimized=1, Maximized=2; preserve Maximized!
                    if int(getattr(native, "WindowState", 0)) == 1:
                        native.WindowState = 0
                except Exception:
                    pass
                try:
                    native.Activate()
                except Exception:
                    pass
            hwnd = get_webview_hwnd(window)
            if hwnd:
                _bring_win32_hwnd_to_front(hwnd)

        if call_on_winforms_ui(window, _do_show_win32):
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
            _bring_win32_hwnd_to_front(hwnd)


def should_auto_lock_idle(unlocked: bool, has_password: bool, idle_min: int, elapsed_sec: float) -> bool:
    """Return True iff password-protected unlocked vault has exceeded its idle timeout."""
    try:
        mins = int(idle_min or 0)
        elapsed = float(elapsed_sec)
    except (TypeError, ValueError):
        return False
    return bool(unlocked and has_password and mins > 0 and elapsed >= mins * 60.0)


def _acquire_win32_single_instance(data_dir: Path) -> tuple[str, int | None, bool]:
    """Acquire per-vault Win32 single-instance mutex; wake existing tray instance if already running."""
    inst_id = hashlib.sha256(str(data_dir).lower().encode("utf-8")).hexdigest()[:16]
    if sys.platform != "win32":
        return inst_id, None, False
    try:
        import ctypes.wintypes as wt

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
        k32.CreateMutexW.restype = wt.HANDLE
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL

        ctypes.set_last_error(0)
        handle = k32.CreateMutexW(None, False, f"Local\\RunNote_SingleInstance_{inst_id}")
        last_err = ctypes.get_last_error()
        if handle and last_err == 183:  # ERROR_ALREADY_EXISTS
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.AllowSetForegroundWindow.argtypes = [wt.DWORD]
                user32.AllowSetForegroundWindow.restype = wt.BOOL
                user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
                user32.RegisterWindowMessageW.restype = wt.UINT
                user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
                user32.PostMessageW.restype = wt.BOOL
                user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY
                msg_id = int(user32.RegisterWindowMessageW(f"RunNote_Show_{inst_id}"))
                if msg_id:
                    user32.PostMessageW(0xFFFF, msg_id, 0, 0)  # HWND_BROADCAST
            except Exception:
                pass
            try:
                k32.CloseHandle(handle)
            except Exception:
                pass
            return inst_id, None, True
        return inst_id, int(handle) if handle else None, False
    except Exception:
        return inst_id, None, False


def run_self_test() -> int:
    """Headless startup & packaging self-test (imports, vault crypto roundtrip, synctool probe)."""
    import cryptography  # noqa: F401
    import cv2  # noqa: F401
    import onnxruntime  # noqa: F401
    import pypdfium2 as pdfium  # noqa: F401
    import rapidocr  # noqa: F401
    import webview  # noqa: F401

    from . import (  # noqa: F401
        domains,
        lan_scan,
        ocr_client,
        office_codec,
        office_legacy,
        pdf_tools,
        qr_codec,
        sync_room_bridge,
        tray,
        voice_client,
    )
    from .sync_engine import SyncEngine

    if sys.platform == "darwin":
        import AppKit  # type: ignore[import-not-found]  # noqa: F401
        import WebKit  # type: ignore[import-not-found]  # noqa: F401
        from PyObjCTools import AppHelper  # type: ignore[import-not-found]  # noqa: F401

    web_dir = resolve_web_dir()
    if not (web_dir / "index.html").is_file():
        raise RuntimeError(f"Missing bundled frontend index.html in {web_dir}")
    if not (web_dir / "quick_capture.html").is_file():
        raise RuntimeError(f"Missing bundled frontend quick_capture.html in {web_dir}")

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

    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("RunNote.Desktop.App")
        except Exception:
            pass

    sweep_stale_webview_temps()
    ephemeral_dir = create_ephemeral_webview_dir()

    vault = VaultManager(data_dir=args.data_dir)
    inst_id = ""
    mutex_handle: int | None = None
    if sys.platform == "win32" and not args.no_tray:
        inst_id, mutex_handle, already_running = _acquire_win32_single_instance(vault.data_dir)
        if already_running:
            _secure_remove_path(ephemeral_dir)
            return 0

    api = RunNoteApi(vault)
    tray_state: dict = {
        "minimize_to_tray": True,
        "quitting": False,
        "closing_flushed": False,
        "backgrounded": False,
        "tray": None,
        "tray_started": False,
        "size_restored": False,
        "last_size": (1280, 820),
        "instance_mutex": mutex_handle,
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
        mtx = tray_state.get("instance_mutex")
        if mtx and sys.platform == "win32":
            tray_state["instance_mutex"] = None
            try:
                _get_win32_kernel32().CloseHandle(ctypes.c_void_p(int(mtx)))
            except Exception:
                pass

    atexit.register(_cleanup)

    prev_signals: dict[int, object] = {}
    if threading.current_thread() is threading.main_thread():
        def _on_signal(signum, _frame):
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

    if sys.platform == "darwin":
        patch_pywebview_cocoa()

    window = webview.create_window(
        title=__app_name__,
        url=str(index_html),
        js_api=api,
        width=1280,
        height=820,
        min_size=(960, 640),
        background_color="#DCE5E6",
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
            if sys.platform == "darwin":
                w, h = tray_state["last_size"]
            else:
                w = getattr(window, "width", None) or tray_state["last_size"][0]
                h = getattr(window, "height", None) or tray_state["last_size"][1]
            if w and h and int(w) >= 960 and int(h) >= 640:
                tray_state["last_size"] = (int(w), int(h))
                api.persist_window_size(int(w), int(h))
        except Exception:
            pass

    def _finish_close_async() -> None:
        _flush_frontend_save(timeout=1.5)
        _capture_and_persist_window_size()
        if sys.platform == "darwin":
            try:
                window.clear_cookies()
            except Exception:
                pass
        tray = tray_state.get("tray")
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        api.quick_capture_destroy()
        _ui_call(window.destroy, window)
        if sys.platform == "darwin":
            stop_macos_event_loop()

    def _vault_has_password() -> bool:
        try:
            st = vault.status()
            return st.get("authMode") == "password" or bool(st.get("hasPassword"))
        except Exception:
            return False

    def _should_lock_on_minimize() -> bool:
        if not vault.is_unlocked or not _vault_has_password():
            return False
        try:
            return bool(vault.get_config().get("lockOnMinimize", False))
        except Exception:
            return False

    def _notify_frontend_lock_async() -> None:
        def _run() -> None:
            try:
                window.evaluate_js("window.__runnoteLock && window.__runnoteLock();")
            except Exception:
                pass

        threading.Thread(target=_run, name="RunNoteLockUiNotify", daemon=True).start()

    def _hide_window_to_tray() -> bool:
        tray = tray_state.get("tray")
        if tray is None or not tray.ensure_visible():
            return False
        tray_state["backgrounded"] = True
        _capture_and_persist_window_size()
        if sys.platform == "darwin":
            try:
                window.hide()
            except Exception:
                pass
        elif sys.platform == "win32" and getattr(window, "native", None) is not None:
            call_on_winforms_ui(window, lambda: window.native.Hide(), always_defer=True)
        else:
            _ui_call(window.hide, window)

        def _after_hide() -> None:
            _flush_frontend_save(timeout=1.5)
            if _should_lock_on_minimize():
                _lock_vault_safely(skip_js_flush=True)

        threading.Thread(target=_after_hide, daemon=True).start()
        return True

    def _on_tray_show():
        tray_state["backgrounded"] = False
        _bring_window_to_front(window)
        if not vault.is_unlocked and _vault_has_password():
            _notify_frontend_lock_async()

    def _on_tray_hide():
        _hide_window_to_tray()

    def _on_tray_quick_capture():
        api.trigger_global_quick_capture(bring_main_front_fn=_on_tray_show)

    def _lock_vault_safely(bring_front_if_no_password: bool = False, *, skip_js_flush: bool = False) -> None:
        if not lock_guard.acquire(blocking=False):
            return
        try:
            has_password = _vault_has_password()

            if vault.is_unlocked and has_password:
                if not skip_js_flush:
                    _flush_frontend_save(timeout=1.5)
                try:
                    api.lock_vault()
                except Exception:
                    pass
                if sys.platform == "darwin":
                    try:
                        window.clear_cookies()
                    except Exception:
                        pass
                _notify_frontend_lock_async()
            else:
                if bring_front_if_no_password:
                    _bring_window_to_front(window)
                _notify_frontend_lock_async()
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

    def _on_win32_session_lock() -> None:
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
    api.set_hide_to_tray_callback(_hide_window_to_tray)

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
            should_hide = not tray_state["quitting"] and bool(tray_state["minimize_to_tray"])
        if should_hide and _hide_window_to_tray():
            return False
        with close_lock:
            if tray_state["closing_flushed"]:
                return True
            tray_state["quitting"] = True
            tray_state["closing_flushed"] = True
        threading.Thread(target=_finish_close_async, daemon=True).start()
        return False

    def _on_minimized():
        tray_state["backgrounded"] = True

        def _after_min() -> None:
            _flush_frontend_save(timeout=1.2)
            if _should_lock_on_minimize():
                _lock_vault_safely(skip_js_flush=True)

        threading.Thread(target=_after_min, daemon=True).start()

    def _on_restored():
        tray_state["backgrounded"] = False
        if not vault.is_unlocked and _vault_has_password():
            _notify_frontend_lock_async()

    window.events.resized += _on_resized
    window.events.closing += _on_closing
    window.events.minimized += _on_minimized
    window.events.restored += _on_restored

    def _idle_watchdog_loop() -> None:
        while not cleaned.wait(3.0):
            if tray_state["quitting"] or not vault.is_unlocked:
                continue
            try:
                if not _vault_has_password():
                    continue
                idle_min = int(vault.get_config().get("idleLockMin") or 0)
            except Exception:
                continue
            elapsed = time.monotonic() - api.last_activity_mono
            if should_auto_lock_idle(vault.is_unlocked, True, idle_min, elapsed):
                _lock_vault_safely(skip_js_flush=bool(tray_state.get("backgrounded")))

    threading.Thread(target=_idle_watchdog_loop, name="RunNoteIdleWatchdog", daemon=True).start()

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
                    tray_state["minimize_to_tray"] = bool(cfg.get("minimizeToTray", True))
                    init_hk = str(cfg.get("quickCaptureHotkey") or "Ctrl+Alt+N")
                except Exception:
                    pass
            tray_state["tray"] = RunNoteTray(
                icon_path=resolve_icon_path(),
                on_show=_on_tray_show,
                on_hide=_on_tray_hide,
                on_quick_capture=_on_tray_quick_capture,
                on_lock=_on_tray_lock,
                on_quit=_on_tray_quit,
                hotkey=init_hk,
                auto_start=True,
            )
            api.attach_tray(tray_state["tray"])
        except Exception:
            tray_state["tray"] = None

    def _on_shown_or_loaded():
        if sys.platform == "win32":
            apply_webview_window_theme(window)
            from .voice_client import enable_windows_webview2_microphone

            enable_windows_webview2_microphone(window)
        elif sys.platform == "darwin":
            patch_pywebview_cocoa()
            apply_macos_window_theme(window, "light")
            enable_macos_wkwebview_microphone(window)
            ensure_macos_edit_menu()
            install_macos_dock_reopen_handler(_on_tray_show)
            install_macos_quit_handler(_mark_macos_quitting)
            install_macos_sleep_wake_observer(_on_macos_sleep_or_lock)
            _start_macos_tray_once()

        if not tray_state["size_restored"] and vault.is_unlocked:
            tray_state["size_restored"] = True
            try:
                cfg = vault.get_config()
                sw = int(cfg.get("windowWidth") or 1280)
                sh = int(cfg.get("windowHeight") or 820)
                if 960 <= sw <= 2560 and 640 <= sh <= 1600:
                    cw, ch = clamp_macos_window_size(sw, sh)
                    if cw != 1280 or ch != 820:
                        tray_state["last_size"] = (cw, ch)
                        _ui_call(lambda: window.resize(cw, ch), window)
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
                on_hide=_on_tray_hide,
                on_quick_capture=_on_tray_quick_capture,
                on_lock=_on_tray_lock,
                on_quit=_on_tray_quit,
                on_session_lock=_on_win32_session_lock,
                instance_id=inst_id,
                hotkey="Ctrl+Alt+N",
                auto_start=True,
            )
            api.attach_tray(tray_state["tray"])
        except Exception:
            tray_state["tray"] = None

    gui_backend = "edgechromium" if sys.platform == "win32" else ("cocoa" if sys.platform == "darwin" else None)
    win_icon = resolve_icon_path() if sys.platform == "win32" else None

    try:
        webview.start(
            gui=gui_backend,
            http_server=True,
            debug=args.debug,
            private_mode=True,
            storage_path=str(ephemeral_dir),
            localization=WEBVIEW_LOCALIZATION,
            icon=str(win_icon) if win_icon is not None else None,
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
