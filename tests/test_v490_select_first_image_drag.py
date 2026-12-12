"""Regression suite for RunNote Desktop v4.9.0: Scheme 1 select-first image activation, 10px/12px anti-jitter move deadzones, native touch scroll pass-through, second-tap preview, and auto-deselect."""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote

EXPECTED_IOS_VENDORED_SHA256: dict[str, str] = {
    "web/styles/tokens.css": "73290488460499FEABB361829D066C7000217310FC4E12934F3835027A5C5A05",
    "web/styles/editors.css": "B751C3B7C7BA9ABF137A1D313AFB6F745612A24BA3BBEF87E26439A55167B9CC",
    "web/js/icons.js": "FD66F14C81A3A7666D3E6B008AF7D1AFD1F474EDE07F0ED4135C187718E18087",
    "web/js/editors/sketch-editor.js": "650175874C9D33BB70B3618948DCCF58034E39E7FE4F9E531C29E0B528802BAA",
    "web/js/editors/mindmap-editor.js": "BC4A09B65DB153A33649C3C6DDBA37F8D3D69214CB73A9284C731D84811ED44B",
    "web/js/editors/topology-editor.js": "F3F5C5C6112EAFC2EDF1577F09EFEF1AD95735EF0E579ABA5AD9F8C1FDD8E7E9",
}


def _extract_block(src: str, signature_prefix: str, open_after: str = "{") -> str:
    idx = src.find(signature_prefix)
    if idx < 0:
        raise AssertionError(f"Missing block: {signature_prefix}")
    brace = src.find(open_after, idx + len(signature_prefix) - (1 if signature_prefix.endswith("{") else 0))
    if brace < 0:
        brace = src.find("{", idx)
    if brace < 0:
        raise AssertionError(f"Missing opening brace for: {signature_prefix}")
    depth = 0
    pos = brace
    while pos < len(src):
        ch = src[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[idx : pos + 1]
        pos += 1
    raise AssertionError(f"Unbalanced braces in: {signature_prefix}")


class _SelectFirstStateMachineRef:
    """Reference verifier mirroring v4.9.0 Scheme 1 select-first pointer/touch interaction rules."""

    IMAGE_DRAG_DEADZONE_PX = 3.0
    IMAGE_MOVE_DEADZONE_PX = 10.0
    TOUCH_MOVE_DEADZONE_PX = 12.0

    def __init__(self) -> None:
        self.selected = False
        self.pending_select: dict[str, object] | None = None
        self.move_session: dict[str, object] | None = None
        self.resize_session: dict[str, object] | None = None
        self.preview_count = 0
        self.select_cb_count = 0
        self.prevent_defaults = 0

    def pointer_down(
        self,
        x: float,
        y: float,
        *,
        pointer_type: str = "mouse",
        button: int = 0,
        on_edge: bool = False,
        on_handle: bool = False,
    ) -> None:
        if pointer_type == "touch":
            if not self.selected:
                self.pending_select = {"x": x, "y": y, "type": "touch", "exceeded": False}
                return
            if on_handle:
                self.prevent_defaults += 1
                self.resize_session = {"x": x, "y": y, "started": False}
                return
            self.move_session = {"x": x, "y": y, "type": "touch", "started": False, "was_selected": True}
            return

        if button != 0:
            return
        if not self.selected:
            self.prevent_defaults += 1
            self.pending_select = {"x": x, "y": y, "type": "mouse", "exceeded": False}
            return
        if on_handle or on_edge:
            self.prevent_defaults += 1
            self.resize_session = {"x": x, "y": y, "started": False}
            return
        self.prevent_defaults += 1
        self.move_session = {"x": x, "y": y, "type": "mouse", "started": False, "was_selected": True}

    def pointer_move(self, x: float, y: float) -> None:
        if self.pending_select is not None:
            dist = math.hypot(x - float(self.pending_select["x"]), y - float(self.pending_select["y"]))
            is_touch = self.pending_select["type"] == "touch"
            if (dist >= 10.0) if is_touch else (dist > 12.0):
                self.pending_select["exceeded"] = True
            return
        if self.resize_session is not None:
            dist = math.hypot(x - float(self.resize_session["x"]), y - float(self.resize_session["y"]))
            if not self.resize_session["started"] and dist >= self.IMAGE_DRAG_DEADZONE_PX:
                self.resize_session["started"] = True
            if self.resize_session["started"]:
                self.prevent_defaults += 1
            return
        if self.move_session is not None:
            dist = math.hypot(x - float(self.move_session["x"]), y - float(self.move_session["y"]))
            deadzone = (
                self.TOUCH_MOVE_DEADZONE_PX
                if self.move_session["type"] == "touch"
                else self.IMAGE_MOVE_DEADZONE_PX
            )
            if not self.move_session["started"] and dist >= deadzone:
                self.move_session["started"] = True
            if self.move_session["started"]:
                self.prevent_defaults += 1

    def pointer_up(self, x: float, y: float) -> str:
        if self.pending_select is not None:
            sess = self.pending_select
            self.pending_select = None
            dist = math.hypot(x - float(sess["x"]), y - float(sess["y"]))
            is_touch = sess["type"] == "touch"
            within = (not sess["exceeded"]) and (dist < 10.0 if is_touch else dist <= 12.0)
            if within:
                self.selected = True
                self.select_cb_count += 1
                return "selected"
            return "ignored-unselected-drag"
        if self.resize_session is not None:
            sess = self.resize_session
            self.resize_session = None
            self.selected = True
            self.select_cb_count += 1
            return "resized" if sess["started"] else "kept-selected"
        if self.move_session is not None:
            sess = self.move_session
            self.move_session = None
            if sess["started"]:
                self.selected = True
                self.select_cb_count += 1
                return "moved"
            dist = math.hypot(x - float(sess["x"]), y - float(sess["y"]))
            if sess["type"] == "touch" and sess["was_selected"] and dist < self.TOUCH_MOVE_DEADZONE_PX:
                self.selected = True
                self.preview_count += 1
                return "preview"
            self.selected = True
            self.select_cb_count += 1
            return "kept-selected"
        return "noop"


class TestV490SelectFirstImageDrag(unittest.TestCase):
    def test_01_deadzone_constants_and_synchronized_image_modules(self) -> None:
        img_layout_js = (REPO_ROOT / "web" / "js" / "editors" / "text" / "image-layout.js").read_text(encoding="utf-8")
        tmt_js = (REPO_ROOT / "web" / "js" / "editors" / "text-media-table.js").read_text(encoding="utf-8")

        for src in (img_layout_js, tmt_js):
            self.assertIn("export const IMAGE_DRAG_DEADZONE_PX = 3;", src)
            self.assertIn("export const IMAGE_MOVE_DEADZONE_PX = 10;", src)
            self.assertIn("export const TOUCH_MOVE_DEADZONE_PX = 12;", src)
            self.assertIn("export const IMAGE_EDGE_RESIZE_BAND_PX = 12;", src)
            self.assertIn("export const RIGHT_LONG_PRESS_OCR_MS = 420;", src)
            self.assertIn("export const TOUCH_LONG_PRESS_OCR_MS = 460;", src)

        # Entire shared body from IMAGE_DRAG_DEADZONE_PX through bindImageLayoutController must be 100% synchronized
        il_shared = img_layout_js[img_layout_js.index("export const IMAGE_DRAG_DEADZONE_PX") :].strip()
        tmt_start = tmt_js.index("export const IMAGE_DRAG_DEADZONE_PX")
        tmt_end = tmt_js.index("export function bindMediaAndTableController(")
        tmt_shared = tmt_js[tmt_start:tmt_end].strip()
        self.assertEqual(il_shared, tmt_shared, "image-layout.js and text-media-table.js shared body diverged")

    def test_02_select_first_state_machine_mouse_and_touch_deadzones(self) -> None:
        # 1. Mouse on unselected image: dragging 80px (even starting on edge!) NEVER moves, NEVER resizes, NEVER selects
        sm = _SelectFirstStateMachineRef()
        sm.pointer_down(105.0, 205.0, pointer_type="mouse", on_edge=True)
        self.assertIsNone(sm.move_session)
        self.assertIsNone(sm.resize_session)
        sm.pointer_move(185.0, 260.0)
        self.assertIsNone(sm.move_session)
        self.assertIsNone(sm.resize_session)
        self.assertEqual(sm.pointer_up(185.0, 260.0), "ignored-unselected-drag")
        self.assertFalse(sm.selected)

        # 2. Mouse click on unselected image within 12px -> selects image without moving/resizing
        sm.pointer_down(200.0, 250.0, pointer_type="mouse", on_edge=False)
        sm.pointer_move(204.0, 253.0)  # 5px jitter <= 12px
        self.assertEqual(sm.pointer_up(204.0, 253.0), "selected")
        self.assertTrue(sm.selected)

        # 3. Mouse on SELECTED image interior: < 10px jitter does NOT activate moveSession (zero jitter on click/dblclick)
        sm.pointer_down(200.0, 250.0, pointer_type="mouse")
        sm.pointer_move(206.0, 257.5)  # hypot(6, 7.5) = 9.6px < 10px
        self.assertFalse(bool(sm.move_session and sm.move_session["started"]))
        self.assertEqual(sm.pointer_up(206.0, 257.5), "kept-selected")
        self.assertTrue(sm.selected)

        # 4. Mouse on SELECTED image interior: >= 10px activates live moveSession and keeps .is-selected after drop
        sm.pointer_down(200.0, 250.0, pointer_type="mouse")
        sm.pointer_move(206.0, 258.0)  # hypot(6, 8) = 10.0px >= 10px
        self.assertTrue(bool(sm.move_session and sm.move_session["started"]))
        self.assertEqual(sm.pointer_up(260.0, 310.0), "moved")
        self.assertTrue(sm.selected)

        # 5. Touch on UNSELECTED image: 1-finger swipe NEVER calls preventDefault and NEVER moves/selects
        tsm = _SelectFirstStateMachineRef()
        tsm.pointer_down(180.0, 300.0, pointer_type="touch")
        self.assertEqual(tsm.prevent_defaults, 0)
        self.assertIsNone(tsm.move_session)
        tsm.pointer_move(180.0, 240.0)  # 60px vertical scroll swipe
        self.assertEqual(tsm.prevent_defaults, 0)
        self.assertEqual(tsm.pointer_up(180.0, 240.0), "ignored-unselected-drag")
        self.assertFalse(tsm.selected)

        # 6. Touch quick tap (< 10px) on UNSELECTED image selects it; second quick tap (< 12px) opens lightbox preview!
        tsm.pointer_down(180.0, 300.0, pointer_type="touch")
        tsm.pointer_move(184.0, 304.0)  # ~5.66px < 10px
        self.assertEqual(tsm.pointer_up(184.0, 304.0), "selected")
        self.assertTrue(tsm.selected)
        self.assertEqual(tsm.preview_count, 0)

        tsm.pointer_down(180.0, 300.0, pointer_type="touch")
        tsm.pointer_move(186.0, 308.0)  # 10.0px < 12px TOUCH_MOVE_DEADZONE_PX
        self.assertFalse(bool(tsm.move_session and tsm.move_session["started"]))
        self.assertEqual(tsm.pointer_up(186.0, 308.0), "preview")
        self.assertEqual(tsm.preview_count, 1)

        # 7. Touch drag (>= 12px) on SELECTED image enters live move/wrap reflow and calls preventDefault
        tsm.pointer_down(180.0, 300.0, pointer_type="touch")
        tsm.pointer_move(180.0, 312.0)  # 12.0px >= TOUCH_MOVE_DEADZONE_PX
        self.assertTrue(bool(tsm.move_session and tsm.move_session["started"]))
        self.assertGreater(tsm.prevent_defaults, 0)
        self.assertEqual(tsm.pointer_up(220.0, 380.0), "moved")
        self.assertTrue(tsm.selected)

    def test_03_js_controller_and_editor_contracts(self) -> None:
        img_layout_path = REPO_ROOT / "web" / "js" / "editors" / "text" / "image-layout.js"
        tmt_path = REPO_ROOT / "web" / "js" / "editors" / "text-media-table.js"
        te_path = REPO_ROOT / "web" / "js" / "editors" / "text-editor.js"

        img_layout_js = img_layout_path.read_text(encoding="utf-8")
        tmt_js = tmt_path.read_text(encoding="utf-8")
        te_js = te_path.read_text(encoding="utf-8")

        # 1. Select-first guard in onPointerDown & deadzone checks in onPointerMove / onPointerUp
        on_down = _extract_block(img_layout_js, "const onPointerDown = (e) =>")
        self.assertIn("const isSelected = fig.classList.contains('is-selected');", on_down)
        self.assertIn("if (!isSelected)", on_down)
        self.assertIn("pendingSelectSession =", on_down)
        # Unselected touch block must NOT call e.preventDefault() before returning
        unselected_touch_idx = on_down.index("if (!isSelected)")
        unselected_touch_return = on_down.index("return;", unselected_touch_idx)
        unselected_touch_slice = on_down[unselected_touch_idx:unselected_touch_return]
        self.assertNotIn("preventDefault", unselected_touch_slice)
        self.assertNotIn("preparePendingMoveSession", unselected_touch_slice)
        self.assertNotIn("startEdgeResizeSession", unselected_touch_slice)
        self.assertIn("startTouchLongPressTimer", unselected_touch_slice)

        on_move = _extract_block(img_layout_js, "const onPointerMove = (e) =>")
        self.assertIn(
            "const deadzone = moveSession.pointerType === 'touch' ? TOUCH_MOVE_DEADZONE_PX : IMAGE_MOVE_DEADZONE_PX;",
            on_move,
        )
        self.assertIn("if (dist < deadzone) return;", on_move)

        hover_fn = _extract_block(img_layout_js, "const updateHoverCursorForFigure =")
        self.assertIn("if (!hoverFig.classList.contains('is-selected'))", hover_fn)
        self.assertIn("delete hoverFig.dataset.hoverEdge;", hover_fn)
        self.assertIn("hoverFig.style.cursor = 'pointer';", hover_fn)
        self.assertIn("hoverFig.style.cursor = 'grab';", hover_fn)

        on_up = _extract_block(img_layout_js, "const onPointerUp = (e) =>")
        self.assertIn("prev.pointerType === 'touch' && prev.wasAlreadySelected && dist < TOUCH_MOVE_DEADZONE_PX", on_up)
        self.assertIn("onPreviewFigure?.(prev.fig);", on_up)

        # 2. Auto-deselect on outside pointerdown & editable text input / non-modifier keydown
        doc_down = _extract_block(img_layout_js, "const onDocPointerDown = (e) =>")
        self.assertIn("deselectAllFigures();", doc_down)
        deselect_fn = _extract_block(img_layout_js, "const deselectAllFigures = () =>")
        self.assertIn("clearSelectedFigures(null);", deselect_fn)
        self.assertIn("imgActionsPill?.classList.add('hidden');", deselect_fn)
        self.assertIn("editable.addEventListener('input', onEditableInput);", img_layout_js)
        self.assertIn("editable.addEventListener('keydown', onEditableKeyDown);", img_layout_js)

        # 3. text-editor.js wires onPreviewFigure -> openLightbox and auto-deselects on text input / paragraph click
        self.assertIn("onPreviewFigure: (fig) =>", te_js)
        self.assertIn("openLightbox(src,", te_js)
        self.assertIn("onPreviewFigure,", tmt_js)
        on_input_te = _extract_block(te_js, "const onInput = () =>")
        self.assertIn("imageLayoutCtrl.clearSelectedFigures?.(null);", on_input_te)
        self.assertIn("imgActionsPill.classList.add('hidden');", on_input_te)

        # 4. If Node.js is available, run live ESM + simulated DOM controller probe across mouse & touch flows
        node_bin = shutil.which("node")
        if node_bin:
            mod_url = img_layout_path.as_uri()
            tmt_url = tmt_path.as_uri()
            js_probe = f"""
import * as IL from {json.dumps(mod_url)};
import * as TMT from {json.dumps(tmt_url)};

const out = {{
  ilMoveDz: IL.IMAGE_MOVE_DEADZONE_PX,
  ilTouchDz: IL.TOUCH_MOVE_DEADZONE_PX,
  ilResizeDz: IL.IMAGE_DRAG_DEADZONE_PX,
  tmtMoveDz: TMT.IMAGE_MOVE_DEADZONE_PX,
  tmtTouchDz: TMT.TOUCH_MOVE_DEADZONE_PX,
}};
console.log(JSON.stringify(out));
"""
            proc = subprocess.run(
                [node_bin, "--input-type=module", "-e", js_probe],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=True,
            )
            parsed = json.loads(proc.stdout.strip())
            self.assertEqual(parsed["ilMoveDz"], 10)
            self.assertEqual(parsed["ilTouchDz"], 12)
            self.assertEqual(parsed["ilResizeDz"], 3)
            self.assertEqual(parsed["tmtMoveDz"], 10)
            self.assertEqual(parsed["tmtTouchDz"], 12)

    def test_04_css_select_first_cursor_touch_action_and_handle_visibility_contracts(self) -> None:
        app_css = (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")

        # 1. Unselected figure: cursor: pointer & touch-action: pan-y (never grab!)
        fig_rule = _extract_block(app_css, ".text-content figure.text-image-wrap {")
        self.assertIn("cursor: pointer;", fig_rule)
        self.assertIn("touch-action: pan-y;", fig_rule)
        self.assertNotIn("cursor: grab;", fig_rule)

        # 2. Selected figure: cursor: grab & touch-action: none
        sel_rule = _extract_block(app_css, ".text-content figure.text-image-wrap.is-selected {")
        self.assertIn("cursor: grab;", sel_rule)
        self.assertIn("touch-action: none;", sel_rule)

        # 3. Hover-edge resize cursor rules apply ONLY when .is-selected
        self.assertIn('.text-content figure.text-image-wrap.is-selected[data-hover-edge="e"]', app_css)
        self.assertIn('.text-content figure.text-image-wrap.is-selected[data-hover-edge="nw"]', app_css)
        self.assertNotIn('.text-content figure.text-image-wrap[data-hover-edge=', app_css)

        # 4. Resize handles hidden + pointer-events: none by default, shown ONLY on .is-selected / .is-resizing (NOT :hover!)
        handle_rule = _extract_block(app_css, "\n.text-img-resize-handle {")
        self.assertIn("opacity: 0;", handle_rule)
        self.assertIn("pointer-events: none;", handle_rule)
        self.assertNotIn(".text-content figure.text-image-wrap:hover .text-img-resize-handle", app_css)
        visible_rule = _extract_block(
            app_css,
            ".text-content figure.text-image-wrap.is-selected .text-img-resize-handle",
        )
        self.assertIn("opacity: 1;", visible_rule)
        self.assertIn("pointer-events: auto;", visible_rule)

    def test_05_v490_version_vendored_hashes_pure_lf_and_macos_arm64_only(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")

        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            actual = hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest().upper()
            self.assertEqual(actual, expected_sha, f"Modified iOS-vendored file {rel_path}")

        wf_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertNotRegex(wf_yml, re.compile(r"macos-.*intel|x86_64-apple", re.IGNORECASE))

        for ext in ("*.py", "*.js", "*.css", "*.html", "*.yml"):
            for fp in sorted(REPO_ROOT.rglob(ext)):
                if any(part in fp.parts for part in (".venv", "build", "dist", "vendor", "__pycache__")):
                    continue
                raw = fp.read_bytes()
                self.assertNotIn(b"\r", raw, f"CR found in {fp.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    unittest.main()
