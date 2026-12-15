"""Regression suite for RunNote Desktop & Shared WebCanvas v4.9.13:
- Touch-friendly tolerances & 2-pass interior hit-testing (includeInterior) with smallest-area tie-breaker.
- Auto-select and switch to 'select' after creating a shape or committing a new text box.
- Window pointer tracking + pointercancel transaction rollback (cancelPointerInteraction).
- Contextual .rn-sketch-selection-pill actions and .is-narrow responsive toolbar/pill layout.
- Glacial-jade palette & v4.9.13 LF invariants.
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


class TestV4912SketchMobileSelection(unittest.TestCase):
    def _sketch_src(self) -> str:
        sk_path = REPO_ROOT / "web" / "js" / "editors" / "sketch-editor.js"
        raw = sk_path.read_bytes()
        self.assertNotIn(b"\r", raw, "CR found in sketch-editor.js")
        return raw.decode("utf-8")

    def test_01_touch_tolerance_and_interior_hit_test(self) -> None:
        src = self._sketch_src()
        self.assertIn("function getTouchTolerance(pointerType)", src)
        self.assertIn("strokeTol: 20 / state.viewport.zoom, boxPad: 14 / state.viewport.zoom, handleTol: 24 / state.viewport.zoom, dragSlop: 6", src)
        self.assertIn("strokeTol: 9 / state.viewport.zoom, boxPad: 6 / state.viewport.zoom, handleTol: 11 / state.viewport.zoom, dragSlop: 2", src)

        self.assertIn("function hitTestShapeSegment(shape, ax, ay, bx, by, tol, includeInterior = false)", src)
        self.assertIn("function hitTestTopItem(wx, wy, pointerType = 'mouse')", src)
        self.assertIn("hitTestShapeSegment(sh, wx, wy, wx, wy, strokeTol, false)", src)
        self.assertIn("hitTestShapeSegment(sh, wx, wy, wx, wy, boxPad, true)", src)
        self.assertIn("area < bestArea", src)

    def test_02_auto_select_and_cancel_rollback(self) -> None:
        src = self._sketch_src()
        self.assertIn("activeTool = 'select';", src)
        self.assertIn("root.dataset.tool = 'select';", src)
        self.assertIn("selectedIds.add(sh.id);", src)
        self.assertIn("selectedIds.add(shape.id);", src)
        self.assertIn("function cancelPointerInteraction(e)", src)
        self.assertIn("window.addEventListener('pointermove', onWindowPointerMove);", src)
        self.assertIn("window.addEventListener('pointerup', onWindowPointerUp);", src)
        self.assertIn("window.addEventListener('pointercancel', onWindowPointerCancel);", src)

    def test_03_selection_pill_and_narrow_responsive_layout(self) -> None:
        src = self._sketch_src()
        self.assertIn("rn-sketch-selection-pill", src)
        for label in ("编辑", "颜色", "填充", "复制", "置顶", "删除"):
            self.assertIn(label, src)
        self.assertIn("function duplicateSelection()", src)
        self.assertIn("function bringSelectionToFront()", src)
        self.assertIn("function deleteSelection()", src)
        self.assertIn("function toggleSelectionFill()", src)
        self.assertIn("function applyWidthToSelection(widthVal)", src)
        self.assertIn("root.classList.toggle('is-narrow', viewWidth < 680);", src)
        self.assertIn(".rn-sketch-root.is-narrow .rn-sketch-viewport-pill", src)
        self.assertIn("btn.dataset.action = key;", src)
        self.assertIn("accent: '#2E8B8A'", src)

    def test_04_version_4912_and_lf_invariants(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.14")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.14")
        self.assertEqual(build_portable.read_app_version(), "4.9.14")
        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "web/js/editors/sketch-editor.js",
            "tests/test_v4912_sketch_mobile_selection.py",
        ):
            self.assertNotIn(b"\r", (REPO_ROOT / rel).read_bytes(), f"CR found in {rel}")


if __name__ == "__main__":
    unittest.main()
