"""Regression suite for RunNote Desktop & Shared WebCanvas v4.9.13:
- .rn-sketch-canvas sets touch-action: none and pointerdown calls e.preventDefault().
- Smart handle hit-test (hitTestShapeResizeHandle) protects the inner box core for moving.
- Closed hand-drawn strokes support interior hit-testing via isClosedStroke + pointInStrokePolygon.
- Version 4.9.13 & pure LF invariants.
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


class TestV4913SketchDragAndClosedStroke(unittest.TestCase):
    def _sketch_src(self) -> str:
        sk_path = REPO_ROOT / "web" / "js" / "editors" / "sketch-editor.js"
        raw = sk_path.read_bytes()
        self.assertNotIn(b"\r", raw, "CR found in sketch-editor.js")
        return raw.decode("utf-8")

    def test_01_canvas_touch_action_and_prevent_default(self) -> None:
        src = self._sketch_src()
        css_idx = src.index(".rn-sketch-canvas {")
        css_block = src[css_idx : css_idx + 260]
        self.assertIn("touch-action: none;", css_block)
        self.assertIn("-webkit-touch-callout: none;", css_block)
        pd_start = src.index("canvas.addEventListener('pointerdown'")
        left_start = src.index("if (e.button !== 0) return;", pd_start)
        cap_idx = src.index("canvas.setPointerCapture", left_start)
        self.assertIn("e.preventDefault();", src[left_start:cap_idx])

    def test_02_smart_handle_protection_and_closed_stroke_interior(self) -> None:
        src = self._sketch_src()
        self.assertIn("function hitTestShapeResizeHandle(shape, wx, wy, handleTol)", src)
        self.assertIn("const coreInsetX = Math.min(rw * 0.25, handleTol * 0.65);", src)
        self.assertIn("function isClosedStroke(stroke)", src)
        self.assertIn("function pointInStrokePolygon(wx, wy, pts)", src)
        self.assertIn("if (!isClosedStroke(st)) continue;", src)
        self.assertIn("if (b && pointInStrokePolygon(wx, wy, st.points))", src)
        self.assertIn("hitTestShapeResizeHandle(single, world.x, world.y, handleTol)", src)

    def test_03_version_4913_and_lf_invariants(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.18")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.18")
        self.assertEqual(build_portable.read_app_version(), "4.9.18")
        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "web/js/editors/sketch-editor.js",
            "tests/test_v4913_sketch_drag_and_closed_stroke.py",
        ):
            self.assertNotIn(b"\r", (REPO_ROOT / rel).read_bytes(), f"CR found in {rel}")


if __name__ == "__main__":
    unittest.main()
