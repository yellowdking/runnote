"""Regression suite for RunNote Desktop v4.9.18:
- Suppresses Edge WebView2 built-in `::-ms-reveal` / `::-ms-clear` duplicate eye icons in `web/styles/app.css`.
- Unifies single `.input-eye-btn` toggle (`renderPwdEyeInputHtml` + `bindEyeToggles` with `mousedown` focus retention and `tabindex="-1"`) across Unlock, Settings, and Note Lock password inputs.
- Verifies line/size caps, untouched 6 iOS-vendored files, pure LF line endings, and version `4.9.18`.
"""

from __future__ import annotations

import hashlib
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from scripts import build_portable

EXPECTED_IOS_VENDORED_SHA256 = {
    "web/styles/tokens.css": "73290488460499FEABB361829D066C7000217310FC4E12934F3835027A5C5A05",
    "web/styles/editors.css": "B751C3B7C7BA9ABF137A1D313AFB6F745612A24BA3BBEF87E26439A55167B9CC",
    "web/js/icons.js": "FD66F14C81A3A7666D3E6B008AF7D1AFD1F474EDE07F0ED4135C187718E18087",
    "web/js/editors/sketch-editor.js": "A3137D522ACEFF650446A44A757520D2893FB7BB2DC7AE32E08DC1F4921E4CB0",
    "web/js/editors/mindmap-editor.js": "BC4A09B65DB153A33649C3C6DDBA37F8D3D69214CB73A9284C731D84811ED44B",
    "web/js/editors/topology-editor.js": "F3F5C5C6112EAFC2EDF1577F09EFEF1AD95735EF0E579ABA5AD9F8C1FDD8E7E9",
}


class TestV4918PasswordEyeToggle(unittest.TestCase):
    def test_01_css_suppresses_webview2_ms_reveal_and_styles_eye_btn(self) -> None:
        css = (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")
        self.assertIn("input::-ms-reveal,", css)
        self.assertIn("input::-ms-clear {", css)
        self.assertIn("display: none !important;", css)
        self.assertIn(".input-eye-wrap .run-input::-webkit-credentials-auto-fill-button", css)
        self.assertIn(".input-eye-btn.is-visible", css)

    def test_02_modals_and_note_lock_unify_single_eye_toggle_without_focus_loss(self) -> None:
        modals_js = (REPO_ROOT / "web" / "js" / "modals.js").read_text(encoding="utf-8")
        self.assertIn("export function renderPwdEyeInputHtml(", modals_js)
        self.assertIn('tabindex="-1"', modals_js)
        self.assertIn("btn.addEventListener('mousedown', (e) => e.preventDefault());", modals_js)
        self.assertIn("btn.classList.toggle('is-visible', show);", modals_js)
        for pwd_id in ("'ul-pwd'", "'set-cur-pwd'", "'set-new-pwd'", "'set-new-pwd2'"):
            self.assertIn(f"renderPwdEyeInputHtml({pwd_id}", modals_js)

        nl_js = (REPO_ROOT / "web" / "js" / "note_lock.js").read_text(encoding="utf-8")
        self.assertLess(len(nl_js.splitlines()), 320)
        self.assertIn("import { bindEyeToggles, renderPwdEyeInputHtml } from './modals.js';", nl_js)
        for pwd_id in ("'nl-pwd1'", "'nl-pwd2'", "'nl-rm-pwd'", "'nl-gate-pwd'"):
            self.assertIn(f"renderPwdEyeInputHtml({pwd_id}", nl_js)
        self.assertGreaterEqual(nl_js.count("bindEyeToggles("), 3)

    def test_03_version_caps_lf_and_ios_vendored_invariants(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.18")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.18")
        self.assertEqual(build_portable.read_app_version(), "4.9.18")

        for js_file in (REPO_ROOT / "web" / "js").glob("*.js"):
            self.assertLess(js_file.stat().st_size, 66_500, f"{js_file.name} exceeds 66,500B cap")

        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            got = hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest().upper()
            self.assertEqual(got, expected_sha, f"iOS-vendored file modified: {rel_path}")

        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "web/styles/app.css",
            "web/js/modals.js",
            "web/js/note_lock.js",
            "tests/test_v4918_password_eye_toggle.py",
        ):
            raw = (REPO_ROOT / rel).read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {rel}")
            self.assertTrue(raw.endswith(b"\n"), f"Missing trailing LF in {rel}")


if __name__ == "__main__":
    unittest.main()
