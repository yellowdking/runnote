"""Regression suite for RunNote v4.2.0 Per-Note Secondary Privacy Lock (Biometric + Independent Passcode)."""

from __future__ import annotations

import base64
import hashlib
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import NoteLockApiMixin, RunNoteApi
from runnote.domains.note_lock_api import (
    NOTE_LOCK_PBKDF2_ITERATIONS,
    build_note_lock_dict,
    clear_biometric_cache,
    derive_note_lock_verifier,
    normalize_note_lock,
    verify_note_lock_passcode,
)
from runnote.office_codec import DOCX_MIME, build_docx_bytes
from runnote.qr_codec import _EXT_TO_MIME, import_pulled_parcel_into_vault, stage_parcel_files_for_send
from runnote.vault import VaultManager
from runnote.vault_codec import compute_note_content_hash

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


class V420NotePrivacyLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.vm = VaultManager(self.root / "VaultA", kdf_params=FAST_KDF)
        self.vm.init_vault("password", "VaultMaster420!")
        self.bio_reasons: list[str] = []
        self.bio_allow = True
        self.api = RunNoteApi(
            self.vm,
            biometric_verifier_override=self._fake_bio_verify,
        )
        clear_biometric_cache()

    def _fake_bio_verify(self, reason: str = "") -> bool:
        self.bio_reasons.append(reason)
        return self.bio_allow

    def tearDown(self) -> None:
        self.api.shutdown()
        clear_biometric_cache()
        self._tmp.cleanup()

    def test_01_golden_pbkdf2_hmac_test_vector_and_validation(self) -> None:
        # Bit-for-bit cross-platform golden vector (Desktop / Android / iOS)
        note_id = "note-golden-v420"
        passcode = "RunNote#420!"
        salt_bytes = bytes(range(1, 17))  # 0102030405060708090a0b0c0d0e0f10
        expected_ver_hex = "5b8bb9353c09a29d2ddaf61dfd2ca9a91694c8f8b9f7e1d87fdd6ef41e569a50"
        expected_salt_b64 = "AQIDBAUGBwgJCgsMDQ4PEA=="
        expected_ver_b64 = "W4u5NTwJop0t2vYd/SypqRaUyPi59+HYf91u9B5WmlA="

        ver = derive_note_lock_verifier(note_id, passcode, salt_bytes, NOTE_LOCK_PBKDF2_ITERATIONS)
        self.assertEqual(ver.hex(), expected_ver_hex)

        lock_dict = build_note_lock_dict(
            note_id,
            passcode,
            biometric_allowed=True,
            salt_bytes=salt_bytes,
            iterations=120_000,
            updated_at="2026-12-06T18:00:00Z",
        )
        self.assertEqual(
            lock_dict,
            {
                "enabled": True,
                "salt": expected_salt_b64,
                "iterations": 120_000,
                "verifier": expected_ver_b64,
                "biometricAllowed": True,
                "updatedAt": "2026-12-06T18:00:00Z",
            },
        )
        self.assertEqual(normalize_note_lock(lock_dict), lock_dict)
        self.assertTrue(verify_note_lock_passcode(note_id, passcode, lock_dict))
        self.assertFalse(verify_note_lock_passcode(note_id, "WrongPass", lock_dict))
        # Bound to note_id: replaying lock metadata onto another note_id fails verification
        self.assertFalse(verify_note_lock_passcode("other-note-id", passcode, lock_dict))
        self.assertIsNone(normalize_note_lock({"enabled": False}))
        self.assertIsNone(normalize_note_lock({"enabled": True, "salt": "bad", "verifier": "bad"}))

        for bad_pwd in ("", "123", "   ab  "):
            with self.assertRaises(ValueError):
                build_note_lock_dict(note_id, bad_pwd)

    def test_02_lock_gate_zero_content_bridge_and_export_duplicate_guards(self) -> None:
        created = self.api.create_note(
            {
                "type": "text",
                "title": "核心密钥台账",
                "tags": ["安全"],
                "content": {
                    "html": "<p>生产库主密钥 PROD_MASTER_KEY_98765</p>",
                    "markdown": "生产库主密钥 PROD_MASTER_KEY_98765",
                    "embeds": [],
                },
            }
        )["note"]
        nid = created["id"]
        hash_unlocked = compute_note_content_hash(self.vm.get_note(nid))

        # Reject short passcode via API
        short_res = self.api.set_note_lock(nid, "123")
        self.assertFalse(short_res["ok"])
        self.assertEqual(short_res["code"], "INVALID_ARGUMENT")

        # Set lock -> immediately unlocked in current session, but summary masks excerpt
        lock_res = self.api.set_note_lock(nid, "LockPass#1", biometric_allowed=True)
        self.assertTrue(lock_res["ok"], lock_res)
        self.assertTrue(lock_res["summary"]["noteLocked"])
        self.assertTrue(lock_res["summary"]["noteLockBiometric"])
        self.assertEqual(lock_res["summary"]["excerpt"], "已加锁")
        self.assertFalse(self.vm.is_note_locked_effective(nid))
        hash_locked = compute_note_content_hash(self.vm.get_note(nid))
        self.assertNotEqual(hash_unlocked, hash_locked)

        # Relock immediately -> get_note returns locked=True with empty content={}
        relock_res = self.api.relock_note(nid)
        self.assertTrue(relock_res["ok"])
        self.assertTrue(self.vm.is_note_locked_effective(nid))

        gated = self.api.get_note(nid)
        self.assertTrue(gated["ok"])
        self.assertTrue(gated["locked"])
        self.assertEqual(gated["note"]["id"], nid)
        self.assertEqual(gated["note"]["title"], "核心密钥台账")
        self.assertTrue(gated["note"]["noteLocked"])
        self.assertTrue(gated["note"]["noteLockBiometric"])
        self.assertEqual(gated["note"]["content"], {})
        self.assertNotIn("PROD_MASTER_KEY_98765", str(gated))

        # Public summary in list_notes masks excerpt
        listed = next(x for x in self.api.list_notes()["notes"] if x["id"] == nid)
        self.assertTrue(listed["noteLocked"])
        self.assertEqual(listed["excerpt"], "已加锁")

        # Export, duplicate, overwrite save, and history endpoints all return NOTE_LOCKED
        for blocked_res in (
            self.api.export_note_markdown(nid),
            self.api.export_note_pdf(nid),
            self.api.export_note_image(nid),
            self.api.export_note_long_image(nid),
            self.api.duplicate_note(nid),
            self.api.save_note({"id": nid, "type": "text", "title": "篡改", "content": {"html": "<p>x</p>"}}),
            self.api.list_note_history(nid),
        ):
            self.assertFalse(blocked_res["ok"], blocked_res)
            self.assertEqual(blocked_res["code"], "NOTE_LOCKED")

        # Rotating lock while locked requires current_passcode
        rot_bad = self.api.set_note_lock(nid, "NewPass#2", biometric_allowed=False, current_passcode="wrong")
        self.assertFalse(rot_bad["ok"])
        self.assertEqual(rot_bad["code"], "WRONG_NOTE_PASSCODE")

        # Sidebar flag toggle preserves encrypted content & lock
        flag_res = self.api.set_note_flags(nid, pinned=True, favorite=True)
        self.assertTrue(flag_res["ok"])
        self.assertTrue(flag_res["summary"]["pinned"])
        self.assertTrue(flag_res["summary"]["noteLocked"])
        self.assertIn("PROD_MASTER_KEY_98765", str(self.vm.get_note(nid)["content"]))

    def test_03_privacy_isolation_across_fts_todo_reminders_and_backlinks(self) -> None:
        pub_target = self.api.create_note(
            {"type": "text", "title": "公开架构总览", "content": {"html": "<p>公开文档</p>", "markdown": "公开文档", "embeds": []}}
        )["note"]

        docx_bytes = build_docx_bytes("保密合同条款 OMEGA_DOCX_SECRET_555")
        docx_aid, _ = self.vm.save_asset_bytes(docx_bytes, DOCX_MIME)

        priv = self.api.create_note(
            {
                "type": "text",
                "title": "机密财务纪要",
                "tags": ["绝密归档"],
                "content": {
                    "html": (
                        "<p>内含核心口令 OMEGA_BODY_SECRET_991</p>"
                        f'<p>绝密预算900万 <a class="rn-wikilink" data-note-id="{pub_target["id"]}" '
                        'data-note-title="公开架构总览">[[公开架构总览]]</a> 严禁外传</p>'
                        '<div class="text-todo-item" data-todo="1" data-due="2026-01-01 09:00">'
                        '<input type="checkbox" class="text-todo-checkbox" />'
                        '<span class="text-todo-text">汇款审批 OMEGA_TODO_777 @2026-01-01 09:00</span></div>'
                    ),
                    "markdown": (
                        "内含核心口令 OMEGA_BODY_SECRET_991\n\n"
                        f"绝密预算900万 [[{pub_target['id']}|公开架构总览]] 严禁外传\n\n"
                        "- [ ] 汇款审批 OMEGA_TODO_777 @2026-01-01 09:00"
                    ),
                    "embeds": [],
                    "docAttachments": [
                        {
                            "id": "doc-1",
                            "assetId": docx_aid,
                            "fileName": "并购协议.docx",
                            "mime": DOCX_MIME,
                            "previewText": "保密合同条款 OMEGA_DOCX_SECRET_555",
                        }
                    ],
                    "voiceClips": [
                        {
                            "id": "vc-1",
                            "title": "闭门录音",
                            "transcript": "语音密文 OMEGA_VOICE_SECRET_111",
                        }
                    ],
                },
            }
        )["note"]
        nid = priv["id"]
        self.vm.update_note_ocr_text(nid, "扫描件密文 OMEGA_OCR_SECRET_333", append=False)

        # Sanity check before lock: all secret tokens & todos are discoverable
        self.assertEqual(len(self.api.search_notes("OMEGA_BODY_SECRET_991")["results"]), 1)
        self.assertEqual(len(self.api.search_notes("OMEGA_DOCX_SECRET_555", "attachment")["results"]), 1)
        self.assertEqual(len(self.api.search_notes("OMEGA_OCR_SECRET_333", "ocr")["results"]), 1)
        self.assertEqual(len(self.api.search_notes("OMEGA_VOICE_SECRET_111", "voice")["results"]), 1)
        self.assertTrue(any("OMEGA_TODO_777" in it["text"] for it in self.api.todo_list_all()["items"]))

        # Lock & relock note
        self.assertTrue(self.api.set_note_lock(nid, "Secret420!", biometric_allowed=True)["ok"])
        self.assertTrue(self.api.relock_note(nid)["ok"])

        # 1. Secret keywords in body, DOCX attachment, OCR, and voice must NOT match in any search scope
        for kw, sc in (
            ("OMEGA_BODY_SECRET_991", "all"),
            ("OMEGA_BODY_SECRET_991", "text"),
            ("OMEGA_DOCX_SECRET_555", "all"),
            ("OMEGA_DOCX_SECRET_555", "attachment"),
            ("OMEGA_OCR_SECRET_333", "all"),
            ("OMEGA_OCR_SECRET_333", "ocr"),
            ("OMEGA_VOICE_SECRET_111", "all"),
            ("OMEGA_VOICE_SECRET_111", "voice"),
            ("绝密预算900万", "all"),
        ):
            hits = self.api.search_notes(kw, sc)["results"]
            self.assertEqual(hits, [], f"Leaked {kw} in scope={sc}: {hits}")

        # Empty-query scoped browses must not expose locked note in attachment/ocr/voice scopes
        for sc in ("attachment", "ocr", "voice"):
            scoped_ids = {r["id"] for r in self.api.search_notes("", sc)["results"]}
            self.assertNotIn(nid, scoped_ids)

        # 2. Title and tag search still find the note, with snippet == "已加锁"
        title_hits = self.api.search_notes("机密财务")["results"]
        self.assertEqual(len(title_hits), 1)
        self.assertEqual(title_hits[0]["id"], nid)
        self.assertEqual(title_hits[0]["snippet"], "已加锁")
        self.assertEqual(title_hits[0]["excerpt"], "已加锁")

        tag_hits = self.api.search_notes("#绝密归档")["results"]
        self.assertEqual(len(tag_hits), 1)
        self.assertEqual(tag_hits[0]["id"], nid)
        self.assertEqual(tag_hits[0]["snippet"], "已加锁")

        # 3. Todos & due reminders hidden while locked
        todos_locked = self.api.todo_list_all("all")
        self.assertTrue(todos_locked["ok"])
        self.assertFalse(any(it["noteId"] == nid for it in todos_locked["items"]))
        self.assertEqual(self.api.todo_toggle_item(nid, 0, True)["code"], "NOTE_LOCKED")
        self.api._todo_scheduler._now_fn = lambda: datetime(2026, 1, 1, 9, 5)
        self.assertEqual(self.api._todo_scheduler.check_once(), [])

        # 4. Backlink snippet from locked note is masked "已加锁"
        rel_pub = self.api.links_get_note_relations(pub_target["id"])
        self.assertTrue(rel_pub["ok"])
        bl = next(x for x in rel_pub["backlinks"] if x["sourceNoteId"] == nid)
        self.assertEqual(bl["snippet"], "已加锁")
        self.assertEqual(bl["contextSnippet"], "已加锁")
        self.assertNotIn("900万", str(bl))

        # Outgoing links from locked note itself are hidden while locked
        rel_priv = self.api.links_get_note_relations(nid)
        self.assertEqual(rel_priv["outgoing"], [])

    def test_04_unlock_passcode_biometrics_fts_reindex_vault_lock_and_remove_lock(self) -> None:
        n = self.api.create_note(
            {
                "type": "text",
                "title": "生物识别验证笔记",
                "content": {
                    "html": '<p>解锁后可见正文 ALPHA_UNLOCK_TOKEN_888</p><div class="text-todo-item" data-todo="1"><input type="checkbox" class="text-todo-checkbox" /><span class="text-todo-text">私密待办任务</span></div>',
                    "markdown": "解锁后可见正文 ALPHA_UNLOCK_TOKEN_888\n- [ ] 私密待办任务",
                    "embeds": [],
                },
            }
        )["note"]
        nid = n["id"]
        self.assertTrue(self.api.set_note_lock(nid, "Alpha#888", biometric_allowed=True)["ok"])
        self.assertTrue(self.api.relock_note(nid)["ok"])

        # Wrong passcode rejected
        bad_unl = self.api.unlock_note(nid, passcode="Wrong#000", use_biometrics=False)
        self.assertFalse(bad_unl["ok"])
        self.assertEqual(bad_unl["code"], "WRONG_NOTE_PASSCODE")
        self.assertTrue(self.vm.is_note_locked_effective(nid))

        # Failed OS biometric verification rejected
        self.bio_allow = False
        bio_fail = self.api.unlock_note(nid, use_biometrics=True)
        self.assertFalse(bio_fail["ok"])
        self.assertEqual(bio_fail["code"], "BIOMETRIC_FAILED")

        # Successful OS biometric verification unlocks & re-indexes FTS5 + Todos + Export
        self.bio_allow = True
        self.assertEqual(self.api.get_biometric_status(), {"ok": True, "available": True})
        bio_ok = self.api.unlock_note(nid, use_biometrics=True)
        self.assertTrue(bio_ok["ok"], bio_ok)
        self.assertIn("ALPHA_UNLOCK_TOKEN_888", bio_ok["note"]["content"]["markdown"])
        self.assertEqual(len(self.api.search_notes("ALPHA_UNLOCK_TOKEN_888")["results"]), 1)
        self.assertTrue(any(it["noteId"] == nid for it in self.api.todo_list_all()["items"]))
        md_exp = self.api.export_note_markdown(nid)
        self.assertTrue(md_exp["ok"])
        self.assertIn("ALPHA_UNLOCK_TOKEN_888", md_exp["markdown"])

        # Relock immediately re-masks FTS5
        self.assertTrue(self.api.relock_note(nid)["ok"])
        self.assertEqual(self.api.search_notes("ALPHA_UNLOCK_TOKEN_888")["results"], [])

        # Unlock via passcode, then lock_vault -> unlock_vault clears RAM session unlock state
        pwd_ok = self.api.unlock_note(nid, passcode="Alpha#888")
        self.assertTrue(pwd_ok["ok"])
        self.assertEqual(len(self.api.search_notes("ALPHA_UNLOCK_TOKEN_888")["results"]), 1)

        self.assertTrue(self.api.lock_vault()["ok"])
        self.assertEqual(self.vm._unlocked_note_ids, set())
        self.assertTrue(self.api.unlock_vault("VaultMaster420!")["ok"])
        self.assertTrue(self.vm.is_note_locked_effective(nid))
        self.assertTrue(self.api.get_note(nid)["locked"])
        self.assertEqual(self.api.search_notes("ALPHA_UNLOCK_TOKEN_888")["results"], [])

        # Disallowing biometrics rejects biometric unlock even when OS verifier returns True
        self.assertTrue(self.api.set_note_lock(nid, "Beta#999", biometric_allowed=False, current_passcode="Alpha#888")["ok"])
        self.assertTrue(self.api.relock_note(nid)["ok"])
        self.assertEqual(self.api.unlock_note(nid, use_biometrics=True)["code"], "BIOMETRIC_FAILED")

        # remove_note_lock requires valid passcode, then permanently removes lock
        self.assertEqual(self.api.remove_note_lock(nid, passcode="wrong")["code"], "WRONG_NOTE_PASSCODE")
        rm_ok = self.api.remove_note_lock(nid, passcode="Beta#999")
        self.assertTrue(rm_ok["ok"], rm_ok)
        self.assertNotIn("noteLock", rm_ok["note"])
        self.assertFalse(rm_ok["summary"]["noteLocked"])
        self.assertNotEqual(rm_ok["summary"]["excerpt"], "已加锁")
        self.assertEqual(len(self.api.search_notes("ALPHA_UNLOCK_TOKEN_888")["results"]), 1)

    def test_05_cross_device_sync_preserves_note_lock_and_starts_locked_on_receiver(self) -> None:
        vm_b = VaultManager(self.root / "VaultB", kdf_params=FAST_KDF)
        vm_b.init_vault("password", "ReceiverMaster420!")
        api_b = RunNoteApi(vm_b)
        stage_dir: Path | None = None
        stage_dir_2: Path | None = None
        try:
            src_note = self.api.create_note(
                {
                    "type": "text",
                    "title": "跨端私密同步笔记",
                    "tags": ["跨端"],
                    "content": {
                        "html": "<p>跨端同步密文 SYNC_PRIVATE_PAYLOAD_2026</p>",
                        "markdown": "跨端同步密文 SYNC_PRIVATE_PAYLOAD_2026",
                        "embeds": [],
                    },
                }
            )["note"]
            nid = src_note["id"]
            set_res = self.api.set_note_lock(nid, "SyncCode#77", biometric_allowed=True)
            self.assertTrue(set_res["ok"])

            stage_dir, _meta_file, file_specs, inline_meta = stage_parcel_files_for_send(
                self.vm,
                nid,
                origin_device_id="dev_win_a",
                origin_platform="windows",
            )
            manifest = {
                "inline_payload": inline_meta,
                "sender": {"device_id": "dev_win_a", "label": "桌面端 A", "platform": "windows"},
                "blobs": [],
            }
            pulled_files = [str(fp) for fp, _role in file_specs]
            imported = import_pulled_parcel_into_vault(vm_b, manifest, pulled_files, ext_to_mime=_EXT_TO_MIME)
            self.assertEqual(len(imported), 1)
            self.assertEqual(imported[0]["summary"]["id"], nid)
            self.assertTrue(imported[0]["summary"]["noteLocked"])
            self.assertEqual(imported[0]["summary"]["excerpt"], "已加锁")

            # Receiver vault starts with the synced note LOCKED and unsearchable by body
            self.assertTrue(vm_b.is_note_locked_effective(nid))
            gated_b = api_b.get_note(nid)
            self.assertTrue(gated_b["locked"])
            self.assertEqual(gated_b["note"]["content"], {})
            self.assertEqual(api_b.search_notes("SYNC_PRIVATE_PAYLOAD_2026")["results"], [])

            # Receiver unlocks with the exact same portable passcode
            self.assertEqual(api_b.unlock_note(nid, passcode="WrongPass")["code"], "WRONG_NOTE_PASSCODE")
            unl_b = api_b.unlock_note(nid, passcode="SyncCode#77")
            self.assertTrue(unl_b["ok"], unl_b)
            self.assertIn("SYNC_PRIVATE_PAYLOAD_2026", unl_b["note"]["content"]["markdown"])
            self.assertEqual(vm_b.get_note(nid)["noteLock"], set_res["noteLock"])

            # Removing lock on sender and syncing fast-forwards removal on receiver
            self.vm.record_note_synced(nid, "dev_mac_b", "Mac B", "macos")
            self.assertTrue(self.api.remove_note_lock(nid, passcode="SyncCode#77")["ok"])
            stage_dir_2, _mf2, specs_2, meta_2 = stage_parcel_files_for_send(
                self.vm, nid, origin_device_id="dev_win_a", origin_platform="windows"
            )
            imp_2 = import_pulled_parcel_into_vault(
                vm_b,
                {"inline_payload": meta_2, "sender": {"device_id": "dev_win_a", "label": "桌面端 A", "platform": "windows"}, "blobs": []},
                [str(fp) for fp, _ in specs_2],
                ext_to_mime=_EXT_TO_MIME,
            )
            self.assertEqual(imp_2[0]["action"], "updated")
            self.assertFalse(imp_2[0]["summary"]["noteLocked"])
            self.assertFalse(vm_b.is_note_locked_effective(nid))
        finally:
            api_b.shutdown()
            for sd in (stage_dir, stage_dir_2):
                if sd and sd.exists():
                    shutil.rmtree(sd, ignore_errors=True)

    def test_06_invariants_vendored_hashes_caps_lf_and_minimalist_ui_copy(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")
        self.assertTrue(issubclass(RunNoteApi, NoteLockApiMixin))

        # 1. All 6 iOS-vendored files 100% untouched
        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            fp = REPO_ROOT / rel_path
            self.assertEqual(hashlib.sha256(fp.read_bytes()).hexdigest().upper(), expected_sha, rel_path)

        # 2. Modular line & byte caps
        api_lines = len((REPO_ROOT / "runnote" / "api.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(api_lines, 300)
        nl_py_lines = len((REPO_ROOT / "runnote" / "domains" / "note_lock_api.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(nl_py_lines, 420)
        nl_js_lines = len((REPO_ROOT / "web" / "js" / "note_lock.js").read_text(encoding="utf-8").splitlines())
        self.assertLess(nl_js_lines, 320)

        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {df.name}")
            self.assertLess(len(raw.decode("utf-8").splitlines()), 500, df.name)

        for py_f in sorted((REPO_ROOT / "runnote").glob("*.py")):
            self.assertLess(len(py_f.read_bytes().replace(b"\r\n", b"\n")), 68_000, py_f.name)
        for js_f in sorted((REPO_ROOT / "web" / "js").glob("*.js")):
            self.assertLess(len(js_f.read_bytes().replace(b"\r\n", b"\n")), 66_500, js_f.name)

        # 3. Pure LF line endings on all edited/created files
        for rel in (
            "VERSION",
            "runnote/__init__.py",
            "runnote/api.py",
            "runnote/vault.py",
            "runnote/vault_codec.py",
            "runnote/domains/__init__.py",
            "runnote/domains/fts_search.py",
            "runnote/domains/links_api.py",
            "runnote/domains/note_lock_api.py",
            "runnote/domains/notes_api.py",
            "runnote/domains/pdf_export_api.py",
            "runnote/domains/todo_api.py",
            "web/index.html",
            "web/js/app.js",
            "web/js/bridge.js",
            "web/js/modals.js",
            "web/js/note_lock.js",
            "web/styles/app.css",
            "tests/test_v420_note_privacy_lock.py",
        ):
            fp = REPO_ROOT / rel
            raw = fp.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR byte found in {rel}")
            self.assertTrue(raw.endswith(b"\n"), f"Missing trailing LF in {rel}")

        # 4. Ultra-minimalist UI copy check
        nl_js_src = (REPO_ROOT / "web" / "js" / "note_lock.js").read_text(encoding="utf-8")
        idx_html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="btn-note-lock"', idx_html)
        for label in ("加锁", "已加锁", "解锁", "生物识别解锁", "立即锁定", "修改口令", "移除锁", "口令", "确认口令", "允许生物识别"):
            self.assertIn(label, nl_js_src)
        for forbidden in ("PBKDF2", "HMAC", "SHA-256", "Windows Hello", "Touch ID", "LocalAuthentication", "UserConsentVerifier"):
            self.assertNotIn(forbidden, nl_js_src)
            self.assertNotIn(forbidden, idx_html)


if __name__ == "__main__":
    unittest.main()
