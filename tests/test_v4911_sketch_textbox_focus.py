"""Regression suite for RunNote Desktop v4.9.13:
- Sketch text box creation must not be dismissed immediately on opening click.
- pointerdown text branch runs before setPointerCapture and calls preventDefault().
- openTextEditor stops propagation of pointerdown/mousedown, guards spurious opening blur,
  and confirms focus via requestAnimationFrame.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from scripts import build_portable


class TestV4911SketchTextboxFocus(unittest.TestCase):
    def test_01_sketch_text_box_pointerdown_and_blur_guards(self) -> None:
        sk_path = REPO_ROOT / "web" / "js" / "editors" / "sketch-editor.js"
        raw_bytes = sk_path.read_bytes()
        self.assertNotIn(b"\r", raw_bytes, "CR found in sketch-editor.js")
        src = raw_bytes.decode("utf-8")

        # 1. pointerdown text-tool branch must run before drawing canvas.setPointerCapture and call preventDefault()
        pd_idx = src.index("canvas.addEventListener('pointerdown'")
        pd_end = src.index("canvas.addEventListener('pointermove'", pd_idx)
        pd_block = src[pd_idx:pd_end]
        left_btn_idx = pd_block.index("if (e.button !== 0) return;")
        draw_block = pd_block[left_btn_idx:]

        text_branch_idx = draw_block.index("if (activeTool === 'text')")
        capture_idx = draw_block.index("canvas.setPointerCapture(e.pointerId)")
        self.assertLess(
            text_branch_idx,
            capture_idx,
            "Text tool branch must execute before canvas.setPointerCapture",
        )
        text_branch = draw_block[text_branch_idx:capture_idx]
        self.assertIn("e.preventDefault();", text_branch)
        self.assertIn("openTextEditor(newShape, true);", text_branch)

        # 2. openTextEditor stops pointer/mouse propagation, guards opening blur, and confirms rAF focus
        ote_match = re.search(r"function openTextEditor\(shape, isNew\) \{[\s\S]*?\n  \}", src)
        self.assertIsNotNone(ote_match, "openTextEditor not found")
        ote_src = ote_match.group(0)
        self.assertIn("ta.addEventListener('pointerdown', (ev) => ev.stopPropagation())", ote_src)
        self.assertIn("ta.addEventListener('mousedown', (ev) => ev.stopPropagation())", ote_src)
        self.assertIn("openedAt: performance.now()", ote_src)
        self.assertIn("performance.now() - activeTextEditor.openedAt < 120", ote_src)
        self.assertIn("ta.focus({ preventScroll: true })", ote_src)
        self.assertIn("requestAnimationFrame(", ote_src)

        # 3. dblclick re-edit also prevents default focus stealing
        dbl_idx = src.index("canvas.addEventListener('dblclick'")
        dbl_block = src[dbl_idx : dbl_idx + 500]
        self.assertIn("e.preventDefault();", dbl_block)
        self.assertIn("openTextEditor(sh, false);", dbl_block)

    def test_02_version_4911_and_lf_invariants(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.15")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.15")
        self.assertEqual(build_portable.read_app_version(), "4.9.15")

        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "web/js/editors/sketch-editor.js",
            "tests/test_v4911_sketch_textbox_focus.py",
        ):
            self.assertNotIn(b"\r", (REPO_ROOT / rel).read_bytes(), f"CR found in {rel}")


if __name__ == "__main__":
    unittest.main()
