"""Unit & integration tests for RunNote crypto, portable vault, backup, and API bridge."""

from __future__ import annotations

import base64
import tempfile
import unittest
import zipfile
from pathlib import Path

from runnote.api import RunNoteApi
from runnote.crypto import (
    KIND_NOTE,
    VaultAuthError,
    VaultCorruptionError,
    decrypt_envelope,
    encrypt_envelope,
    generate_dek,
)
from runnote.vault import VaultLockedError, VaultManager

# Faster Argon2id parameters strictly for unit test speed (production uses 64 MiB / 3 iters)
TEST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 2,
    "key_len": 32,
}


class TestCryptoPrimitives(unittest.TestCase):
    def test_envelope_roundtrip_and_aad_binding(self):
        dek = generate_dek()
        plain = b"RunNote secret \xe6\xb6\xa6\xe8\xae\xb0 payload " * 20
        blob = encrypt_envelope(plain, dek, kind=KIND_NOTE, file_id="note-1")
        self.assertTrue(blob.startswith(b"RNVT"))
        self.assertNotIn(b"RunNote secret", blob)

        out = decrypt_envelope(blob, dek, expected_kind=KIND_NOTE, file_id="note-1")
        self.assertEqual(out, plain)

        # File-ID swap must fail AAD check
        with self.assertRaises(VaultCorruptionError):
            decrypt_envelope(blob, dek, expected_kind=KIND_NOTE, file_id="note-2")

        # Bit flip tamper must fail AEAD tag check
        tampered = bytearray(blob)
        tampered[-1] ^= 0x01
        with self.assertRaises(VaultCorruptionError):
            decrypt_envelope(bytes(tampered), dek, expected_kind=KIND_NOTE, file_id="note-1")


class TestPortableVault(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "RunNoteConfig"

    def tearDown(self):
        self._tmp.cleanup()

    def _new_vault(self) -> VaultManager:
        return VaultManager(data_dir=self.data_dir, kdf_params=TEST_KDF)

    def test_password_init_lock_unlock_and_zero_plaintext_on_disk(self):
        vm = self._new_vault()
        self.assertFalse(vm.exists)

        init_res = vm.init_vault("password", "MyJadePass123")
        self.assertTrue(init_res["status"]["exists"])
        self.assertTrue(init_res["status"]["unlocked"])
        self.assertEqual(init_res["status"]["authMode"], "password")
        # 4 starter notes seeded
        self.assertEqual(len(init_res["notes"]), 4)
        types = {n["type"] for n in init_res["notes"]}
        self.assertEqual(types, {"text", "topology", "mindmap", "sketch"})

        # Save a note with a distinctive secret sentinel
        sentinel = "TOP_SECRET_LAN_192_168_99_254_UNIQUE"
        created, _ = vm.create_note(
            {
                "type": "text",
                "title": "机密运维记录",
                "tags": ["核心", "安全"],
                "content": {"html": f"<p>{sentinel}</p>", "embeds": []},
            }
        )

        # Verify ZERO plaintext leakage in every file inside RunNoteData/
        for file_path in self.data_dir.rglob("*"):
            if file_path.is_file():
                raw = file_path.read_bytes()
                self.assertNotIn(sentinel.encode("utf-8"), raw, f"Plaintext leaked in {file_path}")
                self.assertNotIn("机密运维记录".encode("utf-8"), raw, f"Title leaked in {file_path}")

        # Lock and verify locked state refuses reads
        vm.lock()
        self.assertFalse(vm.is_unlocked)
        with self.assertRaises(VaultLockedError):
            vm.list_notes()

        # Wrong password rejected
        with self.assertRaises(VaultAuthError):
            vm.unlock("WrongPass")

        # Correct password unlocks and restores note
        vm2 = self._new_vault()
        unlock_res = vm2.unlock("MyJadePass123")
        self.assertEqual(len(unlock_res["notes"]), 5)
        loaded = vm2.get_note(created["id"])
        self.assertIn(sentinel, loaded["content"]["html"])

    def test_local_mode_upgrade_and_password_change(self):
        vm = self._new_vault()
        vm.init_vault("local")
        self.assertEqual(vm.status()["authMode"], "local")

        # Locking in local mode raises PermissionError so UI prompts Set Password
        with self.assertRaises(PermissionError):
            vm.lock()

        # Upgrade local -> password MUST NOT back up plaintext localKey into backups/
        st = vm.set_or_change_password("", "FirstPass!88")
        self.assertEqual(st["authMode"], "password")
        self.assertEqual(list((self.data_dir / "backups").glob("vault_*.json.bak")), [])

        # Lock and unlock with new password
        vm.lock()
        vm.unlock("FirstPass!88")

        # Wrong current password fails change
        with self.assertRaises(VaultAuthError):
            vm.set_or_change_password("BadCurrent", "SecondPass!99")

        # Valid password change re-wraps DEK without losing notes and creates password-mode backup
        vm.set_or_change_password("FirstPass!88", "SecondPass!99")
        self.assertTrue(list((self.data_dir / "backups").glob("vault_*.json.bak")))
        vm.lock()
        with self.assertRaises(VaultAuthError):
            vm.unlock("FirstPass!88")
        res = vm.unlock("SecondPass!99")
        self.assertEqual(len(res["notes"]), 4)

    def test_ram_search_across_all_modes_and_self_healing_index(self):
        vm = self._new_vault()
        vm.init_vault("password", "SearchPass1")

        # Search topology IP from seeded HomeLab note
        res_ip = vm.search_notes("192.168.10.10")
        self.assertTrue(any(r["type"] == "topology" for r in res_ip))

        # Search mindmap node text from seeded Brainstorm note
        res_mm = vm.search_notes("万兆内网改造")
        self.assertTrue(any(r["type"] == "mindmap" for r in res_mm))

        # Search sketch text shape from seeded Sketch demo
        res_sk = vm.search_notes("加密归档")
        self.assertTrue(any(r["type"] == "sketch" for r in res_sk))

        # Corrupt index.enc and verify self-healing rebuild on unlock
        (self.data_dir / "index.enc").write_bytes(b"CORRUPTED_BYTES")
        vm.lock()
        recovered = vm.unlock("SearchPass1")
        self.assertEqual(len(recovered["notes"]), 4)
        self.assertTrue(any(r["type"] == "topology" for r in vm.search_notes("OpenWrt")))

    def test_crud_soft_delete_restore_duplicate_and_assets(self):
        vm = self._new_vault()
        vm.init_vault("local")

        note, _ = vm.create_note({"type": "text", "title": "草稿", "tags": ["t1"]})
        note["pinned"] = True
        note["favorite"] = True
        note["content"] = {"html": "<p>更新内容</p>", "embeds": []}
        _, summary = vm.save_note(note)
        self.assertTrue(summary["pinned"])
        self.assertTrue(summary["favorite"])

        # Duplicate
        dup, _ = vm.duplicate_note(note["id"])
        self.assertIn("(副本)", dup["title"])

        # Soft delete -> trash -> restore -> permanent delete
        vm.delete_note(note["id"], permanent=False)
        trashed = vm.list_notes({"trashed": True})
        self.assertEqual(len(trashed), 1)
        self.assertEqual(trashed[0]["id"], note["id"])

        vm.restore_note(note["id"])
        self.assertEqual(len(vm.list_notes({"trashed": True})), 0)

        vm.delete_note(note["id"], permanent=True)
        with self.assertRaises(FileNotFoundError):
            vm.get_note(note["id"])

        # Encrypted assets deduplication & roundtrip
        sample_png = b"\x89PNG\r\n\x1a\nfake-png-bytes-123456"
        data_url = "data:image/png;base64," + base64.b64encode(sample_png).decode("ascii")
        aid1, mime1 = vm.save_asset(data_url, "image/png")
        aid2, _ = vm.save_asset(data_url, "image/png")
        self.assertEqual(aid1, aid2)
        self.assertEqual(mime1, "image/png")
        out_url, out_mime = vm.get_asset(aid1)
        self.assertEqual(out_mime, "image/png")
        self.assertEqual(out_url, data_url)
        # Asset file on disk is encrypted
        raw_asset = (self.data_dir / "assets" / f"{aid1}.rna").read_bytes()
        self.assertNotIn(b"fake-png-bytes", raw_asset)

    def test_encrypted_backup_and_restore(self):
        vm = self._new_vault()
        vm.init_vault("password", "BackupKey99")
        created, _ = vm.create_note(
            {"type": "text", "title": "重要备份笔记", "content": {"html": "<p>SECRET_BACKUP_DATA</p>", "embeds": []}}
        )
        bak_path = self.root / "my_backup.rnbak"
        count = vm.export_backup(bak_path)
        self.assertGreaterEqual(count, 7)

        # Backup ZIP contains zero plaintext
        with zipfile.ZipFile(bak_path, "r") as zf:
            for name in zf.namelist():
                self.assertNotIn(b"SECRET_BACKUP_DATA", zf.read(name))

        # Delete the note, then restore backup
        vm.delete_note(created["id"], permanent=True)
        res = vm.restore_backup(bak_path)
        self.assertTrue(res["needsUnlock"])
        vm.unlock("BackupKey99")
        restored = vm.get_note(created["id"])
        self.assertIn("SECRET_BACKUP_DATA", restored["content"]["html"])

        # Path traversal attack in malicious archive must be rejected
        evil_bak = self.root / "evil.rnbak"
        with zipfile.ZipFile(evil_bak, "w") as zf:
            zf.writestr("vault.json", '{"vaultId":"x","wrappedDek":{}}')
            zf.writestr("../escape.txt", "pwned")
        with self.assertRaises(VaultCorruptionError):
            vm.restore_backup(evil_bak)

    def test_api_bridge_contract(self):
        vm = self._new_vault()
        api = RunNoteApi(vm)
        st = api.get_vault_status()
        self.assertTrue(st["ok"])
        self.assertFalse(st["exists"])

        r_init = api.init_vault("local")
        self.assertTrue(r_init["ok"])
        self.assertEqual(len(r_init["notes"]), 4)

        r_lock = api.lock_vault()
        self.assertFalse(r_lock["ok"])
        self.assertEqual(r_lock["code"], "NO_PASSWORD_SET")

        r_tpl = api.get_templates()
        self.assertTrue(r_tpl["ok"])
        self.assertEqual(len(r_tpl["templates"]), 5)

        r_from_tpl = api.create_from_template("tpl-office-topo")
        self.assertTrue(r_from_tpl["ok"])
        self.assertEqual(r_from_tpl["note"]["type"], "topology")

        r_cfg = api.save_config({"theme": "dark", "idleLockMin": 30})
        self.assertTrue(r_cfg["ok"])
        self.assertEqual(r_cfg["config"]["theme"], "dark")

        r_pwd = api.set_or_change_password("", "ApiPass123")
        self.assertTrue(r_pwd["ok"])
        self.assertEqual(r_pwd["status"]["authMode"], "password")
        self.assertTrue(api.lock_vault()["ok"])

        bad = api.unlock_vault("wrong")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["code"], "WRONG_PASSWORD")
        self.assertTrue(api.unlock_vault("ApiPass123")["ok"])

    def test_encrypted_version_history_ocr_index_and_sync_state(self):
        vm = VaultManager(
            data_dir=self.data_dir,
            kdf_params=TEST_KDF,
            history_min_interval_sec=0.0,
            history_max_per_note=5,
        )
        vm.init_vault("password", "HistPass123")

        # Create & evolve a note across multiple versions
        note, _ = vm.create_note(
            {"type": "text", "title": "版本演进", "content": {"html": "<p>V1_ORIGIN_SECRET</p>", "embeds": []}}
        )
        note["content"] = {"html": "<p>V2_CHANGED_SECRET</p>", "embeds": []}
        vm.save_note(note)

        snap = vm.create_note_snapshot(note["id"], label="里程碑")
        self.assertEqual(snap["label"], "里程碑")

        note["content"] = {"html": "<p>V3_LATEST_SECRET</p>", "embeds": []}
        vm.save_note(note)

        versions = vm.list_note_history(note["id"])
        self.assertGreaterEqual(len(versions), 2)
        target = next(v for v in versions if v["label"] == "里程碑")
        loaded_ver = vm.get_note_version(note["id"], target["versionId"])
        self.assertIn("V2_CHANGED_SECRET", loaded_ver["note"]["content"]["html"])

        # Zero plaintext in history/*.rnh files
        for hist_file in (self.data_dir / "history").rglob("*.rnh"):
            raw = hist_file.read_bytes()
            self.assertNotIn(b"V2_CHANGED_SECRET", raw)
            self.assertNotIn(b"V3_LATEST_SECRET", raw)

        # Restore milestone version -> auto-snapshots V3 first, restores V2
        restored, _ = vm.restore_note_version(note["id"], target["versionId"])
        self.assertIn("V2_CHANGED_SECRET", restored["content"]["html"])
        after_versions = vm.list_note_history(note["id"])
        self.assertTrue(any(v["label"] == "恢复前" for v in after_versions))

        # Test capping at history_max_per_note (5)
        for i in range(8):
            note["content"] = {"html": f"<p>STEP_{i}</p>", "embeds": []}
            vm.save_note(note)
        self.assertLessEqual(len(vm.list_note_history(note["id"])), 5)

        # OCR encrypted index & matchSource == "ocr"
        ocr_sentinel = "OCR_HANDWRITTEN_TOKEN_98765"
        self.assertTrue(vm.update_note_ocr(note["id"], f"手写笔记 {ocr_sentinel}"))
        ocr_hits = vm.search_notes(ocr_sentinel)
        self.assertEqual(len(ocr_hits), 1)
        self.assertEqual(ocr_hits[0]["id"], note["id"])
        self.assertEqual(ocr_hits[0]["matchSource"], "ocr")
        # Ensure OCR text is encrypted on disk
        self.assertNotIn(ocr_sentinel.encode("utf-8"), (self.data_dir / "index.enc").read_bytes())

        # Encrypted sync_state.enc roundtrip & zero plaintext
        sync_blob = b"SYNCTOOL_SECRET_KEYSTORE_BYTES_12345"
        vm.save_sync_state(sync_blob)
        self.assertEqual(vm.load_sync_state(), sync_blob)
        self.assertNotIn(sync_blob, (self.data_dir / "sync_state.enc").read_bytes())

        # Backup & restore preserves history while isolating sync_state.enc (prevents clone/format collision)
        bak = self.root / "v2_full.rnbak"
        vm.export_backup(bak)
        vm.delete_note(note["id"], permanent=True)
        self.assertFalse((self.data_dir / "history" / note["id"]).exists())

        vm.restore_backup(bak)
        vm.unlock("HistPass123")
        self.assertIsNone(vm.load_sync_state())
        self.assertGreaterEqual(len(vm.list_note_history(note["id"])), 1)

    def test_v11_runnoteconfig_autocreate_legacy_migration_ocr_bootstrap_and_gc(self):
        # 1. Auto-create RunNoteConfig immediately on VaultManager init
        fresh_dir = self.root / "fresh" / "RunNoteConfig"
        self.assertFalse(fresh_dir.exists())
        fresh_vm = VaultManager(data_dir=fresh_dir, kdf_params=TEST_KDF)
        self.assertTrue(fresh_dir.is_dir())
        self.assertFalse(fresh_vm.exists)

        # 2. Legacy sibling RunNoteData -> RunNoteConfig seamless migration
        mig_parent = self.root / "upgrade"
        legacy_dir = mig_parent / "RunNoteData"
        legacy_vm = VaultManager(data_dir=legacy_dir, kdf_params=TEST_KDF)
        legacy_vm.init_vault("password", "MigratePass1")
        created, _ = legacy_vm.create_note({"type": "text", "title": "旧版数据", "content": {"html": "<p>LEGACY_OK</p>", "embeds": []}})
        legacy_vm.lock()

        new_dir = mig_parent / "RunNoteConfig"
        upgraded_vm = VaultManager(data_dir=new_dir, kdf_params=TEST_KDF)
        self.assertTrue(upgraded_vm.exists)
        upgraded_vm.unlock("MigratePass1")
        self.assertIn("LEGACY_OK", upgraded_vm.get_note(created["id"])["content"]["html"])

        # 3. Legacy ocr {endpoint, apiKey} auto-migrates to {host, port, autoIndex} (no apiKey!)
        upgraded_vm._config["ocr"] = {
            "endpoint": "http://127.0.0.1:18620/v1/ocr",
            "apiKey": "legacy-key-should-be-dropped",
            "autoIndex": True,
        }
        upgraded_vm._persist_config()
        upgraded_vm.lock()
        upgraded_vm.unlock("MigratePass1")

        api = RunNoteApi(upgraded_vm)
        pub_ocr = api.ocr_get_config()
        self.assertTrue(pub_ocr["ok"])
        self.assertEqual(pub_ocr["host"], "127.0.0.1")
        self.assertEqual(pub_ocr["port"], 18620)
        self.assertTrue(pub_ocr["configured"])
        self.assertNotIn("apiKey", pub_ocr)
        self.assertNotIn("legacy-key-should-be-dropped", str(api.get_config()))

        # Save host:port combo -> auto-splits cleanly
        saved_ocr = api.ocr_save_config("127.0.0.1:19999", 0, False)
        self.assertTrue(saved_ocr["ok"])
        self.assertEqual(saved_ocr["host"], "127.0.0.1")
        self.assertEqual(saved_ocr["port"], 19999)
        self.assertFalse(saved_ocr["autoIndex"])

        # 4. update_note_ocr_text returns structured dict
        ocr_res = upgraded_vm.update_note_ocr_text(created["id"], "手写关键词XYZ", append=True)
        self.assertTrue(ocr_res["updated"])
        self.assertIn("手写关键词XYZ", ocr_res["ocrText"])

        # 5. prune_orphan_assets preserves live, trashed, and history assets while deleting orphans
        a_live, _ = upgraded_vm.save_asset("data:image/png;base64," + base64.b64encode(b"LIVE_ASSET_1").decode(), "image/png")
        a_hist, _ = upgraded_vm.save_asset("data:image/png;base64," + base64.b64encode(b"HIST_ASSET_2").decode(), "image/png")
        a_orphan, _ = upgraded_vm.save_asset("data:image/png;base64," + base64.b64encode(b"ORPHAN_ASSET_3").decode(), "image/png")

        n_asset, _ = upgraded_vm.create_note(
            {
                "type": "text",
                "title": "含图笔记",
                "content": {"html": f'<figure data-asset-id="{a_hist}"></figure>', "embeds": []},
            }
        )
        upgraded_vm.create_note_snapshot(n_asset["id"], label="保留历史图")
        n_asset["content"] = {"html": f'<figure data-asset-id="{a_live}"></figure>', "embeds": []}
        upgraded_vm.save_note(n_asset, skip_auto_history=True)

        pruned = upgraded_vm.prune_orphan_assets()
        self.assertEqual(pruned, 1)
        self.assertTrue((new_dir / "assets" / f"{a_live}.rna").is_file())
        self.assertTrue((new_dir / "assets" / f"{a_hist}.rna").is_file())
        self.assertFalse((new_dir / "assets" / f"{a_orphan}.rna").is_file())

        # 6. End-to-end RunNoteApi OCR bridge wiring (v1.2 IP + Port, mocked ocr_client)
        from unittest import mock

        with mock.patch("runnote.ocr_client.ocr_ping", return_value={"ok": True, "latencyMs": 42, "statusText": "已连通 42ms"}) as m_ping:
            ping_res = api.ocr_ping()
            self.assertTrue(ping_res["ok"])
            self.assertEqual(ping_res["latencyMs"], 42)
            m_ping.assert_called_once_with("127.0.0.1", 19999)

        with mock.patch("runnote.ocr_client.ocr_recognize_bytes", return_value={"ok": True, "text": "桥接识别词999", "elapsedMs": 88}):
            rec_res = api.ocr_recognize_asset(a_live, n_asset["id"], True)
            self.assertTrue(rec_res["ok"])
            self.assertEqual(rec_res["text"], "桥接识别词999")
            self.assertTrue(rec_res["updated"])
            self.assertIn(a_live, upgraded_vm.get_note(n_asset["id"])["syncMeta"]["ocrAssetIds"])
            hits = api.search_notes("桥接识别词999")
            self.assertTrue(hits["ok"])
            self.assertEqual(len(hits["results"]), 1)
            self.assertEqual(hits["results"][0]["matchSource"], "ocr")

            tiny_b64 = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nabc").decode()
            du_res = api.ocr_recognize_data_url(tiny_b64, n_asset["id"], False)
            self.assertTrue(du_res["ok"])
            self.assertEqual(du_res["text"], "桥接识别词999")
            self.assertFalse(du_res["updated"])

    def test_v12_reorder_markdown_import_and_3way_sync_merge(self):
        vm = VaultManager(data_dir=self.data_dir, kdf_params=TEST_KDF)
        vm.init_vault("local")
        api = RunNoteApi(vm)

        # 1. Markdown import places note at top sortOrder
        imp = api.import_markdown_note("", "# 导入测试\n\n- [x] 已完成\n- [ ] 待办项\n\n**加粗** 与 `代码`")
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["note"]["title"], "导入测试")
        self.assertIn('data-checked="true"', imp["note"]["content"]["html"])
        self.assertIn("<strong>加粗</strong>", imp["note"]["content"]["html"])

        # 2. Drag reorder within unpinned group & persistence across unlock
        unpinned = [n for n in vm.list_notes() if not n["pinned"]]
        self.assertGreaterEqual(len(unpinned), 3)
        n0, n1, n2 = unpinned[0]["id"], unpinned[1]["id"], unpinned[2]["id"]
        ro = api.reorder_note(n2, before_id=n0, after_id=n1)
        self.assertTrue(ro["ok"])
        reordered_unpinned = [n["id"] for n in ro["notes"] if not n["pinned"]]
        self.assertEqual(reordered_unpinned[:3], [n0, n2, n1])

        # 3. Deterministic 3-way sync merge: created -> unchanged -> fast-forward -> conflict
        note_id = n0
        orig = vm.get_note(note_id)
        from runnote.vault import compute_note_content_hash

        orig_hash = compute_note_content_hash(orig)
        vm.record_note_synced(note_id, "dev-android-1", "Pixel 9", "android", synced_hash=orig_hash, synced_rev=1)
        self.assertEqual(vm._index[note_id]["syncBadge"], "synced")

        # AutoPush toggle
        ap_res = api.sync_set_note_autopush(note_id, True)
        self.assertTrue(ap_res["ok"])
        self.assertTrue(ap_res["autoPush"])
        self.assertTrue(ap_res["summary"]["autoPush"])

        # Fast-forward update from Android (baseHash == local contentHash)
        inc_ff = dict(orig)
        inc_ff["title"] = "Android 更新标题"
        inc_ff["content"] = {"html": "<p>来自手机的新增内容</p>", "markdown": "来自手机的新增内容", "embeds": []}
        inc_ff["updatedAt"] = "2099-01-01T00:00:01Z"
        ff_res = vm.apply_incoming_sync_note(
            inc_ff,
            sender_id="dev-android-1",
            sender_label="Pixel 9",
            sender_platform="android",
            incoming_meta={"rev": 2, "baseHash": orig_hash, "ocrText": "手机OCR文字"},
        )
        self.assertEqual(ff_res["action"], "updated")
        self.assertEqual(vm.get_note(note_id)["title"], "Android 更新标题")
        self.assertTrue(any(v["label"] == "同步前" for v in vm.list_note_history(note_id)))

        # Idempotent unchanged pull
        same_res = vm.apply_incoming_sync_note(
            inc_ff,
            sender_id="dev-android-1",
            sender_label="Pixel 9",
            sender_platform="android",
            incoming_meta={"rev": 2, "baseHash": orig_hash},
        )
        self.assertEqual(same_res["action"], "unchanged")

        # Concurrent conflict: both Windows & Android edit offline from ff_hash
        ff_hash = compute_note_content_hash(vm.get_note(note_id))
        local_edit = vm.get_note(note_id)
        local_edit["content"] = {"html": "<p>Windows 离线修改</p>", "embeds": []}
        vm.save_note(local_edit, skip_auto_history=True)
        self.assertEqual(vm._index[note_id]["syncBadge"], "dirty")

        inc_conflict = dict(local_edit)
        inc_conflict["content"] = {"html": "<p>Android 离线并发修改</p>", "embeds": []}
        inc_conflict["updatedAt"] = "2099-02-01T00:00:00Z"
        conf_res = vm.apply_incoming_sync_note(
            inc_conflict,
            sender_id="dev-android-1",
            sender_label="Pixel 9",
            sender_platform="android",
            incoming_meta={"rev": 3, "baseHash": ff_hash},
        )
        self.assertEqual(conf_res["action"], "conflict")
        self.assertIn("conflictCopy", conf_res)
        self.assertIn("冲突副本", conf_res["conflictCopy"]["title"])
        # Newer Android edit is on main note, Windows edit preserved in sibling copy
        self.assertIn("Android 离线并发修改", vm.get_note(note_id)["content"]["html"])
        self.assertIn("Windows 离线修改", vm.get_note(conf_res["conflictCopy"]["id"])["content"]["html"])

    def test_v123_hardening_backup_corruption_manifest_asset_and_threads(self):
        import json
        import threading
        import zipfile
        from runnote.crypto import KIND_ASSET, encrypt_envelope

        vm = VaultManager(data_dir=self.data_dir, kdf_params=TEST_KDF)
        vm.init_vault("password", "hardening-pass-1234")
        n, _ = vm.create_note({"type": "text", "title": "存活笔记", "content": {"html": "<p>安全内容</p>", "embeds": []}})

        # 1. Corrupt non-ZIP backup fails with VaultCorruptionError WITHOUT wiping existing vault
        bad_zip = Path(self._tmp.name) / "corrupt.rnbak"
        bad_zip.write_bytes(b"not-a-valid-zip-file")
        with self.assertRaises(VaultCorruptionError):
            vm.restore_backup(bad_zip)
        self.assertEqual(vm.get_note(n["id"])["title"], "存活笔记")

        # 2. Zip-slip / backslash path backup fails WITHOUT wiping existing vault
        slip_zip = Path(self._tmp.name) / "slip.rnbak"
        with zipfile.ZipFile(slip_zip, "w") as zf:
            zf.writestr("vault.json", json.dumps({"vaultId": "v1", "wrappedDek": {}}))
            zf.writestr(r"notes\..\evil.rn", b"evil")
        with self.assertRaises(VaultCorruptionError):
            vm.restore_backup(slip_zip)
        self.assertEqual(vm.get_note(n["id"])["title"], "存活笔记")

        # 3. Empty asset rejected & corrupted asset meta header raises VaultCorruptionError
        with self.assertRaises(ValueError):
            vm.save_asset("data:image/png;base64,")
        fake_aid = "a" * 64
        bad_payload = (99999).to_bytes(4, "big") + b"{}"
        (vm.assets_dir / f"{fake_aid}.rna").write_bytes(
            encrypt_envelope(bad_payload, bytes(vm._dek), kind=KIND_ASSET, file_id=fake_aid, compress=False)
        )
        with self.assertRaises(VaultCorruptionError):
            vm.get_asset_bytes(fake_aid)

        # 4. Concurrent multi-thread note writes + reads serialize safely via VaultManager._lock
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                for step in range(4):
                    cur = vm.get_note(n["id"])
                    cur["title"] = f"并发标题-{idx}-{step}"
                    vm.save_note(cur, skip_auto_history=True)
                    _ = vm.list_notes()
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
        self.assertEqual(errors, [])

        # 5. Corrupt vault.json does not crash status() on fresh launch and raises VaultCorruptionError on unlock()
        vm.lock()
        vm.manifest_path.write_text("{broken json", encoding="utf-8")
        vm_reopen = VaultManager(data_dir=self.data_dir, kdf_params=TEST_KDF)
        st = vm_reopen.status()
        self.assertTrue(st.get("exists"))
        self.assertTrue(st.get("corrupt"))
        with self.assertRaises(VaultCorruptionError):
            vm_reopen.unlock("hardening-pass-1234")

    def test_p0_local_to_password_no_localkey_backup_leak(self):
        vm = VaultManager(data_dir=self.data_dir, kdf_params=TEST_KDF)
        vm.init_vault("local")
        # Plant a historical localKey backup to confirm upgrade scrubs it too
        stale_bak = vm.backups_dir / "vault_20250101_000000.json.bak"
        stale_bak.write_text('{"authMode":"local","localKey":"LEAKED_KEY"}', encoding="utf-8")

        vm.set_or_change_password("", "strong-pass-99")
        for bak in vm.backups_dir.glob("*.bak"):
            self.assertNotIn("localKey", bak.read_text(encoding="utf-8", errors="ignore"))
        self.assertFalse(stale_bak.exists())

        # Subsequent password -> password change DOES create a backup (without localKey)
        vm.set_or_change_password("strong-pass-99", "strong-pass-100")
        baks = list(vm.backups_dir.glob("vault_*.json.bak"))
        self.assertEqual(len(baks), 1)
        self.assertNotIn("localKey", baks[0].read_text(encoding="utf-8"))

    def test_p0_3way_merge_android_markdown_roundtrip_and_asset_markdown(self):
        from runnote.vault import compute_note_content_hash, html_to_markdown, markdown_to_html

        # P0-6: Markdown <-> HTML encrypted asset:// image roundtrip
        aid = "0123456789abcdef" * 4
        rendered = markdown_to_html(f'![架构图 "v1"](asset://{aid})\n\n正文')
        self.assertIn(f'class="rn-image-block"', rendered)
        self.assertIn(f'data-asset-id="{aid}"', rendered)
        self.assertIn('alt="架构图 &quot;v1&quot;"', rendered)
        back_md = html_to_markdown(rendered)
        self.assertIn(f"![image](asset://{aid})", back_md)

        # P0-2: Android Markdown-only note created -> updated on Android twice -> ZERO false conflict!
        vm = VaultManager(data_dir=self.data_dir, kdf_params=TEST_KDF)
        vm.init_vault("local")
        android_v1 = {
            "id": "note-android-md-1",
            "type": "text",
            "title": "手机草稿",
            "tags": ["随记"],
            "updatedAt": "2099-03-01T10:00:00Z",
            "content": {"markdown": "# 第一版\n\n来自手机"},
        }
        h_a1 = compute_note_content_hash(android_v1)
        r1 = vm.apply_incoming_sync_note(
            android_v1,
            sender_id="dev-android-9",
            sender_label="Pixel",
            sender_platform="android",
            incoming_meta={"rev": 1, "contentHash": h_a1, "baseHash": ""},
        )
        self.assertEqual(r1["action"], "created")
        self.assertEqual(r1["summary"]["syncBadge"], "synced")

        # Re-delivering identical Android v1 is idempotent unchanged
        r_dup = vm.apply_incoming_sync_note(
            android_v1,
            sender_id="dev-android-9",
            sender_label="Pixel",
            sender_platform="android",
            incoming_meta={"rev": 1, "contentHash": h_a1, "baseHash": ""},
        )
        self.assertEqual(r_dup["action"], "unchanged")

        # Android edits v1 -> v2 (Windows untouched) -> MUST fast-forward ("updated"), NEVER false conflict!
        android_v2 = {
            "id": "note-android-md-1",
            "type": "text",
            "title": "手机草稿",
            "tags": ["随记"],
            "updatedAt": "2099-03-01T10:05:00Z",
            "content": {"markdown": "# 第二版\n\n手机继续补充"},
        }
        h_a2 = compute_note_content_hash(android_v2)
        r2 = vm.apply_incoming_sync_note(
            android_v2,
            sender_id="dev-android-9",
            sender_label="Pixel",
            sender_platform="android",
            incoming_meta={"rev": 2, "contentHash": h_a2, "baseHash": h_a1},
        )
        self.assertEqual(r2["action"], "updated")
        self.assertNotIn("conflictCopy", r2)
        self.assertEqual(r2["summary"]["syncBadge"], "synced")
        self.assertIn("手机继续补充", vm.get_note("note-android-md-1")["content"]["html"])

        # True concurrent edit (Windows edits offline AND Android edits from h_a2) -> MUST create conflict copy
        win_edit = vm.get_note("note-android-md-1")
        win_edit["content"] = {"html": "<p>Windows 离线改动</p>", "embeds": []}
        vm.save_note(win_edit, skip_auto_history=True)
        android_v3 = {
            "id": "note-android-md-1",
            "type": "text",
            "title": "手机草稿",
            "tags": ["随记"],
            "updatedAt": "2099-03-01T10:10:00Z",
            "content": {"markdown": "# 第三版\n\nAndroid 并发改动"},
        }
        h_a3 = compute_note_content_hash(android_v3)
        r3 = vm.apply_incoming_sync_note(
            android_v3,
            sender_id="dev-android-9",
            sender_label="Pixel",
            sender_platform="android",
            incoming_meta={"rev": 3, "contentHash": h_a3, "baseHash": h_a2},
        )
        self.assertEqual(r3["action"], "conflict")
        self.assertIn("conflictCopy", r3)

    def test_v130_default_passwordless_remove_password_and_ocr_relay_modes(self):
        import json
        from unittest import mock
        from runnote.ocr_client import _unseal_builtin_ocr_endpoint

        b_host, b_port = _unseal_builtin_ocr_endpoint()

        # 1. Default init_vault() -> passwordless "local" + idleLockMin == 0 + builtin OCR ready
        vm = self._new_vault()
        api = RunNoteApi(vm)
        init_res = api.init_vault()
        self.assertTrue(init_res["ok"])
        self.assertEqual(init_res["status"]["authMode"], "local")
        self.assertTrue(init_res["status"]["unlocked"])
        self.assertEqual(init_res["config"]["idleLockMin"], 0)

        ocr_pub = api.ocr_get_config()
        self.assertTrue(ocr_pub["ok"])
        self.assertEqual(ocr_pub["mode"], "builtin")
        self.assertTrue(ocr_pub["hasBuiltinOcr"])
        self.assertEqual(ocr_pub["host"], "")
        self.assertEqual(ocr_pub["port"], 18620)
        self.assertTrue(ocr_pub["autoIndex"])
        self.assertTrue(ocr_pub["configured"])
        self.assertEqual(ocr_pub["statusText"], "官方中继")
        self.assertNotIn(b_host, json.dumps(ocr_pub, ensure_ascii=False))
        self.assertNotIn(b_host, json.dumps(api.get_config(), ensure_ascii=False))

        # Removing password when already local returns NO_PASSWORD_SET
        no_pwd = api.remove_password("any")
        self.assertFalse(no_pwd["ok"])
        self.assertEqual(no_pwd["code"], "NO_PASSWORD_SET")

        # 2. Enable password -> change password -> remove_password full roundtrip
        created = api.create_note(
            {
                "type": "text",
                "title": "免密往返测试",
                "content": {"html": "<p>ROUNDTRIP_KEEP_ME_130</p>", "embeds": []},
            }
        )
        note_id = created["note"]["id"]
        self.assertTrue(api.set_or_change_password("", "Pass130!")["ok"])
        self.assertTrue(api.save_config({"idleLockMin": 15})["ok"])
        self.assertEqual(api.get_config()["config"]["idleLockMin"], 15)
        self.assertTrue(api.set_or_change_password("Pass130!", "Pass130New!")["ok"])
        self.assertTrue(list((self.data_dir / "backups").glob("vault_*.json.bak")))

        # Wrong / empty current password rejected
        bad_rem = api.remove_password("WrongPass")
        self.assertFalse(bad_rem["ok"])
        self.assertEqual(bad_rem["code"], "WRONG_PASSWORD")
        empty_rem = api.remove_password("")
        self.assertFalse(empty_rem["ok"])
        self.assertEqual(empty_rem["code"], "WRONG_PASSWORD")

        # Valid remove_password switches back to local, resets idleLockMin=0, cleans backup manifests
        ok_rem = api.remove_password("Pass130New!")
        self.assertTrue(ok_rem["ok"])
        self.assertEqual(ok_rem["status"]["authMode"], "local")
        self.assertEqual(ok_rem["config"]["idleLockMin"], 0)
        self.assertEqual(list((self.data_dir / "backups").glob("vault_*.json.bak")), [])

        # Re-open fresh VaultManager & unlock("") without password -> data 100% preserved
        vm2 = self._new_vault()
        api2 = RunNoteApi(vm2)
        unl = api2.unlock_vault("")
        self.assertTrue(unl["ok"])
        self.assertEqual(unl["status"]["authMode"], "local")
        self.assertEqual(unl["config"]["idleLockMin"], 0)
        self.assertIn("ROUNDTRIP_KEEP_ME_130", api2.get_note(note_id)["note"]["content"]["html"])

        # 3. Legacy OCR config migration (missing "mode" field)
        vm2._config["ocr"] = {"host": "", "port": 18620, "autoIndex": True}
        vm2._persist_config()
        vm3 = self._new_vault()
        vm3.unlock("")
        self.assertEqual(vm3.get_ocr_public_config()["mode"], "builtin")
        self.assertEqual(vm3.get_ocr_public_config()["statusText"], "官方中继")

        vm3._config["ocr"] = {"host": "10.0.0.9", "port": 18620, "autoIndex": False}
        vm3._persist_config()
        vm4 = self._new_vault()
        vm4.unlock("")
        api4 = RunNoteApi(vm4)
        migrated_custom = api4.ocr_get_config()
        self.assertEqual(migrated_custom["mode"], "custom")
        self.assertEqual(migrated_custom["host"], "10.0.0.9")
        self.assertFalse(migrated_custom["autoIndex"])
        self.assertEqual(migrated_custom["statusText"], "自定义中继")

        # 4. OCR custom <-> builtin switching, empty custom validation, and zero IP leak
        empty_custom = api4.ocr_save_config("", 18620, True, "custom")
        self.assertFalse(empty_custom["ok"])
        self.assertEqual(empty_custom["error"], "请输入服务地址")

        saved_custom = api4.ocr_save_config("192.168.50.8:19800", 18620, True, "custom")
        self.assertTrue(saved_custom["ok"])
        self.assertEqual(saved_custom["mode"], "custom")
        self.assertEqual(saved_custom["host"], "192.168.50.8")
        self.assertEqual(saved_custom["port"], 19800)
        self.assertEqual(saved_custom["statusText"], "自定义中继")

        back_builtin = api4.ocr_save_config("", 19800, False, "builtin")
        self.assertTrue(back_builtin["ok"])
        self.assertEqual(back_builtin["mode"], "builtin")
        self.assertTrue(back_builtin["configured"])
        self.assertEqual(back_builtin["statusText"], "官方中继")
        self.assertEqual(back_builtin["host"], "192.168.50.8")
        self.assertEqual(back_builtin["port"], 19800)
        self.assertFalse(back_builtin["autoIndex"])

        # Even if official IP is passed to save_ocr_config, it is scrubbed and never echoed
        scrubbed = api4.ocr_save_config(b_host, b_port, True, "custom")
        self.assertTrue(scrubbed["ok"])
        self.assertEqual(scrubbed["mode"], "builtin")
        self.assertEqual(scrubbed["host"], "")
        self.assertNotIn(b_host, json.dumps(api4.get_config(), ensure_ascii=False))
        self.assertNotIn(b_host, json.dumps(api4.ocr_get_config(), ensure_ascii=False))

        # Default builtin mode is disabled (默认不通，测试也不通) with zero network/auto-OCR activity
        tiny_b64 = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nabc").decode()
        with (
            mock.patch("runnote.ocr_client.ocr_ping") as m_dis_ping,
            mock.patch("runnote.ocr_client.ocr_recognize_bytes") as m_dis_rec,
        ):
            self.assertEqual(api4.ocr_ping("", 0, "builtin"), {"ok": False, "error": "连接失败", "code": "OCR_DISABLED"})
            self.assertEqual(api4.ocr_ping(), {"ok": False, "error": "连接失败", "code": "OCR_DISABLED"})
            self.assertEqual(api4.ocr_recognize_data_url(tiny_b64, note_id, True), {"ok": False, "error": "连接失败", "code": "OCR_DISABLED"})
            self.assertEqual(api4.ocr_enqueue_auto_index("a" * 64, note_id), {"ok": True, "queued": False})
            m_dis_ping.assert_not_called()
            m_dis_rec.assert_not_called()

        # 7-tap passcode unlock switches to builtin_cn ("真·官方中继") and routes to sealed endpoint
        cn_code = "".join(map(chr, (49, 48, 48, 49, 120, 120, 98, 111, 120)))
        self.assertEqual(api4.ocr_use_cn_relay("wrong"), {"ok": False, "error": "口令错误"})
        unlocked_cn = api4.ocr_use_cn_relay(cn_code)
        self.assertTrue(unlocked_cn["ok"])
        self.assertEqual(unlocked_cn["mode"], "builtin_cn")
        self.assertEqual(unlocked_cn["statusText"], "真·官方中继")

        with mock.patch(
            "runnote.ocr_client.ocr_recognize_bytes",
            return_value={"ok": True, "text": "官方默认识图成功", "elapsedMs": 60},
        ) as m_rec:
            rec_builtin = api4.ocr_recognize_data_url(tiny_b64, note_id, True)
            self.assertTrue(rec_builtin["ok"])
            self.assertEqual(rec_builtin["text"], "官方默认识图成功")
            self.assertEqual(m_rec.call_args.kwargs["host"], b_host)
            self.assertEqual(m_rec.call_args.kwargs["port"], b_port)

        # Deterministic api.ocr_ping(mode="builtin_cn") unsealing + error redaction
        with mock.patch(
            "runnote.ocr_client.ocr_ping",
            return_value={"ok": True, "latencyMs": 55, "statusText": "已连通 55ms"},
        ) as m_bping:
            ok_ping = api4.ocr_ping("", 0, "builtin_cn")
            self.assertTrue(ok_ping.get("ok"))
            self.assertEqual(ok_ping["statusText"], "已连通 55ms")
            m_bping.assert_called_once_with(b_host, b_port)
            self.assertNotIn(b_host, json.dumps(ok_ping, ensure_ascii=False))

        with mock.patch(
            "runnote.ocr_client.ocr_ping",
            return_value={"ok": False, "error": f"连接异常 http://{b_host}:{b_port}/v1/models", "code": "CONNECTION_ERROR"},
        ):
            err_ping = api4.ocr_ping("", 0, "builtin_cn")
            self.assertFalse(err_ping["ok"])
            self.assertNotIn(b_host, json.dumps(err_ping, ensure_ascii=False))

    def test_v140_dual_kdf_pbkdf2_rnbak_sync_isolation_canonical_nfc_and_darwin_path(self):
        import json
        import os
        import sys
        from unittest import mock
        from runnote.crypto import derive_kek, derive_kek_from_params
        from runnote.vault import canonical_json_str, compute_note_content_hash, resolve_data_dir

        # 1. Dual KDF derivation (argon2id + pbkdf2_sha256 with both keyLen and key_len)
        salt = bytes.fromhex("b0b1b2b3b4b5b6b7b8b9babbbcbdbebf")
        k1 = derive_kek("MobilePass!42", salt, algorithm="pbkdf2_sha256", iterations=10000, key_len=32)
        k2 = derive_kek_from_params(
            "MobilePass!42",
            {"algorithm": "pbkdf2_sha256", "iterations": 10000, "keyLen": 32, "salt": base64.b64encode(salt).decode()},
        )
        self.assertEqual(len(k1), 32)
        self.assertEqual(k1, k2)

        # 2. Create an Android-style pbkdf2_sha256 .rnbak (with keyLen + JSON sync_state.enc) and restore on Desktop
        android_dir = self.root / "android_vault"
        vm_android = VaultManager(
            data_dir=android_dir,
            kdf_params={"algorithm": "pbkdf2_sha256", "iterations": 12000, "key_len": 32},
        )
        vm_android.init_vault("password", "AndroidPass99")
        created, _ = vm_android.create_note(
            {
                "type": "text",
                "title": "来自手机加密备份",
                "content": {"html": "<p>PBKDF2_CROSS_PLATFORM_OK</p>", "markdown": "PBKDF2_CROSS_PLATFORM_OK", "embeds": []},
            }
        )
        vm_android.save_sync_state(b'{"deviceId":"android-foreign-json-state"}')
        mf = json.loads(vm_android.manifest_path.read_text(encoding="utf-8"))
        mf["kdf"]["keyLen"] = mf["kdf"].pop("key_len")
        vm_android.manifest_path.write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding="utf-8")

        android_bak = self.root / "android_export.rnbak"
        vm_android.export_backup(android_bak)

        # Target desktop vault initially has its own sync_state.enc under a different DEK
        desktop_dir = self.root / "desktop_restore"
        vm_desk = VaultManager(data_dir=desktop_dir, kdf_params=TEST_KDF)
        vm_desk.init_vault("local")
        vm_desk.save_sync_state(b"OLD_DESKTOP_SYNC_ZIP")

        restore_res = vm_desk.restore_backup(android_bak)
        self.assertTrue(restore_res["needsUnlock"])
        unl = vm_desk.unlock("AndroidPass99")
        self.assertIn("PBKDF2_CROSS_PLATFORM_OK", vm_desk.get_note(created["id"])["content"]["html"])
        # Both foreign backup sync_state.enc and stale old-DEK sync_state.enc are isolated/cleaned!
        self.assertIsNone(vm_desk.load_sync_state())
        self.assertFalse(vm_desk.sync_state_path.exists())

        # Password change & remove_password also work seamlessly on restored pbkdf2_sha256 vault
        vm_desk.set_or_change_password("AndroidPass99", "DesktopUpgraded99")
        rem = vm_desk.remove_password("DesktopUpgraded99")
        self.assertEqual(rem["status"]["authMode"], "local")
        self.assertGreaterEqual(len(unl["notes"]), 5)

        # 3. CanonicalJSON unescaped '/' + NFC/NFD equivalence
        nfd = {"type": "text", "title": "Cafe\u0301", "tags": ["e\u0301"], "content": {"html": "<p>a/b</p>"}}
        nfc = {"type": "text", "title": "Café", "tags": ["é"], "content": {"html": "<p>a/b</p>"}}
        self.assertEqual(compute_note_content_hash(nfd), compute_note_content_hash(nfc))
        self.assertIn("</p>", canonical_json_str(nfc))
        self.assertNotIn(r"\/", canonical_json_str(nfc))

        # 4. macOS Application Support default data dir resolution
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RUNNOTE_DATA_DIR", None)
            mac_dir = resolve_data_dir()
            self.assertEqual(mac_dir.parts[-3:], ("Library", "Application Support", "RunNote"))

    def test_v141_gfm_pipe_tables_and_version_bump(self):
        import runnote
        from runnote.vault_codec import html_to_markdown, markdown_to_html
        from scripts.build_portable import read_app_version

        self.assertEqual(runnote.__version__, "4.3.1")
        self.assertEqual(read_app_version(), "4.3.1")

        # 1. Canonical GFM pipe table <-> HTML round-trip
        canonical_md = "| Col1 | Col2 |\n| --- | --- |\n| Val1 | Val2 |"
        canonical_html = (
            "<table><thead><tr><th>Col1</th><th>Col2</th></tr></thead>"
            "<tbody><tr><td>Val1</td><td>Val2</td></tr></tbody></table>"
        )
        self.assertEqual(markdown_to_html(canonical_md), canonical_html)
        self.assertEqual(html_to_markdown(canonical_html), canonical_md)

        # 2. Escaped literal pipes `\|`, inline formatting, alignments, and HTML entities `<`/`>`
        complex_md = (
            "# 报表\n\n"
            "| 名称 | 表达式 | 数值 |\n"
            "| :--- | :---: | ---: |\n"
            "| 阈值 | `a \\| b` | **99.5** |\n"
            "| 比较 | x < y & z > 0 | 42 |"
        )
        rendered_html = markdown_to_html(complex_md)
        self.assertIn('<th align="left">名称</th>', rendered_html)
        self.assertIn('<th align="center">表达式</th>', rendered_html)
        self.assertIn('<th align="right">数值</th>', rendered_html)
        self.assertIn("<code>a | b</code>", rendered_html)
        self.assertIn("<strong>99.5</strong>", rendered_html)

        roundtrip_md = html_to_markdown(rendered_html)
        self.assertEqual(roundtrip_md, complex_md)
        self.assertEqual(markdown_to_html(roundtrip_md), rendered_html)

        # 3. Multiline `<br>` inside HTML cells collapses to spaces & import_markdown_note preserves tables
        multiline_cell_html = "<table><tr><th>项目</th><th>说明</th></tr><tr><td>A</td><td>第一行<br>第二行 | 备注</td></tr></table>"
        self.assertEqual(
            html_to_markdown(multiline_cell_html),
            "| 项目 | 说明 |\n| --- | --- |\n| A | 第一行 第二行 \\| 备注 |",
        )

        vm = VaultManager(data_dir=self.data_dir, kdf_params=TEST_KDF)
        vm.init_vault("local")
        api = RunNoteApi(vm)
        imp = api.import_markdown_note("识别表格", canonical_md)
        self.assertTrue(imp["ok"])
        self.assertIn("<table><thead><tr><th>Col1</th><th>Col2</th></tr></thead>", imp["note"]["content"]["html"])
        self.assertEqual(imp["note"]["content"]["markdown"], canonical_md)

    def test_v300_lts_syncmeta_merge_dialog_lockfree_and_tmp_sweep(self):
        import copy
        import os
        import threading
        from unittest import mock
        from runnote.crypto import atomic_write_bytes, replace_with_win_retry

        vm = VaultManager(data_dir=self.data_dir, kdf_params=TEST_KDF)
        vm.init_vault("password", "Pass300!")
        api = RunNoteApi(vm)

        # 1. _require_unlocked returns mutable bytearray (zero immutable bytes heap copies)
        self.assertIsInstance(vm._require_unlocked(), bytearray)

        # 2. Stale client syncMeta must NOT wipe disk peers/baseHash/autoPush written by background sync
        created = api.create_note({"type": "text", "title": "周会纪要", "content": {"html": "<p>v1</p>", "embeds": []}})
        note_in_js = copy.deepcopy(created["note"])
        nid = note_in_js["id"]

        # Simulate background autopush / pairing updating disk syncMeta while editor holds stale note_in_js
        vm.record_note_synced(
            nid,
            "peer_pixel_9",
            "我的手机",
            "android",
            synced_hash=note_in_js["syncMeta"]["contentHash"],
            peer_last_hash=note_in_js["syncMeta"]["contentHash"],
            synced_rev=1,
            local_device_id="desk_win_1",
            auto_push=True,
        )
        disk_before = vm.get_note(nid)["syncMeta"]
        self.assertIn("peer_pixel_9", disk_before["peers"])

        # Client saves new content carrying old note_in_js["syncMeta"] (where peers == {})
        self.assertEqual(note_in_js["syncMeta"]["peers"], {})
        note_in_js["content"] = {"html": "<p>v2 updated</p>", "embeds": []}
        save_res = api.save_note(note_in_js)
        self.assertTrue(save_res["ok"])
        self.assertIn("syncMeta", save_res)
        self.assertIn("peer_pixel_9", save_res["syncMeta"]["peers"])
        self.assertTrue(save_res["syncMeta"]["peers"]["peer_pixel_9"]["autoPush"])
        self.assertEqual(save_res["syncMeta"]["baseHash"], disk_before["baseHash"])
        self.assertEqual(save_res["syncMeta"]["lastModifiedBy"], "desk_win_1")
        self.assertGreater(save_res["syncMeta"]["rev"], disk_before["rev"])

        # 3. Native file dialogs run OUTSIDE api._lock (lock is acquirable by other threads & auto-lock works!)
        dialog_entered = threading.Event()
        release_dialog = threading.Event()
        lock_acquired_on_other_thread = []

        def fake_save_dialog(default_name, ftypes):
            dialog_entered.set()
            release_dialog.wait(timeout=3.0)
            return str(self.root / default_name)

        def check_lock_worker():
            dialog_entered.wait(timeout=2.0)
            got = api._lock.acquire(blocking=False)
            if got:
                api._lock.release()
            lock_acquired_on_other_thread.append(got)
            release_dialog.set()

        with mock.patch.object(api, "_pick_save_path", side_effect=fake_save_dialog):
            checker = threading.Thread(target=check_lock_worker, daemon=True)
            checker.start()
            exp_res = api.export_file("out.md", "# Title\n", False)
            checker.join(timeout=2.0)

        self.assertTrue(exp_res["ok"])
        self.assertEqual(lock_acquired_on_other_thread, [True], "api._lock was held during modal file dialog!")
        self.assertEqual((self.root / "out.md").read_text(encoding="utf-8"), "# Title\n")

        # If vault locks while Save dialog is open, export_backup rejects cleanly with VAULT_LOCKED
        def lock_during_dialog(default_name, ftypes):
            self.assertTrue(api.lock_vault()["ok"])
            return str(self.root / "should_not_write.rnbak")

        with mock.patch.object(api, "_pick_save_path", side_effect=lock_during_dialog):
            locked_bak = api.export_backup()
        self.assertFalse(locked_bak["ok"])
        self.assertEqual(locked_bak["code"], "VAULT_LOCKED")
        self.assertFalse((self.root / "should_not_write.rnbak").exists())

        # 4. Orphan .*.tmp files in RunNoteConfig are swept on unlock, and replace_with_win_retry retries WinError 32
        orphan_tmp = self.data_dir / "notes" / ".n1.deadbeef.tmp"
        orphan_tmp.write_bytes(b"stale")
        self.assertTrue(api.unlock_vault("Pass300!")["ok"])
        self.assertFalse(orphan_tmp.exists())

        src_tmp = self.root / ".retry.tmp"
        dst_file = self.root / "retry_done.bin"
        src_tmp.write_bytes(b"ok-bytes")
        real_replace = os.replace
        calls = {"n": 0}

        def flaky_replace(s, d):
            calls["n"] += 1
            if calls["n"] < 3:
                err = PermissionError("sharing violation")
                err.winerror = 32
                raise err
            return real_replace(s, d)

        with mock.patch("runnote.crypto.os.replace", side_effect=flaky_replace), mock.patch("runnote.crypto.time.sleep"):
            replace_with_win_retry(src_tmp, dst_file)
        self.assertEqual(calls["n"], 3)
        self.assertEqual(dst_file.read_bytes(), b"ok-bytes")

        # 5. restore_backup writes vault.json LAST
        bak_path = self.root / "order_check.rnbak"
        vm.export_backup(bak_path)
        written_names: list[str] = []
        orig_atomic = atomic_write_bytes

        def spy_atomic(p, b, **kw):
            written_names.append(Path(p).name)
            return orig_atomic(p, b, **kw)

        with mock.patch("runnote.vault.atomic_write_bytes", side_effect=spy_atomic):
            vm.restore_backup(bak_path)
        self.assertGreaterEqual(len(written_names), 3)
        self.assertEqual(written_names[-1], "vault.json")


if __name__ == "__main__":
    unittest.main()
