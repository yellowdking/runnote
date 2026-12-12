"""Regression suite for RunNote v4.1.0 Incremental Attachment Sync, Rolling Snapshots & In-Memory FTS5 Search."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import RunNoteApi, SnapshotsApiMixin
from runnote.domains import FtsSearchIndex, MAX_LOCAL_SNAPSHOTS, tokenize_for_fts
from runnote.office_codec import DOCX_MIME, PPTX_MIME, XLSX_MIME, build_docx_bytes, build_pptx_bytes, build_xlsx_bytes
from runnote.qr_codec import _EXT_TO_MIME, import_pulled_parcel_into_vault, stage_parcel_files_for_send
from runnote.sync_engine import SYNCTOOL_APP_ID, SYNCTOOL_SCHEMA, SyncEngine
from runnote.vault import VaultManager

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
    "web/js/editors/sketch-editor.js": "650175874C9D33BB70B3618948DCCF58034E39E7FE4F9E531C29E0B528802BAA",
    "web/js/editors/mindmap-editor.js": "BC4A09B65DB153A33649C3C6DDBA37F8D3D69214CB73A9284C731D84811ED44B",
    "web/js/editors/topology-editor.js": "F3F5C5C6112EAFC2EDF1577F09EFEF1AD95735EF0E579ABA5AD9F8C1FDD8E7E9",
}

SAMPLE_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _build_searchable_pdf(text_str: str) -> bytes:
    safe_txt = (
        text_str.encode("latin-1", errors="replace")
        .replace(b"\\", b"\\\\")
        .replace(b"(", b"\\(")
        .replace(b")", b"\\)")
    )
    stream = b"BT /F1 16 Tf 72 740 Td (" + safe_txt + b") Tj ET"
    objs = [
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 1 0 R >> >> /Contents 3 0 R >>",
        b"<< /Type /Catalog /Pages 2 0 R >>",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offs = [0]
    for idx, ob in enumerate(objs, 1):
        offs.append(len(buf))
        buf.extend(f"{idx} 0 obj\n".encode("ascii") + ob + b"\nendobj\n")
    xref = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for o in offs[1:]:
        buf.extend(f"{o:010d} 00000 n \n".encode("ascii"))
    buf.extend(f"trailer\n<< /Size {len(objs) + 1} /Root 5 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(buf)


class V410IncrementalSyncAndFtsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.vm = VaultManager(self.root / "RunNoteConfig", kdf_params=FAST_KDF)
        self.vm.init_vault("password", "Pass410!Safe")
        self.api = RunNoteApi(self.vm)

    def tearDown(self) -> None:
        self.api.shutdown()
        self._tmp.cleanup()

    def test_01_fts5_cjk_english_tags_ocr_voice_and_attachments_with_scopes(self) -> None:
        tok = tokenize_for_fts("润记增量同步测试 Engine_V410")
        for expected_tok in ("润", "记", "润记", "增量", "同步", "测试", "engine_v410", "engine", "v410"):
            self.assertIn(expected_tok, tok.split())

        # 1. Text note with CJK phrase, English, and #tag
        n_txt = self.api.create_note({
            "type": "text",
            "title": "润记桌面端设计纪要",
            "tags": ["里程碑架构", "Release410"],
            "content": {
                "html": "<p>前缀段落内容用于测试上下文摘要提取，核心验证增量同步测试与 QuantumMesh 路由收敛表现，尾部补充说明文字。</p>",
                "embeds": [],
            },
        })["note"]

        # 2. Note with .docx + .xlsx + .pptx + .pdf attachments (no previewText on note dict -> extracted from encrypted .rna!)
        docx_bytes = build_docx_bytes("# 采购合同\n\n第十二条：违约赔偿上限为壹佰万元整（CLAUSE_DOCX_9001）。")
        xlsx_bytes = build_xlsx_bytes([{"name": "Q4预算", "rows": [["科目", "代号"], ["专线带宽", "SHEET_CELL_7721"]]}])
        pptx_bytes = build_pptx_bytes([{"title": "年度复盘", "body": "达成率 SLIDE_DECK_5530"}])
        pdf_bytes = _build_searchable_pdf("Confidential Appendix PDF_VECTOR_3319 End")

        docx_aid, _ = self.vm.save_asset_bytes(docx_bytes, DOCX_MIME)
        xlsx_aid, _ = self.vm.save_asset_bytes(xlsx_bytes, XLSX_MIME)
        pptx_aid, _ = self.vm.save_asset_bytes(pptx_bytes, PPTX_MIME)
        pdf_aid, _ = self.vm.save_asset_bytes(pdf_bytes, "application/pdf")

        n_att = self.api.create_note({
            "type": "text",
            "title": "归档材料包",
            "content": {
                "html": '<p>请查阅随附文档</p><div class="rn-doc-block" data-doc-id="d1"></div>',
                "embeds": [],
                "docAttachments": [
                    {"id": "d1", "assetId": docx_aid, "fileName": "采购合同.docx", "mime": DOCX_MIME},
                    {"id": "d2", "assetId": xlsx_aid, "fileName": "预算.xlsx", "mime": XLSX_MIME},
                    {"id": "d3", "assetId": pptx_aid, "fileName": "复盘.pptx", "mime": PPTX_MIME},
                    {"id": "d4", "assetId": pdf_aid, "fileName": "附录.pdf", "mime": "application/pdf"},
                ],
            },
        })["note"]

        # 3. Voice note with transcript, summaryNote, and timestamped marker annotation
        n_voice = self.api.create_note({
            "type": "voice",
            "title": "周会录音",
            "content": {
                "segments": [],
                "durationMs": 45000,
                "transcript": "开场讨论网关双活演练节奏与灰度和回滚窗口。",
                "summaryNote": "决议周四凌晨执行灰度切换",
                "annotations": [
                    {"id": "a1", "timestampMs": 12000, "text": "重点核对核心交换机冷备告警"},
                ],
            },
        })["note"]

        # 4. Image OCR note
        n_ocr = self.api.create_note({
            "type": "text",
            "title": "白板拍照",
            "content": {"html": "<p>现场照片</p>", "embeds": []},
        })["note"]
        self.vm.update_note_ocr_text(n_ocr["id"], "白板手写公式 WHITEBOARD_EIGEN_8848 推导过程")

        # Empty query preserves backward compatibility (top active notes, matchSource="content")
        empty_all = self.api.search_notes("")["results"]
        self.assertGreaterEqual(len(empty_all), 4)
        self.assertEqual(empty_all[0]["matchSource"], "content")

        # Single-char CJK ("润"), 2-char CJK ("增量"), multi-char CJK ("增量同步测试"), English ("QuantumMesh")
        self.assertIn(n_txt["id"], [r["id"] for r in self.api.search_notes("润")["results"]])
        self.assertIn(n_txt["id"], [r["id"] for r in self.api.search_notes("增量")["results"]])
        phrase_hits = self.api.search_notes("增量同步测试")["results"]
        self.assertEqual(phrase_hits[0]["id"], n_txt["id"])
        self.assertEqual(phrase_hits[0]["matchSource"], "content")
        self.assertIn("增量同步测试", phrase_hits[0]["snippet"])

        en_hits = self.api.search_notes("quantummesh")["results"]
        self.assertEqual([r["id"] for r in en_hits], [n_txt["id"]])

        # #tag search
        tag_hits = self.api.search_notes("#里程碑架构")["results"]
        self.assertEqual([r["id"] for r in tag_hits], [n_txt["id"]])
        self.assertEqual(tag_hits[0]["matchSource"], "tag")

        # Attachment deep search (.docx, .xlsx, .pptx, .pdf) + scope="attachment"
        for kw in ("违约赔偿上限", "CLAUSE_DOCX_9001", "SHEET_CELL_7721", "SLIDE_DECK_5530", "PDF_VECTOR_3319"):
            hits_all = self.api.search_notes(kw)["results"]
            self.assertEqual([r["id"] for r in hits_all], [n_att["id"]], f"Failed all-scope search for {kw}")
            self.assertEqual(hits_all[0]["matchSource"], "attachment")
            self.assertIn(kw, hits_all[0]["snippet"])

            hits_att = self.api.search_notes(kw, scope="attachment")["results"]
            self.assertEqual([r["id"] for r in hits_att], [n_att["id"]])
            self.assertEqual(self.api.search_notes(kw, scope="voice")["results"], [])
            self.assertEqual(self.api.search_notes(kw, scope="ocr")["results"], [])

        # Voice transcript, summaryNote, and marker search + scope="voice"
        for v_kw in ("网关双活演练", "灰度切换", "核心交换机冷备告警"):
            vh = self.api.search_notes(v_kw, scope="all")["results"]
            self.assertEqual([r["id"] for r in vh], [n_voice["id"]])
            self.assertEqual(vh[0]["matchSource"], "voice")
            self.assertIn(v_kw, vh[0]["snippet"])
            self.assertEqual([r["id"] for r in self.api.search_notes(v_kw, scope="voice")["results"]], [n_voice["id"]])
            self.assertEqual(self.api.search_notes(v_kw, scope="text")["results"], [])

        # OCR search + scope="ocr"
        oh = self.api.search_notes("WHITEBOARD_EIGEN_8848", scope="ocr")["results"]
        self.assertEqual([r["id"] for r in oh], [n_ocr["id"]])
        self.assertEqual(oh[0]["matchSource"], "ocr")
        self.assertIn("WHITEBOARD_EIGEN_8848", oh[0]["snippet"])
        self.assertEqual(self.api.search_notes("WHITEBOARD_EIGEN_8848", scope="attachment")["results"], [])

        # Graceful pure-Python fallback if an exotic build lacks SQLite FTS5
        fallback_idx = FtsSearchIndex()
        fallback_idx._fts5_supported = False
        fallback_idx.rebuild(self.vm, self.vm._index)
        fb_hits = fallback_idx.search("违约赔偿上限", scope="attachment")
        self.assertEqual([r["id"] for r in fb_hits], [n_att["id"]])

    def test_02_zero_plaintext_security_invariant_and_warm_encrypted_doc_cache(self) -> None:
        secrets_list = [
            "SECRET_TITLE_绝密标题_9911",
            "SECRET_TAG_绝密标签_9922",
            "SECRET_BODY_绝密正文_9933",
            "SECRET_DOCX_绝密合同附件_9944",
            "SECRET_PDF_VECTOR_PAYLOAD_9955",
            "SECRET_VOICE_绝密会议转写_9966",
            "SECRET_MARKER_绝密时间点批注_9977",
            "SECRET_OCR_绝密图片手写_9988",
        ]
        docx_aid, _ = self.vm.save_asset_bytes(build_docx_bytes(secrets_list[3]), DOCX_MIME)
        pdf_aid, _ = self.vm.save_asset_bytes(_build_searchable_pdf(secrets_list[4]), "application/pdf")

        n1 = self.api.create_note({
            "type": "text",
            "title": secrets_list[0],
            "tags": [secrets_list[1]],
            "content": {
                "html": f"<p>{secrets_list[2]}</p>",
                "embeds": [],
                "docAttachments": [
                    {"id": "sd1", "assetId": docx_aid, "fileName": "secret.docx", "mime": DOCX_MIME},
                    {"id": "sd2", "assetId": pdf_aid, "fileName": "secret.pdf", "mime": "application/pdf"},
                ],
            },
        })["note"]
        self.vm.update_note_ocr_text(n1["id"], secrets_list[7])

        n2 = self.api.create_note({
            "type": "voice",
            "title": "加密录音",
            "content": {
                "segments": [],
                "durationMs": 5000,
                "transcript": secrets_list[5],
                "annotations": [{"id": "m1", "timestampMs": 1000, "text": secrets_list[6]}],
            },
        })["note"]

        # Trigger FTS5 queries across all indexed fields while unlocked
        for s in secrets_list:
            res = self.api.search_notes(s)
            self.assertTrue(res["ok"])
            self.assertGreaterEqual(len(res["results"]), 1, f"Expected FTS hit for {s}")

        self.assertTrue((self.vm.data_dir / "doc_text_cache.enc").is_file())
        self.assertIsNotNone(self.vm._fts._conn)

        # Lock vault -> SQLite :memory: connection MUST be closed and discarded
        self.assertTrue(self.api.lock_vault()["ok"])
        self.assertIsNone(self.vm._fts._conn)
        self.assertEqual(self.vm._fts._docs, {})
        self.assertEqual(self.vm._fts._doc_cache, {})

        # Scan EVERY file on disk recursively: zero .db/.sqlite files AND zero secret bytes anywhere!
        scanned_files = 0
        for fpath in self.vm.data_dir.rglob("*"):
            if not fpath.is_file():
                continue
            scanned_files += 1
            self.assertNotIn(
                fpath.suffix.lower(),
                (".db", ".sqlite", ".sqlite3", ".wal", ".shm"),
                f"Forbidden SQLite disk file found: {fpath}",
            )
            raw = fpath.read_bytes()
            for secret in secrets_list:
                self.assertNotIn(
                    secret.encode("utf-8"),
                    raw,
                    f"Plaintext secret {secret!r} leaked in {fpath}",
                )
        self.assertGreaterEqual(scanned_files, 8)

        # Unlock again -> warm encrypted doc_text_cache.enc restores instant search without re-parsing
        self.assertTrue(self.api.unlock_vault("Pass410!Safe")["ok"])
        self.assertEqual(self.api.search_notes(secrets_list[3], scope="attachment")["results"][0]["id"], n1["id"])
        self.assertEqual(self.api.search_notes(secrets_list[6], scope="voice")["results"][0]["id"], n2["id"])

    def test_03_attachment_level_incremental_sync_and_bidirectional_reuse(self) -> None:
        # Prepare sender vault + engine and receiver vault + engine
        fake_bin = self.root / "synctool.exe"
        fake_bin.write_bytes(b"fake-synctool")
        sender_engine = SyncEngine(self.vm, bin_path=fake_bin)

        recv_vm = VaultManager(self.root / "ReceiverConfig", kdf_params=FAST_KDF)
        recv_vm.init_vault("local", "")
        recv_engine = SyncEngine(recv_vm, bin_path=fake_bin)

        peer_a = "a1" * 16
        peer_b = "b2" * 16

        def _seed_engine(eng: SyncEngine, local_id: str, peer_id: str, peer_lbl: str) -> None:
            cfg = eng._ensure_hydrated()
            (cfg / "keystore.json").write_text(
                json.dumps({
                    "version": 1,
                    "master_seed_b64u": "SEED",
                    "local_label": "Desktop",
                    "device_id": local_id,
                    "relays": {"r1": {"relay_id": "r1", "endpoint": "https://relay.example:443", "is_default": True}},
                    "devices": {peer_id: {"device_id": peer_id, "label": peer_lbl, "platform": "ios", "paired_at": 1700000000}},
                }),
                encoding="utf-8",
            )
            eng._write_sync_meta(cfg, {"relayMode": "custom", "deviceLabel": "Desktop", "deviceId": local_id})
            eng._persist_state()

        _seed_engine(sender_engine, peer_a, peer_b, "iPhone")
        _seed_engine(recv_engine, peer_b, peer_a, "Windows")

        try:
            img_aid, _ = self.vm.save_asset_bytes(SAMPLE_PNG_BYTES, "image/png")
            pdf_aid, _ = self.vm.save_asset_bytes(_build_searchable_pdf("Incremental Sync PDF"), "application/pdf")
            note, _ = self.vm.create_note({
                "type": "text",
                "title": "增量同步方案",
                "content": {
                    "html": f'<p>第一版正文</p><figure data-asset-id="{img_aid}"></figure><div class="rn-doc-block" data-doc-id="p1"></div>',
                    "embeds": [],
                    "docAttachments": [{"id": "p1", "assetId": pdf_aid, "fileName": "spec.pdf", "mime": "application/pdf"}],
                },
            })
            nid = note["id"]

            sent_parcels: list[dict] = []

            def fake_cli_send(cmd, **kwargs):
                parcel_dir = Path(tempfile.mkdtemp(dir=self.root, prefix="wire_"))
                inline_meta = {}
                copied_files: list[str] = []
                for i, arg in enumerate(cmd):
                    if arg == "--inline-json":
                        inline_meta = json.loads(Path(cmd[i + 1]).read_text(encoding="utf-8"))
                    elif arg == "--file":
                        fp_str, role = cmd[i + 1].rsplit(":", 1)
                        src_p = Path(fp_str)
                        dst_p = parcel_dir / src_p.name
                        dst_p.write_bytes(src_p.read_bytes())
                        copied_files.append((str(dst_p), role))
                sent_parcels.append({"inline": inline_meta, "files": copied_files})
                out = json.dumps({"type": "result", "data": {"mode": "spool", "msg_id": "m1", "item_id": f"it_{len(sent_parcels)}", "total_bytes": 512}})
                return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

            # 1st send to peer_B -> uploads 2 binary asset blobs (reused == 0, uploaded == 2)
            with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli_send):
                r1 = sender_engine.send_note(peer_b, nid)
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["uploadedAssetCount"], 2)
            self.assertEqual(r1["reusedAssetCount"], 0)
            self.assertFalse(r1["incremental"])
            p1_asset_files = [f for f, role in sent_parcels[-1]["files"] if role == "asset"]
            self.assertEqual(len(p1_asset_files), 2)

            # Receiver imports 1st parcel via pull_inbox -> saves both assets & records syncedAssetIds for peer_A!
            p1 = sent_parcels[-1]
            manifest_1 = {
                "app_id": SYNCTOOL_APP_ID,
                "schema": SYNCTOOL_SCHEMA,
                "sender": {"device_id": peer_a, "label": "Windows", "platform": "windows"},
                "inline_payload": p1["inline"],
                "blobs": [],
            }
            imp1 = recv_engine._import_pulled_parcel(manifest_1, [f for f, _ in p1["files"]])
            self.assertEqual(len(imp1), 1)
            self.assertEqual(imp1[0]["action"], "created")
            self.assertEqual(imp1[0]["missingAssetIds"], [])
            self.assertEqual(recv_vm.get_peer_synced_asset_ids(nid, peer_a), {img_aid, pdf_aid})

            # Edit note text ONLY on sender -> 2nd send to peer_B uploads ZERO asset blobs!
            cur = self.vm.get_note(nid)
            cur["content"]["html"] = cur["content"]["html"].replace("第一版正文", "第二版仅改文字不改附件")
            self.vm.save_note(cur)

            with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli_send):
                r2 = sender_engine.send_note(peer_b, nid)
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["uploadedAssetCount"], 0)
            self.assertEqual(r2["reusedAssetCount"], 2)
            self.assertTrue(r2["incremental"])
            p2 = sent_parcels[-1]
            self.assertEqual([f for f, role in p2["files"] if role == "asset"], [])
            self.assertEqual(p2["inline"]["assetCount"], 0)
            self.assertEqual(set(p2["inline"]["reusedAssetIds"]), {img_aid, pdf_aid})
            self.assertTrue(p2["inline"]["incremental"])

            # Receiver imports 2nd incremental parcel -> fast-forwards text while keeping all 2 assets intact!
            manifest_2 = {
                "app_id": SYNCTOOL_APP_ID,
                "schema": SYNCTOOL_SCHEMA,
                "sender": {"device_id": peer_a, "label": "Windows", "platform": "windows"},
                "inline_payload": p2["inline"],
                "blobs": [],
            }
            imp2 = import_pulled_parcel_into_vault(recv_vm, manifest_2, [f for f, _ in p2["files"]], ext_to_mime=_EXT_TO_MIME)
            self.assertEqual(imp2[0]["action"], "updated")
            self.assertEqual(imp2[0]["reusedAssetCount"], 2)
            self.assertEqual(imp2[0]["missingAssetIds"], [])
            self.assertIn("第二版仅改文字不改附件", recv_vm.get_note(nid)["content"]["html"])

            # Reverse sync: Receiver edits text and sends back to peer_A -> ALSO skips re-uploading both shared assets!
            recv_note = recv_vm.get_note(nid)
            recv_note["content"]["html"] = recv_note["content"]["html"].replace("第二版仅改文字不改附件", "手机端反向批注")
            recv_vm.save_note(recv_note)
            with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli_send):
                r_rev = recv_engine.send_note(peer_a, nid)
            self.assertTrue(r_rev["ok"])
            self.assertEqual(r_rev["uploadedAssetCount"], 0)
            self.assertEqual(r_rev["reusedAssetCount"], 2)
            self.assertTrue(r_rev["incremental"])

            # Add 3rd attachment (.docx) on sender -> 3rd send uploads ONLY the 1 new .docx blob!
            docx_aid, _ = self.vm.save_asset_bytes(build_docx_bytes("新增第三份附件"), DOCX_MIME)
            cur3 = self.vm.get_note(nid)
            cur3["content"]["docAttachments"].append({"id": "d3", "assetId": docx_aid, "fileName": "new.docx", "mime": DOCX_MIME})
            self.vm.save_note(cur3)

            with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli_send):
                r3 = sender_engine.send_note(peer_b, nid)
            self.assertTrue(r3["ok"])
            self.assertEqual(r3["uploadedAssetCount"], 1)
            self.assertEqual(r3["reusedAssetCount"], 2)
            self.assertTrue(r3["incremental"])
            p3 = sent_parcels[-1]
            self.assertEqual(len([f for f, role in p3["files"] if role == "asset"]), 1)
            self.assertEqual(p3["inline"]["assets"][0]["assetId"], docx_aid)

            # Unpaired oneshot staging (`known_asset_ids=None`) MUST bundle all 3 assets in full!
            s_dir, _, os_specs, os_meta = sender_engine._stage_note_for_send(nid)
            try:
                os_assets = [p for p, role in os_specs if role == "asset"]
                self.assertEqual(len(os_assets), 3)
                self.assertEqual(os_meta["assetCount"], 3)
                self.assertEqual(os_meta["reusedAssetIds"], [])
                self.assertFalse(os_meta["incremental"])
            finally:
                for f in s_dir.glob("*"):
                    f.unlink(missing_ok=True)
                s_dir.rmdir()
        finally:
            sender_engine.close()
            recv_engine.close()
            recv_vm.force_clear_memory()

    def test_04_rolling_local_snapshots_crud_cap_auto_unlock_and_traversal_guard(self) -> None:
        # Plant unrelated backup files to ensure rolling snapshot prune NEVER touches them
        self.vm.backups_dir.mkdir(parents=True, exist_ok=True)
        keep_manifest_bak = self.vm.backups_dir / "vault_20260101_000000.json.bak"
        keep_prerestore = self.vm.backups_dir / "pre_restore_20260101_000000.rnbak"
        keep_manifest_bak.write_text("{}", encoding="utf-8")
        keep_prerestore.write_bytes(b"keep")

        self.assertEqual(self.api.list_local_snapshots()["snapshots"], [])

        # Create a note in V1 state and take first snapshot
        n_snap = self.api.create_note({
            "type": "text",
            "title": "快照前版本 V1",
            "content": {"html": "<p>SNAPSHOT_STATE_V1</p>", "embeds": []},
        })["note"]
        c1 = self.api.create_local_snapshot()
        self.assertTrue(c1["ok"])
        snap_v1_id = c1["snapshot"]["id"]
        self.assertTrue(snap_v1_id.startswith("snap_"))
        self.assertTrue(snap_v1_id.endswith(".rnbak"))
        self.assertGreater(c1["snapshot"]["sizeBytes"], 100)

        # Create 6 more snapshots -> capped at MAX_LOCAL_SNAPSHOTS == 5, oldest pruned
        created_ids = [snap_v1_id]
        for i in range(6):
            res_i = self.api.create_local_snapshot()
            self.assertTrue(res_i["ok"])
            created_ids.append(res_i["snapshot"]["id"])
            self.assertLessEqual(len(res_i["snapshots"]), MAX_LOCAL_SNAPSHOTS)

        listed = self.api.list_local_snapshots()
        self.assertTrue(listed["ok"])
        self.assertEqual(len(listed["snapshots"]), MAX_LOCAL_SNAPSHOTS)
        # Newest 5 retained in reverse chronological order
        self.assertEqual([s["id"] for s in listed["snapshots"]], list(reversed(created_ids[-MAX_LOCAL_SNAPSHOTS:])))
        self.assertTrue(keep_manifest_bak.is_file())
        self.assertTrue(keep_prerestore.is_file())

        # Path traversal & invalid snapshot_id rejected cleanly
        for bad_id in ("../vault.json", "..\\vault.json", "pre_restore_20260101_000000.rnbak", "evil.rnbak", "snap_bad.rnbak", ""):
            r_bad_del = self.api.delete_local_snapshot(bad_id)
            self.assertFalse(r_bad_del["ok"])
            self.assertEqual(r_bad_del["code"], "INVALID_ARGUMENT")
            r_bad_res = self.api.restore_local_snapshot(bad_id)
            self.assertFalse(r_bad_res["ok"])
            self.assertEqual(r_bad_res["code"], "INVALID_ARGUMENT")

        # Delete top snapshot -> 4 left
        top_id = listed["snapshots"][0]["id"]
        del_res = self.api.delete_local_snapshot(top_id)
        self.assertTrue(del_res["ok"])
        self.assertEqual(len(del_res["snapshots"]), 4)
        self.assertNotIn(top_id, [s["id"] for s in del_res["snapshots"]])

        # Mutate vault (delete n_snap permanently), then restore a kept snapshot -> n_snap comes back!
        target_snap_id = del_res["snapshots"][0]["id"]
        self.api.delete_note(n_snap["id"], permanent=True)
        with self.assertRaises(FileNotFoundError):
            self.vm.get_note(n_snap["id"])

        rest_res = self.api.restore_local_snapshot(target_snap_id)
        self.assertTrue(rest_res["ok"])
        self.assertTrue(rest_res["needsUnlock"])

        # Backdate existing snapshots by 25h so unlock_vault triggers auto-snapshot (>= 24h)
        old_ts = time.time() - 90000.0
        for p in self.vm.backups_dir.glob("snap_*.rnbak"):
            os.utime(p, (old_ts, old_ts))
        before_names = {p.name for p in self.vm.backups_dir.glob("snap_*.rnbak")}

        unl = self.api.unlock_vault("Pass410!Safe")
        self.assertTrue(unl["ok"])
        self.assertEqual(self.vm.get_note(n_snap["id"])["title"], "快照前版本 V1")
        after_names = {p.name for p in self.vm.backups_dir.glob("snap_*.rnbak")}
        self.assertTrue(after_names - before_names, "Expected unlock_vault to auto-create fresh snapshot after >=24h")

    def test_05_invariants_vendored_hashes_line_caps_lf_and_minimalist_ui_copy(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")
        self.assertTrue(issubclass(RunNoteApi, SnapshotsApiMixin))

        # 1. All 6 iOS-vendored files 100% untouched
        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            fp = REPO_ROOT / rel_path
            self.assertEqual(hashlib.sha256(fp.read_bytes()).hexdigest().upper(), expected_sha, rel_path)

        # 2. Modular line caps
        api_lines = len((REPO_ROOT / "runnote" / "api.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(api_lines, 300)
        fts_lines = len((REPO_ROOT / "runnote" / "domains" / "fts_search.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(fts_lines, 430)
        snap_lines = len((REPO_ROOT / "runnote" / "domains" / "snapshots_api.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(snap_lines, 260)

        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {df.name}")
            self.assertLess(len(raw.decode("utf-8").splitlines()), 500, df.name)

        # 3. Pure LF line endings on all edited/created files
        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "runnote/api.py",
            "runnote/pdf_tools.py",
            "runnote/qr_codec.py",
            "runnote/sync_engine.py",
            "runnote/vault.py",
            "runnote/vault_codec.py",
            "runnote/domains/__init__.py",
            "runnote/domains/fts_search.py",
            "runnote/domains/incremental_sync.py",
            "runnote/domains/notes_api.py",
            "runnote/domains/snapshots_api.py",
            "web/js/bridge.js",
            "web/js/modals.js",
            "web/styles/app.css",
            "tests/test_v410_incremental_sync_and_fts.py",
        ):
            fp = REPO_ROOT / rel
            raw = fp.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR byte found in {rel}")
            self.assertTrue(raw.endswith(b"\n"), f"Missing trailing LF in {rel}")

        # 4. Minimalist UI copy & zero technical boasting in UI
        modals_src = (REPO_ROOT / "web" / "js" / "modals.js").read_text(encoding="utf-8")
        bridge_src = (REPO_ROOT / "web" / "js" / "bridge.js").read_text(encoding="utf-8")
        for label in ("全部", "图文", "语音", "附件", "图片", "本地快照", "创建快照", "恢复", "删除", "暂无快照"):
            self.assertIn(label, modals_src)
        for forbidden in ("FTS5", "BM25", "AES-256", "SHA-256", "CAS"):
            self.assertNotIn(forbidden, modals_src)
        for method in ("searchNotes", "listLocalSnapshots", "createLocalSnapshot", "restoreLocalSnapshot", "deleteLocalSnapshot"):
            self.assertIn(method, bridge_src)


if __name__ == "__main__":
    unittest.main()
