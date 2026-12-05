import json
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from scripts.build_portable import read_app_version


def _extract_js_function(src: str, signature_prefix: str) -> str:
    idx = src.find(signature_prefix)
    if idx < 0:
        raise AssertionError(f"Function signature not found: {signature_prefix}")
    paren_start = src.find("(", idx)
    if paren_start < 0:
        raise AssertionError(f"Parameter list not found for: {signature_prefix}")
    p_depth = 0
    cursor = paren_start
    while cursor < len(src):
        if src[cursor] == "(":
            p_depth += 1
        elif src[cursor] == ")":
            p_depth -= 1
            if p_depth == 0:
                cursor += 1
                break
        cursor += 1
    brace_start = src.find("{", cursor)
    if brace_start < 0:
        raise AssertionError(f"Opening brace not found for: {signature_prefix}")
    depth = 0
    in_str = None
    escaped = False
    pos = brace_start
    while pos < len(src):
        ch = src[pos]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            pos += 1
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
            pos += 1
            continue
        if ch == "/" and pos + 1 < len(src) and src[pos + 1] == "/":
            nl = src.find("\n", pos + 2)
            if nl < 0:
                break
            pos = nl + 1
            continue
        if ch == "/" and pos + 1 < len(src) and src[pos + 1] == "*":
            end_c = src.find("*/", pos + 2)
            if end_c < 0:
                break
            pos = end_c + 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[idx : pos + 1]
        pos += 1
    raise AssertionError(f"Unbalanced braces in function: {signature_prefix}")


class V211IdleStageTests(unittest.TestCase):
    def test_version_bumped_to_2_1_1(self) -> None:
        version_text = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(version_text, "3.3.1")
        self.assertEqual(runnote.__version__, "3.3.1")
        self.assertEqual(read_app_version(), "3.3.1")

    def test_lf_line_endings_and_module_size_caps(self) -> None:
        checked_paths = [
            REPO_ROOT / "VERSION",
            REPO_ROOT / "runnote" / "__init__.py",
            REPO_ROOT / "web" / "index.html",
            REPO_ROOT / "web" / "styles" / "app.css",
            REPO_ROOT / "web" / "js" / "app.js",
            REPO_ROOT / "web" / "js" / "modals.js",
            REPO_ROOT / "web" / "js" / "sync_modal.js",
            REPO_ROOT / "web" / "js" / "history_preview.js",
            REPO_ROOT / "web" / "js" / "ocr_studio.js",
            REPO_ROOT / "web" / "js" / "quad_detect.js",
            REPO_ROOT / "web" / "js" / "ocr_settings.js",
            REPO_ROOT / "web" / "js" / "bridge.js",
        ]
        for path in checked_paths:
            normalized = path.read_bytes().replace(b"\r\n", b"\n")
            self.assertNotIn(b"\r", normalized, f"Bare CR found in {path.name}")
            self.assertTrue(normalized.endswith(b"\n"), f"Missing trailing newline in {path.name}")
            if path.suffix == ".js":
                self.assertLess(
                    len(normalized),
                    66_500,
                    f"JS module exceeds 66.5KB cap: {path.name} ({len(normalized)} B)",
                )
            elif path.suffix == ".py":
                self.assertLess(
                    len(normalized),
                    68_000,
                    f"Module exceeds 68KB cap: {path.name} ({len(normalized)} B)",
                )

    def test_ios_vendored_canvas_files_untouched(self) -> None:
        ios_manifest = REPO_ROOT.parent / "runnote-ios" / "scripts" / "web_canvas_bundle.json"
        vendored_rel = [
            "web/styles/tokens.css",
            "web/styles/editors.css",
            "web/js/icons.js",
            "web/js/editors/sketch-editor.js",
            "web/js/editors/mindmap-editor.js",
            "web/js/editors/topology-editor.js",
        ]
        for rel in vendored_rel:
            self.assertTrue((REPO_ROOT / rel).is_file(), f"Missing vendored file {rel}")
        if ios_manifest.is_file():
            bundle = json.loads(ios_manifest.read_text(encoding="utf-8"))
            files_map = bundle.get("files", {})
            for rel, expected_content in files_map.items():
                desktop_path = REPO_ROOT / "web" / rel
                if desktop_path.is_file():
                    self.assertEqual(
                        desktop_path.read_text(encoding="utf-8"),
                        expected_content,
                        f"Vendored iOS canvas file drifted: {rel}",
                    )

    def test_index_html_hides_note_chrome_initially(self) -> None:
        html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        must_start_hidden = [
            "btn-return-source",
            "note-title-input",
            "note-mode-badge",
            "save-status-pill",
            "btn-toggle-history",
            "btn-export-menu",
            "note-meta-bar",
            "history-drawer",
        ]
        for elem_id in must_start_hidden:
            m = re.search(rf'<[^>]*\bid="{re.escape(elem_id)}"[^>]*>', html)
            self.assertIsNotNone(m, f"Element #{elem_id} missing in index.html")
            tag = m.group(0)
            cls_m = re.search(r'\bclass="([^"]*)"', tag)
            self.assertIsNotNone(cls_m, f"Element #{elem_id} missing class attribute")
            classes = cls_m.group(1).split()
            self.assertIn("hidden", classes, f"Element #{elem_id} should start hidden")

    def test_enter_workspace_starts_in_idle_stage_and_expands_sidebar(self) -> None:
        app_js = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        fn = _extract_js_function(app_js, "async function enterWorkspace(")
        self.assertNotIn("openNoteById", fn)
        self.assertNotIn("lastNoteId", fn)
        self.assertNotIn("state.notes[0]", fn)
        self.assertIn("if (state.config.sidebarCollapsed)", fn)
        self.assertIn("state.config.sidebarCollapsed = false", fn)
        self.assertIn("api.save_config({ sidebarCollapsed: false })", fn)
        self.assertIn("els.appShell.classList.remove('focus-mode')", fn)
        self.assertIn("renderEmptyStage()", fn)

    def test_flush_pending_save_boolean_contract_and_error_recovery(self) -> None:
        app_js = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("saveInFlight: null,", app_js)
        fn = _extract_js_function(app_js, "async function flushPendingSave(")
        self.assertIn("if (state.saveInFlight) {", fn)
        self.assertIn("const prevOk = await state.saveInFlight;", fn)
        self.assertIn("if (!state.pendingSave || !state.activeNote) return true;", fn)
        self.assertIn("const targetNote = state.activeNote;", fn)
        self.assertIn("const targetId = targetNote.id;", fn)
        self.assertIn("const res = await api.save_note(targetNote);", fn)
        self.assertIn("state.notes.findIndex((n) => n.id === targetId)", fn)
        self.assertIn("if (state.activeNote?.id === targetId) {\n      state.pendingSave = true;\n      setSaveStatus('error');\n    }", fn)
        self.assertIn("state.saveInFlight = task;", fn)
        self.assertIn("state.saveInFlight = null;", fn)
        self.assertIn("return true;", fn)
        self.assertIn("return false;", fn)

    def test_close_active_note_and_open_note_concurrency_and_save_guards(self) -> None:
        app_js = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        close_fn = _extract_js_function(app_js, "async function closeActiveNote(")
        self.assertIn("const mySeq = ++state.openSeq;", close_fn)
        self.assertIn("const ok = await flushPendingSave();", close_fn)
        self.assertIn("if (!ok || mySeq !== state.openSeq) return false;", close_fn)
        self.assertIn("els.historyDrawer.classList.add('hidden');", close_fn)
        self.assertIn("closePopovers();", close_fn)
        self.assertIn("state.returnContext = null;", close_fn)
        self.assertIn("api.save_config({ lastNoteId: null })", close_fn)
        self.assertIn("els.appShell.classList.remove('focus-mode')", close_fn)
        self.assertIn("api.save_config({ sidebarCollapsed: false })", close_fn)
        self.assertIn("renderEmptyStage();", close_fn)

        open_fn = _extract_js_function(app_js, "async function openNoteById(")
        self.assertIn("const mySeq = ++state.openSeq;", open_fn)
        self.assertIn("const savedOk = await flushPendingSave();", open_fn)
        self.assertIn("if (!savedOk || mySeq !== state.openSeq) return false;", open_fn)
        self.assertIn("const prevEditor = state.activeEditor;\n  state.activeEditor = null;\n  state.activeNote = null;", open_fn)
        self.assertIn("syncNoteChromeVisibility(true);", open_fn)
        self.assertIn("return true;", open_fn)

        for create_sig in ("async function createNewNote(", "async function createFromTemplate("):
            create_fn = _extract_js_function(app_js, create_sig)
            self.assertIn("if (!(await flushPendingSave())) return;", create_fn)

        lock_fn = _extract_js_function(app_js, "async function triggerLock(")
        self.assertIn("state.pendingSave = false;", lock_fn)
        self.assertIn("const prevEditor = state.activeEditor;\n  state.activeEditor = null;\n  state.activeNote = null;", lock_fn)

    def test_empty_stage_and_chrome_visibility_and_minimalist_pills(self) -> None:
        app_js = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        app_css = (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")

        chrome_fn = _extract_js_function(app_js, "function syncNoteChromeVisibility(")
        for ref in (
            "els.titleInput.blur()",
            "els.titleInput.value = ''",
            "els.btnReturnSource.classList.add('hidden')",
            "els.titleInput.classList.toggle('hidden', !show)",
            "els.modeBadge.classList.toggle('hidden', !show)",
            "els.noteMetaBar.classList.toggle('hidden', !show)",
            "els.saveStatusPill.classList.toggle('hidden', !show)",
            "els.btnToggleHistory.classList.toggle('hidden', !show)",
            "els.btnExportMenu.classList.toggle('hidden', !show)",
        ):
            self.assertIn(ref, chrome_fn)

        empty_fn = _extract_js_function(app_js, "function renderEmptyStage(")
        self.assertIn("state.activeEditor = null;", empty_fn)
        self.assertIn("state.activeNote = null;", empty_fn)
        self.assertIn("syncNoteChromeVisibility(false);", empty_fn)
        self.assertIn("renderNoteList();", empty_fn)
        self.assertIn("选择或新建笔记", empty_fn)
        for mode, label in (("text", "图文"), ("sketch", "涂鸦"), ("mindmap", "导图"), ("topology", "拓扑")):
            self.assertIn(f'data-empty-create="{mode}"', empty_fn)
            self.assertIn(f"<span>{label}</span>", empty_fn)
        self.assertIn("createNewNote(btn.dataset.emptyCreate)", empty_fn)

        self.assertIn(".empty-state-title", app_css)
        self.assertIn(".empty-create-pills", app_css)
        self.assertIn(".empty-create-pill svg", app_css)

    def test_sidebar_toggle_click_and_trash_no_auto_jump_and_ctrl_s_guard(self) -> None:
        app_js = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        init_fn = _extract_js_function(app_js, "function initStaticUI(")

        # Clicking active card closes it; clicking inactive opens it; emptyBtn & actBtn & card protected by noteSwitchBusy
        self.assertGreaterEqual(init_fn.count("if (state.noteSwitchBusy) return;"), 2)
        self.assertIn("if (state.activeNote?.id === noteId) {\n        await closeActiveNote();\n      } else {\n        await openNoteById(noteId);\n      }", init_fn)

        # Return pill preserves returnContext until openNoteById succeeds
        self.assertIn("els.btnReturnSource.addEventListener('click', () => {\n    if (state.returnContext?.fromNoteId) {\n      openNoteById(state.returnContext.fromNoteId);\n    }\n  });", init_fn)

        # Trash / purge / restore / empty_trash never auto-open state.notes[0]
        self.assertNotIn("state.notes[0]", app_js)
        self.assertGreaterEqual(init_fn.count("await closeActiveNote({ skipFlush: true });"), 6)

        # Ctrl/Cmd + S checks state.activeNote and ok result
        self.assertIn("if (state.status?.unlocked && state.activeNote)", init_fn)
        self.assertIn("if (ok) notify('已保存', 'info');", init_fn)

    def test_sync_modal_and_history_drawer_idle_guards(self) -> None:
        sync_js = (REPO_ROOT / "web" / "js" / "sync_modal.js").read_text(encoding="utf-8")
        hist_js = (REPO_ROOT / "web" / "js" / "history_preview.js").read_text(encoding="utf-8")

        self.assertIn("activeTab = inboxItems.length > 0 || !state.activeNote ? 'recv' : 'send';", sync_js)
        self.assertIn("if (!state.pendingSave && !state.saveInFlight) return Promise.resolve(true);", sync_js)
        self.assertIn("return flushPendingSave().then((ok) => ok !== false).catch(() => false);", sync_js)

        toggle_fn = _extract_js_function(hist_js, "export function toggleHistoryDrawer(")
        self.assertIn("if (!state?.activeNote)", toggle_fn)
        self.assertIn("els?.historyDrawer?.classList.add('hidden');", toggle_fn)

    def test_v300_modals_modularization_races_ime_and_minimalist_copy(self) -> None:
        app_js = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        modals_js = (REPO_ROOT / "web" / "js" / "modals.js").read_text(encoding="utf-8")
        bridge_js = (REPO_ROOT / "web" / "js" / "bridge.js").read_text(encoding="utf-8")
        sync_js = (REPO_ROOT / "web" / "js" / "sync_modal.js").read_text(encoding="utf-8")
        hist_js = (REPO_ROOT / "web" / "js" / "history_preview.js").read_text(encoding="utf-8")
        studio_js = (REPO_ROOT / "web" / "js" / "ocr_studio.js").read_text(encoding="utf-8")
        ocr_set_js = (REPO_ROOT / "web" / "js" / "ocr_settings.js").read_text(encoding="utf-8")
        app_css = (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")

        # 1. modals.js extraction & restore_backup / search / export concurrency guards
        for exported_fn in (
            "export function bindModalsContext(",
            "export function renderUnlockScreen(",
            "export function openExportPopover(",
            "export function openSearchModal(",
            "export function openSettingsModal(",
            "export function openQuickCaptureModal(",
            "export function openRelayInlineModal(",
        ):
            self.assertIn(exported_fn, modals_js)
        self.assertIn("state.restoringBackup = true;", modals_js)
        self.assertIn("const seq = ++searchSeq;", modals_js)
        self.assertIn("e.isComposing || e.keyCode === 229", modals_js)

        # 2. app.js syncMeta write-back, triggerLock re-entrancy & save_asset 3rd noteId arg
        self.assertIn("targetNote.syncMeta = nextSyncMeta;", app_js)
        self.assertIn("if (state.lockingInProgress) return;", app_js)
        self.assertIn("if (state.restoringBackup || state.lockingInProgress || !state.status?.unlocked) return;", app_js)
        self.assertIn("api.save_asset(dataUrl, mime, targetNoteId)", app_js)
        self.assertGreaterEqual(app_js.count("e.isComposing || e.keyCode === 229"), 2)

        # 3. bridge.js forwards noteId and adapts macOS/Windows default device label
        self.assertIn("callPy('save_asset', dataUrl, mime, noteId)", bridge_js)
        self.assertIn("IS_MAC ? '润记 macOS' : '润记 Windows'", bridge_js)

        # 4. sync_modal.js early-state guards & pollBusy re-entrancy protection
        self.assertGreaterEqual(sync_js.count("if (!state)"), 3)
        self.assertGreaterEqual(sync_js.count("if (pollBusy) return;"), 2)

        # 5. history_preview.js & ocr_studio.js lock/switch epoch & sketch pointer capture guards
        self.assertIn("reqSeq !== previewReqSeq || !state?.status?.unlocked || state.openSeq !== startOpenSeq", hist_js)
        self.assertIn("sketchCanvas.setPointerCapture = () => {};", hist_js)
        self.assertIn("scan_lan_topology:", hist_js)
        self.assertIn("if (openEpoch !== studioEpoch) return;", studio_js)
        self.assertIn("runnote:note-switched", studio_js)

        # 6. Minimalist UI copy (<RULE[user_global]>) & macOS WKWebView CSS polish
        for src in (modals_js, sync_js, ocr_set_js):
            self.assertNotIn("relay-deploy-hint", src)
            self.assertNotIn("粘贴 synctool://relay", src)
            self.assertNotIn("放行 TCP", src)
        self.assertNotIn("羊脂浅色", modals_js)
        self.assertNotIn("墨玉深色", modals_js)
        self.assertIn('<option value="light">浅色</option>', modals_js)
        self.assertIn('<option value="dark">深色</option>', modals_js)
        self.assertIn("-webkit-appearance: none;", app_css)
        self.assertIn("-webkit-backdrop-filter: blur(8px);", app_css)


if __name__ == "__main__":
    unittest.main()
