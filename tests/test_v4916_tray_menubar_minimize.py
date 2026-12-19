"""Regression suite for RunNote Desktop v4.9.16:
- `minimizeToTray` defaults to `True` with one-time upgrade migration (`trayDefaultMigrated`), while explicit `False` persists.
- `RunNoteApi.minimize_to_tray()` invokes registered hide callback and falls back to `window.minimize()`.
- `RunNoteTray` supports `on_hide`, `MENU_HIDE`, `WM_APP_ENSURE_ICON`, `ensure_visible()`, and Windows single-instance wakeup.
- `call_on_winforms_ui(..., always_defer=True)` queues `BeginInvoke` even when `InvokeRequired` is `False`, and `_bring_window_to_front` preserves `Maximized` (`2`) while restoring `Minimized` (`1`) -> `0`.
- Minimalist topbar `#btn-hide-tray` button, pure LF line endings, file size/line caps, and untouched iOS-vendored files.
"""

from __future__ import annotations

import hashlib
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import RunNoteApi
from runnote.app import _bring_window_to_front
from runnote.crypto import KIND_CONFIG, atomic_write_bytes, encrypt_json
from runnote.tray import MENU_HIDE, WM_APP_ENSURE_ICON, RunNoteTray
from runnote.vault import VaultManager
from runnote.vault_codec import default_config
from runnote.win_dwm import call_on_winforms_ui
from scripts import build_portable

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}

EXPECTED_IOS_VENDORED_SHA256 = {
    "web/styles/tokens.css": "73290488460499FEABB361829D066C7000217310FC4E12934F3835027A5C5A05",
    "web/styles/editors.css": "B751C3B7C7BA9ABF137A1D313AFB6F745612A24BA3BBEF87E26439A55167B9CC",
    "web/js/icons.js": "FD66F14C81A3A7666D3E6B008AF7D1AFD1F474EDE07F0ED4135C187718E18087",
    "web/js/editors/sketch-editor.js": "A3137D522ACEFF650446A44A757520D2893FB7BB2DC7AE32E08DC1F4921E4CB0",
    "web/js/editors/mindmap-editor.js": "BC4A09B65DB153A33649C3C6DDBA37F8D3D69214CB73A9284C731D84811ED44B",
    "web/js/editors/topology-editor.js": "F3F5C5C6112EAFC2EDF1577F09EFEF1AD95735EF0E579ABA5AD9F8C1FDD8E7E9",
}


class TestV4916TrayMenuBarMinimize(unittest.TestCase):
    def test_01_default_minimize_to_tray_migration_and_explicit_opt_out(self) -> None:
        cfg_def = default_config()
        self.assertTrue(cfg_def["minimizeToTray"])
        self.assertTrue(cfg_def["trayDefaultMigrated"])

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            vm = VaultManager(Path(td) / "RunNoteConfig", kdf_params=FAST_KDF)
            init_res = vm.init_vault("password", "TrayPass4916")
            self.assertTrue(init_res["config"]["minimizeToTray"])

            # Simulate legacy pre-v4.9.16 config.enc with minimizeToTray=False and no migration marker
            dek = vm._require_unlocked()
            legacy_cfg = {
                "theme": "light",
                "minimizeToTray": False,
                "quickCaptureHotkey": "Ctrl+Alt+N",
            }
            atomic_write_bytes(vm.config_path, encrypt_json(legacy_cfg, dek, kind=KIND_CONFIG, file_id="config"))
            vm.lock()

            unl = vm.unlock("TrayPass4916")
            self.assertTrue(unl["config"]["minimizeToTray"])
            self.assertTrue(unl["config"].get("trayDefaultMigrated"))

            # User explicitly turns close-to-tray OFF -> must persist across subsequent lock/unlock!
            saved = vm.save_config({"minimizeToTray": False})
            self.assertFalse(saved["minimizeToTray"])
            self.assertTrue(saved.get("trayDefaultMigrated"))
            vm.lock()

            unl2 = vm.unlock("TrayPass4916")
            self.assertFalse(unl2["config"]["minimizeToTray"])
            self.assertTrue(unl2["config"].get("trayDefaultMigrated"))

    def test_02_api_minimize_to_tray_callback_and_window_fallback(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            vm = VaultManager(Path(td) / "RunNoteConfig", kdf_params=FAST_KDF)
            vm.init_vault("local", "")

            calls: list[str] = []
            api = RunNoteApi(vm)
            try:
                fake_win = SimpleNamespace(minimize=lambda: calls.append("win_minimize"))
                api.attach_window(fake_win)

                # Without tray callback: falls back to window.minimize()
                r_fb = api.minimize_to_tray()
                self.assertEqual(r_fb, {"ok": True, "hidden": False, "minimized": True})
                self.assertEqual(calls, ["win_minimize"])

                # With tray hide callback returning True: hides to tray without calling window.minimize()
                api.set_hide_to_tray_callback(lambda: (calls.append("tray_hide") or True))
                r_ok = api.minimize_to_tray()
                self.assertEqual(r_ok, {"ok": True, "hidden": True})
                self.assertEqual(calls, ["win_minimize", "tray_hide"])

                # When tray hide callback returns False: gracefully falls back to window.minimize()
                api.set_hide_to_tray_callback(lambda: False)
                r_fb2 = api.minimize_to_tray()
                self.assertEqual(r_fb2, {"ok": True, "hidden": False, "minimized": True})
                self.assertEqual(calls, ["win_minimize", "tray_hide", "win_minimize"])
            finally:
                api.shutdown()

    def test_03_tray_on_hide_ensure_visible_and_single_instance_wakeup(self) -> None:
        self.assertEqual(MENU_HIDE, 1005)
        shown_ev = threading.Event()
        hidden_ev = threading.Event()
        tray = RunNoteTray(
            on_show=shown_ev.set,
            on_hide=hidden_ev.set,
            instance_id="abc123def456",
            auto_start=False,
        )
        self.assertEqual(tray._on_hide, hidden_ev.set)
        self.assertEqual(tray._instance_id, "abc123def456")

        if sys.platform == "win32":
            tray._show_existing_msg = 0xC123
            self.assertEqual(tray._wndproc(0, 0xC123, 0, 0), 0)
            self.assertTrue(shown_ev.wait(timeout=1.0))

            with mock.patch.object(tray, "_add_tray_icon", return_value=True) as m_add:
                self.assertEqual(tray._wndproc(99, WM_APP_ENSURE_ICON, 0, 0), 0)
                m_add.assert_called_once_with(99)

            with (
                mock.patch.object(type(tray), "is_running", new_callable=mock.PropertyMock, return_value=True),
                mock.patch("runnote.tray._user32.PostMessageW", return_value=1) as m_post,
            ):
                tray._hwnd = 777
                self.assertTrue(tray.ensure_visible())
                m_post.assert_called_once_with(777, WM_APP_ENSURE_ICON, 0, 0)

    def test_04_winforms_always_defer_and_bring_front_preserves_maximized(self) -> None:
        queued: list = []

        class _FakeForm:
            def __init__(self, state: int) -> None:
                self.InvokeRequired = False
                self.WindowState = state
                self.shown = 0
                self.activated = 0
                self.hidden = 0

            def BeginInvoke(self, delegate) -> None:
                queued.append(delegate)

            def Show(self) -> None:
                self.shown += 1

            def Activate(self) -> None:
                self.activated += 1

            def Hide(self) -> None:
                self.hidden += 1

        fake_sys = SimpleNamespace(Action=lambda fn: fn)
        with mock.patch.dict(sys.modules, {"System": fake_sys}):
            form = _FakeForm(state=2)
            win = SimpleNamespace(native=form)
            # Even with InvokeRequired=False (inside FormClosing), always_defer=True queues via BeginInvoke!
            self.assertTrue(call_on_winforms_ui(win, form.Hide, always_defer=True))
            self.assertEqual(form.hidden, 0)
            self.assertEqual(len(queued), 1)
            queued.pop(0)()
            self.assertEqual(form.hidden, 1)

            # _bring_window_to_front preserves Maximized (2), while restoring Minimized (1) -> Normal (0)
            with (
                mock.patch("runnote.app.sys.platform", "win32"),
                mock.patch("runnote.app.get_webview_hwnd", return_value=None),
            ):
                max_form = _FakeForm(state=2)
                _bring_window_to_front(SimpleNamespace(native=max_form))
                self.assertEqual(max_form.shown, 1)
                self.assertEqual(max_form.activated, 1)
                self.assertEqual(max_form.WindowState, 2)

                min_form = _FakeForm(state=1)
                _bring_window_to_front(SimpleNamespace(native=min_form))
                self.assertEqual(min_form.shown, 1)
                self.assertEqual(min_form.activated, 1)
                self.assertEqual(min_form.WindowState, 0)

    def test_05_frontend_topbar_caps_lf_and_version_invariants(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.16")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.16")
        self.assertEqual(build_portable.read_app_version(), "4.9.16")

        html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="btn-hide-tray"', html)

        bridge_js = (REPO_ROOT / "web" / "js" / "bridge.js").read_text(encoding="utf-8")
        self.assertIn("minimize_to_tray:", bridge_js)
        self.assertIn("minimizeToTray: true", bridge_js)

        modals_js = (REPO_ROOT / "web" / "js" / "modals.js").read_text(encoding="utf-8")
        self.assertIn("export const TRAY_HIDE_ICON_SVG", modals_js)
        self.assertIn("关闭时最小化到菜单栏", modals_js)
        self.assertIn("关闭时最小化到托盘", modals_js)

        app_js_raw = (REPO_ROOT / "web" / "js" / "app.js").read_bytes()
        self.assertLess(len(app_js_raw), 66_500)
        app_js = app_js_raw.decode("utf-8")
        self.assertIn("btnHideTray", app_js)
        self.assertIn("api.minimize_to_tray()", app_js)

        for js_file in (REPO_ROOT / "web" / "js").glob("*.js"):
            self.assertLess(js_file.stat().st_size, 66_500, f"{js_file.name} exceeds 66,500B cap")

        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {df.name}")
            self.assertLess(len(raw.decode("utf-8").splitlines()), 500, f"{df.name} >= 500 lines")

        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            got = hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest().upper()
            self.assertEqual(got, expected_sha, f"iOS-vendored file modified: {rel_path}")

        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "runnote/api.py",
            "runnote/app.py",
            "runnote/tray.py",
            "runnote/vault.py",
            "runnote/vault_codec.py",
            "runnote/win_dwm.py",
            "runnote/domains/notes_api.py",
            "web/index.html",
            "web/js/app.js",
            "web/js/bridge.js",
            "web/js/modals.js",
            "tests/test_v4916_tray_menubar_minimize.py",
        ):
            raw = (REPO_ROOT / rel).read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {rel}")
            self.assertTrue(raw.endswith(b"\n"), f"Missing trailing LF in {rel}")


if __name__ == "__main__":
    unittest.main()
