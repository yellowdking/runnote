"""Regression suite for RunNote Desktop v4.9.18:
- Python background idle auto-lock (`should_auto_lock_idle` + `RunNoteApi.touch_activity` isolated from passive pollers).
- `lockOnMinimize` config persistence & reset on `remove_password`, plus idempotent `api.lock_vault()`.
- Frontend pre-bump expiration check (`isIdleLockExpired`), `visibilitychange`/`focus` wake sync, `1 分钟` tier & `最小化时锁屏` toggle.
- Pure LF line endings, file size/line caps, and untouched iOS-vendored files.
"""

from __future__ import annotations

import hashlib
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import RunNoteApi
from runnote.app import should_auto_lock_idle
from runnote.vault import VaultManager
from runnote.vault_codec import default_config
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


class TestV4917MinimizedAutoLock(unittest.TestCase):
    def test_01_lock_on_minimize_config_persistence_and_remove_password_reset(self) -> None:
        cfg_def = default_config()
        self.assertFalse(cfg_def["lockOnMinimize"])
        self.assertEqual(cfg_def["idleLockMin"], 0)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            vm = VaultManager(Path(td) / "RunNoteConfig", kdf_params=FAST_KDF)
            init_res = vm.init_vault("password", "LockMin4917!")
            self.assertFalse(init_res["config"]["lockOnMinimize"])

            saved = vm.save_config({"idleLockMin": 1, "lockOnMinimize": True})
            self.assertEqual(saved["idleLockMin"], 1)
            self.assertTrue(saved["lockOnMinimize"])

            vm.lock()
            unl = vm.unlock("LockMin4917!")
            self.assertEqual(unl["config"]["idleLockMin"], 1)
            self.assertTrue(unl["config"]["lockOnMinimize"])

            rem = vm.remove_password("LockMin4917!")
            self.assertEqual(rem["config"]["idleLockMin"], 0)
            self.assertFalse(rem["config"]["lockOnMinimize"])

    def test_02_touch_activity_updates_mono_while_passive_pollers_do_not(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            vm = VaultManager(Path(td) / "RunNoteConfig", kdf_params=FAST_KDF)
            vm.init_vault("password", "Activity4917!")
            api = RunNoteApi(vm)
            try:
                stale_ts = time.monotonic() - 600.0
                api._last_activity_mono = stale_ts

                # Passive calls must NOT bump last_activity_mono
                self.assertTrue(api.get_vault_status()["ok"])
                self.assertTrue(api.list_notes()["ok"])
                self.assertTrue(api.get_config()["ok"])
                self.assertEqual(api.last_activity_mono, stale_ts)

                # Explicit touch_activity MUST bump last_activity_mono
                res = api.touch_activity()
                self.assertEqual(res, {"ok": True})
                self.assertGreater(api.last_activity_mono, stale_ts + 500.0)
            finally:
                api.shutdown()

    def test_03_should_auto_lock_idle_predicates_and_idempotent_lock_vault(self) -> None:
        self.assertFalse(should_auto_lock_idle(False, True, 5, 600.0))
        self.assertFalse(should_auto_lock_idle(True, False, 5, 600.0))
        self.assertFalse(should_auto_lock_idle(True, True, 0, 600.0))
        self.assertFalse(should_auto_lock_idle(True, True, 5, 299.9))
        self.assertTrue(should_auto_lock_idle(True, True, 5, 300.0))
        self.assertTrue(should_auto_lock_idle(True, True, 1, 60.5))

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            vm = VaultManager(Path(td) / "RunNoteConfig", kdf_params=FAST_KDF)
            vm.init_vault("password", "Idempotent4917!")
            api = RunNoteApi(vm)
            try:
                # 1st lock (e.g. Python background watchdog)
                r1 = api.lock_vault()
                self.assertTrue(r1["ok"])
                self.assertFalse(vm.is_unlocked)
                # 2nd lock (e.g. frontend triggerLock() syncing UI on restore) succeeds idempotently
                r2 = api.lock_vault()
                self.assertTrue(r2["ok"])
                self.assertFalse(r2["status"]["unlocked"])
            finally:
                api.shutdown()

    def test_04_frontend_pre_bump_wake_sync_settings_and_invariants(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.18")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.18")
        self.assertEqual(build_portable.read_app_version(), "4.9.18")

        app_py = (REPO_ROOT / "runnote" / "app.py").read_text(encoding="utf-8")
        self.assertIn("def _idle_watchdog_loop()", app_py)
        self.assertIn("window.events.minimized += _on_minimized", app_py)
        self.assertIn("window.events.restored += _on_restored", app_py)
        self.assertIn("def _notify_frontend_lock_async()", app_py)

        app_js_raw = (REPO_ROOT / "web" / "js" / "app.js").read_bytes()
        self.assertLess(len(app_js_raw), 66_500)
        app_js = app_js_raw.decode("utf-8")
        self.assertIn("function isIdleLockExpired", app_js)
        self.assertIn("visibilitychange", app_js)
        self.assertIn("api.touch_activity?.()", app_js)
        bump_idx = app_js.index("const bump = () =>")
        bump_slice = app_js[bump_idx : bump_idx + 260]
        self.assertLess(bump_slice.index("isIdleLockExpired"), bump_slice.index("state.lastActivityTs = now"))

        modals_js = (REPO_ROOT / "web" / "js" / "modals.js").read_text(encoding="utf-8")
        self.assertIn('<option value="1">1 分钟</option>', modals_js)
        self.assertIn('id="set-min-lock"', modals_js)
        self.assertIn("最小化时锁屏", modals_js)

        bridge_js = (REPO_ROOT / "web" / "js" / "bridge.js").read_text(encoding="utf-8")
        self.assertIn("touch_activity:", bridge_js)
        self.assertIn("lockOnMinimize: false", bridge_js)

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
            "runnote/vault.py",
            "runnote/vault_codec.py",
            "runnote/domains/notes_api.py",
            "web/js/app.js",
            "web/js/bridge.js",
            "web/js/modals.js",
            "tests/test_v4917_minimized_auto_lock.py",
        ):
            raw = (REPO_ROOT / rel).read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {rel}")
            self.assertTrue(raw.endswith(b"\n"), f"Missing trailing LF in {rel}")


if __name__ == "__main__":
    unittest.main()
