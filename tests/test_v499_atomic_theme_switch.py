"""Regression suite for RunNote Desktop v4.9.9:
- Single-frame atomic light/dark theme switching without outer-before-inner or top-before-bottom stagger.
- `html.theme-switching` freezes transitions during atomic commit (`runAtomicThemeSwitch`), main window DWM + WinForms BackColor updates before quick-capture sync.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from scripts import build_portable


class TestV499AtomicThemeSwitch(unittest.TestCase):
    def test_01_atomic_theme_helper_and_css_freeze(self) -> None:
        helper_js = (REPO_ROOT / "web" / "js" / "core" / "theme-transition.js").read_text(encoding="utf-8")
        app_css = (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        qc_html = (REPO_ROOT / "web" / "quick_capture.html").read_text(encoding="utf-8")
        qc_js = (REPO_ROOT / "web" / "js" / "quick_capture.js").read_text(encoding="utf-8")

        self.assertIn("export function runAtomicThemeSwitch(", helper_js)
        self.assertIn("theme-switching", helper_js)
        self.assertIn("offsetHeight", helper_js)
        self.assertIn("requestAnimationFrame", helper_js)

        self.assertIn("html.theme-switching", app_css)
        self.assertIn("transition: none !important;", app_css)
        body_rule = app_css.split("html,\nbody {", 1)[1].split("}", 1)[0]
        self.assertNotIn("transition:", body_rule)

        self.assertIn("applyWorkspaceTheme", app_js)
        self.assertIn("api.set_window_theme(next)", app_js)
        self.assertIn("onNativeSync?.(next)", helper_js)
        apply_fn_src = helper_js.split("export function applyWorkspaceTheme(", 1)[1]
        self.assertLess(
            apply_fn_src.index("onNativeSync?.(next);"),
            apply_fn_src.index("runAtomicThemeSwitch("),
        )
        self.assertIn("html.theme-switching", qc_html)
        self.assertIn("runAtomicThemeSwitch", qc_js)

    def test_02_dwm_backcolor_and_main_window_priority(self) -> None:
        win_dwm_src = (REPO_ROOT / "runnote" / "win_dwm.py").read_text(encoding="utf-8")
        notes_api_src = (REPO_ROOT / "runnote" / "domains" / "notes_api.py").read_text(encoding="utf-8")

        self.assertIn("native.BackColor", win_dwm_src)
        self.assertIn("apply_webview_window_theme(self._window, self._current_theme)", notes_api_src)
        self.assertLess(
            notes_api_src.index("apply_webview_window_theme(self._window, self._current_theme)"),
            notes_api_src.index("qc_ctrl.sync_theme(self._current_theme)"),
        )

    def test_03_version_499_pure_lf_and_size_caps(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.9")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.9")
        self.assertEqual(build_portable.read_app_version(), "4.9.9")

        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "runnote/win_dwm.py",
            "runnote/domains/notes_api.py",
            "web/js/app.js",
            "web/js/core/theme-transition.js",
            "web/js/quick_capture.js",
            "web/quick_capture.html",
            "web/styles/app.css",
        ):
            raw = (REPO_ROOT / rel).read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {rel}")

        self.assertLess((REPO_ROOT / "web" / "js" / "app.js").stat().st_size, 66_500)


if __name__ == "__main__":
    unittest.main()
