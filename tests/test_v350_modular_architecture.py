"""Regression suite for RunNote v3.5.0 modular architecture (`runnote/domains/*` & `web/js/*`)."""

from __future__ import annotations

import inspect
import json
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import (
    AUTOPUSH_DEBOUNCE_SEC,
    DEFAULT_SYNC_LABEL,
    SAFE_EXTERNAL_DOC_EXTS,
    SYNC_STATE_MAP,
    RunNoteApi,
    _decode_data_url,
    _err,
    _normalize_sync_state,
)
from runnote.domains import (
    AiServicesApiMixin,
    AttachmentBlockRegistry,
    BlockExtractorDescriptor,
    DiagLogger,
    MediaOfficeApiMixin,
    NotesApiMixin,
    NoteTypeDescriptor,
    NoteTypeRegistry,
    RelayGate,
    SyncLanApiMixin,
    attachment_block_registry,
    diag_logger,
    note_type_registry,
)
from runnote.qr_codec import collect_note_asset_ids
from runnote.vault import VaultManager
from scripts import build_portable

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}


class V350ModularArchitectureTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.vm = VaultManager(self.root / "RunNoteConfig", kdf_params=FAST_KDF)
        self.vm.init_vault("password", "ModPass350")
        self.api = RunNoteApi(self.vm)
        diag_logger.clear()

    def tearDown(self) -> None:
        self.api.shutdown()
        self._tmp.cleanup()

    def test_01_diag_logger_ring_buffer_redaction_and_export_diagnostics(self) -> None:
        ring = DiagLogger(max_entries=200)
        for idx in range(245):
            ring.record("NOTE", "SAVE", f"step_{idx}", ok=(idx % 7 != 0), duration_ms=idx)
        entries = ring.entries()
        self.assertEqual(len(entries), 200)
        self.assertEqual(entries[0]["seq"], 46)
        self.assertEqual(entries[-1]["seq"], 245)
        self.assertEqual(entries[-1]["code"], "NOTE-SAVE")

        # Verify all 8 domain prefixes & strict redaction of paths, IPs, tokens, URIs, and hashes
        sample_hash = "ab" * 32
        dirty_detail = (
            r"file=C:\Users\alice\SecretNotes\plan.rn posix=/Users/alice/Library/RunNote/vault.json "
            f"ip=198.51.100.77:18620 v6=[2001:db8::9]:8443 password=MySuperSecret99 "
            f"Bearer eyJhbGciOiJIUzI1NiJ9.payload synctool://relay?u=https%3A%2F%2Fexample.com#k=secretfrag "
            f"asset={sample_hash} data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="
        )
        for dom in ("VAULT", "NOTE", "DOC", "VOICE", "OCR", "SYNC", "LAN", "UI"):
            rec = ring.record(dom, f"{dom}-CHECK", "verify", ok=False, duration_ms=12.6, detail=dirty_detail)
            self.assertEqual(rec["domain"], dom)
            self.assertEqual(rec["code"], f"{dom}-CHECK")
            self.assertEqual(rec["durationMs"], 13)
            det = rec["detail"]
            self.assertNotIn("alice", det)
            self.assertNotIn("198.51.100.77", det)
            self.assertNotIn("2001:db8::9", det)
            self.assertNotIn("MySuperSecret99", det)
            self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", det)
            self.assertNotIn("secretfrag", det)
            self.assertNotIn(sample_hash, det)
            self.assertNotIn("iVBORw0KGgo", det)

        rep = ring.export_report("4.0.0")
        self.assertEqual(rep["schema"], "runnote.diag.v1")
        self.assertEqual(rep["appVersion"], "4.0.0")
        self.assertEqual(rep["count"], 200)

        # Headless RunNoteApi.export_diagnostics() returns sanitized report + JSON
        self.api.create_note({"type": "text", "title": "机密纪要不得出现在诊断中"})
        headless = self.api.export_diagnostics()
        self.assertTrue(headless["ok"])
        self.assertIn("report", headless)
        self.assertIn("json", headless)
        self.assertNotIn("机密纪要不得出现在诊断中", headless["json"])
        self.assertNotIn(str(self.root), headless["json"])
        parsed_json = json.loads(headless["json"])
        self.assertEqual(parsed_json["appVersion"], "4.9.32")

        # Windowed RunNoteApi.export_diagnostics() writes via save file dialog (and handles cancel)
        out_diag = self.root / "exported_diag"
        self.api.attach_window(types.SimpleNamespace(create_file_dialog=lambda *_a, **_kw: str(out_diag)))
        saved = self.api.export_diagnostics()
        self.assertTrue(saved["ok"])
        self.assertTrue(saved["path"].endswith(".json"))
        self.assertTrue(Path(saved["path"]).is_file())
        disk_report = json.loads(Path(saved["path"]).read_text(encoding="utf-8"))
        self.assertEqual(disk_report["schema"], "runnote.diag.v1")

        self.api.attach_window(types.SimpleNamespace(create_file_dialog=lambda *_a, **_kw: None))
        cancelled = self.api.export_diagnostics()
        self.assertFalse(cancelled["ok"])
        self.assertTrue(cancelled.get("cancelled"))

    def test_02_relay_gate_unified_mode_status_passcode_and_network_block(self) -> None:
        for svc, expected_code in (("ocr", "OCR_DISABLED"), ("sync", "RELAY_DISABLED"), ("voice", "VOICE_DISABLED")):
            self.assertEqual(RelayGate.normalize_service(svc), svc)
            self.assertEqual(RelayGate.disabled_error_code(svc), expected_code)

            st_off = RelayGate.describe_state(svc, "offline")
            self.assertEqual(st_off["mode"], "offline")
            self.assertTrue(st_off["networkBlocked"])
            self.assertEqual(st_off["statusText"], "本地离线")

            st_builtin = RelayGate.describe_state(svc, "builtin")
            self.assertEqual(st_builtin["mode"], "builtin")
            self.assertTrue(st_builtin["networkBlocked"])
            self.assertEqual(st_builtin["statusText"], "未配置中继")

            st_cn = RelayGate.describe_state(svc, "builtin_cn")
            self.assertEqual(st_cn["mode"], "builtin_cn")
            self.assertFalse(st_cn["networkBlocked"])
            self.assertEqual(st_cn["statusText"], "官方默认中继")

            st_custom = RelayGate.describe_state(svc, "custom", custom_target="relay.internal.example:18620")
            self.assertEqual(st_custom["mode"], "custom")
            self.assertFalse(st_custom["networkBlocked"])
            self.assertEqual(st_custom["statusText"], "自定义中继: relay.internal.example:18620")

            st_unconf = RelayGate.describe_state(svc, "custom", custom_target="")
            self.assertFalse(st_unconf["configured"])
            self.assertEqual(st_unconf["statusText"], "未配置中继")

        self.assertTrue(RelayGate.is_network_blocked("builtin"))
        self.assertTrue(RelayGate.is_network_blocked("offline"))
        self.assertFalse(RelayGate.is_network_blocked("builtin_cn"))
        self.assertFalse(RelayGate.is_network_blocked("custom"))

        # Verify delegation to qr_codec.verify_cn_relay_passcode
        cn_code = "".join(map(chr, (49, 48, 48, 49, 120, 120, 98, 111, 120)))
        with mock.patch("runnote.domains.relay_gate.verify_cn_relay_passcode", wraps=runnote.qr_codec.verify_cn_relay_passcode) as m_ver:
            self.assertFalse(RelayGate.verify_passcode("wrong"))
            self.assertTrue(RelayGate.verify_passcode(cn_code))
            self.assertEqual(RelayGate.verify_seven_tap_passcode(cn_code), (True, "builtin_cn"))
            self.assertEqual(m_ver.call_count, 3)

        # Verify pure-local readiness checks in OCR & Voice ping endpoints
        with (
            mock.patch("runnote.domains.offline_ai.offline_ocr_ping", return_value={"ok": True, "latencyMs": 2, "statusText": "已就绪"}),
            mock.patch("runnote.domains.offline_ai.offline_voice_ping", return_value={"ok": True, "latencyMs": 1, "statusText": "已就绪"}),
        ):
            self.assertEqual(self.api.ocr_ping(), {"ok": True, "latencyMs": 2, "statusText": "已就绪"})
            self.assertEqual(self.api.voice_ping(), {"ok": True, "latencyMs": 1, "statusText": "已就绪"})

    def test_03_note_type_and_attachment_block_registries_roundtrip(self) -> None:
        self.assertTrue({"text", "sketch", "mindmap", "topology", "voice"}.issubset(note_type_registry.valid_types()))
        self.assertEqual(attachment_block_registry.kinds(), ["doc", "voice", "videoAttachments", "table", "gif", "image"])

        custom_aid = "cd" * 32

        def _kanban_extractor(content: dict) -> tuple[list[str], str]:
            cards = [str(c.get("title", "")).strip() for c in (content.get("cards") or []) if isinstance(c, dict)]
            return cards, ("看板 · " + " / ".join(cards[:3]))[:96] if cards else "空白看板"

        kanban_desc = NoteTypeDescriptor(
            type_id="kanban",
            label="看板",
            default_title="未命名看板",
            default_content_factory=lambda: {"columns": ["待办", "进行中", "已完成"], "cards": []},
            search_excerpt_extractor=_kanban_extractor,
        )
        formula_block = BlockExtractorDescriptor(
            kind="formula",
            search_extractor=lambda c, _h, _m: [str(f.get("latex", "")) for f in (c.get("formulas") or []) if isinstance(f, dict)],
            asset_extractor=lambda c, _h, _m: [str(f.get("previewAsset")) for f in (c.get("formulas") or []) if isinstance(f, dict) and f.get("previewAsset")],
            excerpt_fallback=lambda c, _h, _m: f"[公式 · {len(c.get('formulas') or [])}]" if c.get("formulas") else "",
            priority=25,
        )

        note_type_registry.register(kanban_desc)
        attachment_block_registry.register(formula_block)
        try:
            # 1. Custom NoteType roundtrip create -> save -> search in VaultManager
            kn_note, kn_sum = self.vm.create_note({"type": "kanban", "title": ""})
            self.assertEqual(kn_note["title"], "未命名看板")
            self.assertEqual(kn_sum["excerpt"], "空白看板")
            kn_note["content"]["cards"] = [{"title": "模块化重构里程碑ALPHA"}, {"title": "SQLite全文检索预研"}]
            _, kn_sum2 = self.vm.save_note(kn_note)
            self.assertIn("模块化重构里程碑ALPHA", kn_sum2["excerpt"])
            hits = self.vm.search_notes("里程碑ALPHA")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["id"], kn_note["id"])

            # 2. Custom AttachmentBlock search & asset ref extraction roundtrip via VaultManager
            txt_note, txt_sum = self.vm.create_note(
                {
                    "type": "text",
                    "title": "物理推导",
                    "content": {
                        "html": "<p></p>",
                        "embeds": [],
                        "formulas": [{"id": "f1", "latex": "EULER_LAGRANGE_TOKEN", "previewAsset": custom_aid}],
                    },
                }
            )
            self.assertEqual(txt_sum["excerpt"], "[公式 · 1]")
            f_hits = self.vm.search_notes("EULER_LAGRANGE_TOKEN")
            self.assertEqual(len(f_hits), 1)
            self.assertEqual(f_hits[0]["id"], txt_note["id"])
            self.assertIn(custom_aid, collect_note_asset_ids(txt_note))
        finally:
            self.assertTrue(note_type_registry.unregister("kanban"))
            self.assertTrue(attachment_block_registry.unregister("formula"))
            self.assertFalse(note_type_registry.unregister("text"))
            self.assertFalse(attachment_block_registry.unregister("image"))

    def test_04_line_counts_facade_exports_build_portable_and_frontend_modules(self) -> None:
        # 1. Line-count hygiene check
        api_py = REPO_ROOT / "runnote" / "api.py"
        api_lines = len(api_py.read_text(encoding="utf-8").splitlines())
        self.assertLess(api_lines, 300, f"runnote/api.py must be < 300 lines, got {api_lines}")

        domain_files = sorted((REPO_ROOT / "runnote" / "domains").glob("*.py"))
        self.assertGreaterEqual(len(domain_files), 8)
        for df in domain_files:
            raw = df.read_bytes().replace(b"\r\n", b"\n")
            self.assertNotIn(b"\r", raw, f"Bare CR found in {df.name}")
            n_lines = len(raw.decode("utf-8").splitlines())
            self.assertLess(n_lines, 500, f"runnote/domains/{df.name} must be < 500 lines, got {n_lines}")

        # 2. Facade re-exports & pywebview method inheritance introspection
        self.assertTrue(issubclass(RunNoteApi, (NotesApiMixin, MediaOfficeApiMixin, AiServicesApiMixin, SyncLanApiMixin)))
        self.assertIsInstance(DEFAULT_SYNC_LABEL, str)
        self.assertIn("waiting", SYNC_STATE_MAP)
        self.assertGreater(AUTOPUSH_DEBOUNCE_SEC, 0)
        self.assertIn(".docx", SAFE_EXTERNAL_DOC_EXTS)
        self.assertFalse(_err("x")["ok"])
        self.assertEqual(_normalize_sync_state({"state": "waiting"})["state"], "pending")
        self.assertEqual(_decode_data_url("data:text/plain;base64,YWJj"), (b"abc", "text/plain"))

        bridged = {
            name
            for name in dir(self.api)
            if not name.startswith("_") and inspect.ismethod(getattr(self.api, name))
        }
        for required_method in (
            "get_vault_status",
            "unlock_vault",
            "list_notes",
            "save_note",
            "save_asset",
            "insert_video_as_gif",
            "office_open_external",
            "pdf_recognize_zones",
            "ocr_ping",
            "voice_translate",
            "sync_get_status",
            "scan_lan_topology",
            "export_diagnostics",
        ):
            self.assertIn(required_method, bridged)

        # 3. scripts/build_portable.py sqlite3 & --collect-submodules runnote
        self.assertNotIn("sqlite3", build_portable.EXCLUDED_STDLIB_MODULES)
        bp_src = (REPO_ROOT / "scripts" / "build_portable.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(bp_src.count('"runnote"'), 2)
        self.assertGreaterEqual(bp_src.count('"--collect-submodules"'), 2)

        # 4. Frontend modular files & pure LF check
        required_js = [
            REPO_ROOT / "web" / "js" / "core" / "registry.js",
            REPO_ROOT / "web" / "js" / "core" / "relay-card.js",
            REPO_ROOT / "web" / "js" / "editors" / "text" / "table-tools.js",
            REPO_ROOT / "web" / "js" / "editors" / "text" / "preview-ink.js",
            REPO_ROOT / "web" / "js" / "editors" / "text" / "image-layout.js",
            REPO_ROOT / "web" / "js" / "editors" / "voice" / "markers.js",
        ]
        for jp in required_js:
            self.assertTrue(jp.is_file(), f"Missing {jp}")
            raw_js = jp.read_bytes().replace(b"\r\n", b"\n")
            self.assertNotIn(b"\r", raw_js, f"Bare CR found in {jp}")
            self.assertTrue(raw_js.endswith(b"\n"), f"Missing trailing LF in {jp}")

    def test_05_frontend_js_syntax_and_esm_imports(self) -> None:
        js_root = REPO_ROOT / "web" / "js"
        js_files = sorted(js_root.rglob("*.js"))
        self.assertGreaterEqual(len(js_files), 20)

        # 1. Pure-Python ES module import/export integrity check (runs even without Node)
        export_decl_re = re.compile(
            r"^\s*export\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z_$][\w$]*)",
            re.M,
        )
        export_list_re = re.compile(r"export\s*\{([^}]+)\}")
        import_named_re = re.compile(
            r"import\s*\{([^}]+)\}\s*from\s*['\"](\.[^'\"]+)['\"]",
            re.S,
        )
        import_path_re = re.compile(r"import\s+[^'\"]*?from\s*['\"](\.[^'\"]+)['\"]", re.S)

        exports_by_file: dict[Path, set[str]] = {}
        sources: dict[Path, str] = {}
        for jf in js_files:
            src = jf.read_text(encoding="utf-8")
            sources[jf] = src
            names = set(export_decl_re.findall(src))
            for block in export_list_re.findall(src):
                for item in block.split(","):
                    part = item.strip()
                    if not part:
                        continue
                    if " as " in part:
                        names.add(part.split(" as ", 1)[1].strip())
                    else:
                        names.add(part)
            exports_by_file[jf.resolve()] = names

        for jf, src in sources.items():
            for rel in import_path_re.findall(src):
                target = (jf.parent / rel).resolve()
                self.assertTrue(
                    target.is_file(),
                    f"Broken JS import in {jf.relative_to(REPO_ROOT)}: {rel}",
                )
            for names_block, rel in import_named_re.findall(src):
                target = (jf.parent / rel).resolve()
                exported = exports_by_file.get(target, set())
                for item in names_block.split(","):
                    part = re.sub(r"//.*", "", item).strip()
                    if not part:
                        continue
                    sym = part.split(" as ", 1)[0].strip() if " as " in part else part
                    self.assertIn(
                        sym,
                        exported,
                        f"Missing export '{sym}' in {target.relative_to(REPO_ROOT)} "
                        f"(imported by {jf.relative_to(REPO_ROOT)})",
                    )

        # 2. Full JS parser/syntax check (catches SyntaxError & duplicate const/let)
        node_bin = shutil.which("node")
        if node_bin:
            failures: list[str] = []
            for jf in js_files:
                proc = subprocess.run(
                    [node_bin, "--check", "--input-type=module"],
                    input=jf.read_bytes(),
                    capture_output=True,
                )
                if proc.returncode != 0:
                    err = proc.stderr.decode("utf-8", errors="replace").strip()
                    failures.append(f"{jf.relative_to(REPO_ROOT)}:\n{err}")
            self.assertEqual(failures, [], "JS syntax check failed:\n" + "\n\n".join(failures))


if __name__ == "__main__":
    unittest.main()
