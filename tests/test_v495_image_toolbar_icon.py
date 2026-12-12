"""Regression suite for RunNote Desktop v4.9.5: image toolbar button SVG icon parity."""

from __future__ import annotations

from pathlib import Path
import re
import unittest

import runnote
from scripts import build_portable

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestV495ImageToolbarIcon(unittest.TestCase):
    def test_01_media_toolbar_group_every_button_has_icon_and_label_span(self) -> None:
        te_path = REPO_ROOT / "web" / "js" / "editors" / "text-editor.js"
        raw = te_path.read_bytes()
        self.assertNotIn(b"\r", raw, "text-editor.js must use pure LF line endings")
        te_js = raw.decode("utf-8")

        m = re.search(
            r'<div class="text-toolbar-group">\s*(<button[^>]*data-cmd="insert-image"[\s\S]*?)</div>',
            te_js,
        )
        self.assertIsNotNone(m, "Could not locate media/insert toolbar group in text-editor.js")
        group_html = m.group(1)

        img_btn = re.search(
            r'<button class="text-tool-btn" data-cmd="insert-image" title="插入图片">(.*?)</button>',
            group_html,
        )
        self.assertIsNotNone(img_btn, "insert-image button missing")
        self.assertEqual(
            img_btn.group(1),
            "${icons.ui('image', 14)}<span>图片</span>",
        )

        # Every button in the media/insert toolbar group must include an icon interpolation and a <span> label
        buttons = re.findall(r'<button[^>]*data-cmd="([^"]+)"[^>]*>(.*?)</button>', group_html)
        self.assertGreaterEqual(len(buttons), 8)
        for cmd, inner in buttons:
            self.assertIn("${", inner, f"Toolbar button {cmd} is missing an SVG icon expression")
            self.assertIn("<span>", inner, f"Toolbar button {cmd} is missing a <span> label wrapper")

    def test_02_version_495_consistency(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")
        self.assertEqual(build_portable.read_app_version(), "4.9.10")


if __name__ == "__main__":
    unittest.main()
