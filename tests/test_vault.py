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
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "RunNoteData"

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

        # Upgrade local -> password
        st = vm.set_or_change_password("", "FirstPass!88")
        self.assertEqual(st["authMode"], "password")
        self.assertTrue(list((self.data_dir / "backups").glob("vault_*.json.bak")))

        # Lock and unlock with new password
        vm.lock()
        vm.unlock("FirstPass!88")

        # Wrong current password fails change
        with self.assertRaises(VaultAuthError):
            vm.set_or_change_password("BadCurrent", "SecondPass!99")

        # Valid password change re-wraps DEK without losing notes
        vm.set_or_change_password("FirstPass!88", "SecondPass!99")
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

        # Backup & restore preserves history + sync_state.enc
        bak = self.root / "v2_full.rnbak"
        vm.export_backup(bak)
        vm.delete_note(note["id"], permanent=True)
        self.assertFalse((self.data_dir / "history" / note["id"]).exists())
        (self.data_dir / "sync_state.enc").unlink()

        vm.restore_backup(bak)
        vm.unlock("HistPass123")
        self.assertEqual(vm.load_sync_state(), sync_blob)
        self.assertGreaterEqual(len(vm.list_note_history(note["id"])), 1)


if __name__ == "__main__":
    unittest.main()
