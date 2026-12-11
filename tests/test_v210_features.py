"""Comprehensive unit & integration tests for RunNote Desktop v2.1.0 features."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runnote.api import RunNoteApi
from runnote.qr_codec import INACTIVE_DEVICE_TTL_SEC, SYNCTOOL_PROFILE_SCHEMA
from runnote.sync_engine import SYNCTOOL_APP_ID, SYNCTOOL_SCHEMA, SyncEngine
from runnote.vault import VaultManager
from runnote.vault_codec import compute_note_content_hash, parse_iso_to_epoch

FAST_KDF = {"opslimit": 1, "memlimit": 8 * 1024 * 1024, "alg": 2}
TINY_PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg=="
)


def _iso_at(epoch_sec: float) -> str:
    return datetime.fromtimestamp(epoch_sec, tz=timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class TestV210Features(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self._tmp.name)
        self.vault = VaultManager(self.base / "RunNoteConfig", kdf_params=FAST_KDF)
        self.vault.init_vault("password", "pass1234")
        self.fake_bin = self.base / ("synctool.exe" if sys.platform == "win32" else "synctool")
        self.fake_bin.write_bytes(b"MZ-fake-synctool")
        self.engine = SyncEngine(self.vault, bin_path=self.fake_bin)
        self.api = RunNoteApi(self.vault)
        self.api._sync_engine = self.engine

    def tearDown(self) -> None:
        self.api.shutdown()
        self.engine.close()
        self._tmp.cleanup()

    def _seed_paired_keystore(self, relay_mode: str = "custom") -> Path:
        cfg_dir = self.engine._ensure_hydrated()
        ks = {
            "version": 1,
            "device_id": "a" * 32,
            "local_label": "办公台式机",
            "master_seed_b64": "SEED_MUST_NOT_CHANGE_1234567890",
            "relays": {
                "r1": {
                    "relay_id": "r1",
                    "endpoint": "https://relay.example.invalid:54843",
                    "is_default": True,
                }
            },
            "devices": {
                "b" * 32: {
                    "device_id": "b" * 32,
                    "label": "旧手机名",
                    "platform": "android",
                    "paired_at": 1_710_000_000,
                    "revoked": False,
                },
                "c" * 32: {
                    "device_id": "c" * 32,
                    "label": "已移除设备",
                    "platform": "ios",
                    "paired_at": 1_710_000_000,
                    "revoked": True,
                },
            },
        }
        (cfg_dir / "keystore.json").write_text(json.dumps(ks, ensure_ascii=False, indent=2), encoding="utf-8")
        self.engine._write_sync_meta(
            cfg_dir,
            {
                "relayMode": relay_mode,
                "deviceLabel": "办公台式机",
                "deviceId": "a" * 32,
            },
        )
        self.engine._persist_state()
        return cfg_dir

    def test_device_rename_clamp_preserve_seed_and_profile_broadcast(self) -> None:
        cfg_dir = self._seed_paired_keystore(relay_mode="custom")
        sent_cmds: list[list[str]] = []
        sent_payloads: list[dict] = []

        def fake_run(cmd, **kwargs):
            sent_cmds.append(list(cmd))
            if "send" in cmd and "--inline-json" in cmd:
                idx = cmd.index("--inline-json")
                sent_payloads.append(json.loads(Path(cmd[idx + 1]).read_text(encoding="utf-8")))
                out = json.dumps({"type": "result", "data": {"mode": "spool", "msg_id": "m" * 32, "item_id": "i1"}})
                return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")
            raise AssertionError(f"unexpected CLI call: {cmd}")

        long_name = "  我的主力笔记本-" + ("甲" * 70) + "  "
        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_run):
            res = self.engine.set_device_label(long_name, broadcast=True, _sync_broadcast=True)

        self.assertTrue(res["ok"])
        self.assertEqual(len(res["deviceLabel"]), 64)
        self.assertEqual(res["relayMode"], "custom")

        # Keystore master_seed and custom relay profile must remain 100% intact
        ks_after = json.loads((cfg_dir / "keystore.json").read_text(encoding="utf-8"))
        self.assertEqual(ks_after["master_seed_b64"], "SEED_MUST_NOT_CHANGE_1234567890")
        self.assertEqual(ks_after["relays"]["r1"]["endpoint"], "https://relay.example.invalid:54843")
        self.assertEqual(ks_after["local_label"], res["deviceLabel"])

        # Broadcast sent ONLY to active (!revoked) peer b*32 via spool mode + runnote.profile.v1
        self.assertEqual(len(sent_cmds), 1)
        cmd0 = sent_cmds[0]
        self.assertIn("--mode", cmd0)
        self.assertEqual(cmd0[cmd0.index("--mode") + 1], "spool")
        self.assertEqual(cmd0[cmd0.index("--to") + 1], "b" * 32)
        self.assertEqual(cmd0[cmd0.index("--schema") + 1], SYNCTOOL_PROFILE_SCHEMA)
        self.assertNotIn("--file", cmd0)

        self.assertEqual(len(sent_payloads), 1)
        p0 = sent_payloads[0]
        self.assertEqual(p0["op"], "device_rename")
        self.assertEqual(p0["deviceId"], "a" * 32)
        self.assertEqual(p0["label"], res["deviceLabel"])
        self.assertIn(p0["platform"], ("windows", "macos"))
        self.assertGreater(int(p0["updatedAt"]), 1_700_000_000)

        # Profile broadcast must NOT touch deviceLastTransferAt
        meta_after = self.engine._read_sync_meta(cfg_dir)
        self.assertFalse(meta_after.get("deviceLastTransferAt"))

        # API bridge sync_set_device_label works in custom mode without requiring URI
        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_run):
            api_res = self.api.sync_set_device_label("客厅电脑")
        self.assertTrue(api_res["ok"])
        self.assertEqual(api_res["deviceLabel"], "客厅电脑")

    def test_passive_manifest_rename_piggyback_profile_burn_and_anti_rollback(self) -> None:
        cfg_dir = self._seed_paired_keystore(relay_mode="builtin")
        with mock.patch("runnote.sync_engine.subprocess.run") as m_dis_chk:
            self.assertEqual(self.engine.check_inbox(), {"ok": True, "count": 0, "items": []})
            m_dis_chk.assert_not_called()
        cfg_dir = self._seed_paired_keystore(relay_mode="builtin_cn")
        peer_id = "b" * 32
        self.engine._write_sync_meta(cfg_dir, {"deviceLastTransferAt": {peer_id: 1_715_000_000}})
        self.engine._persist_state()

        # Create a synced note referencing peer_id with old label
        note, _ = self.vault.create_note({"type": "text", "title": "周报", "content": {"html": "<p>ok</p>", "embeds": []}})
        self.vault.record_note_synced(note["id"], peer_id, "旧手机名", "android", auto_push=True)

        burned_items: list[str] = []

        inbox_payload = [
            {
                "item_id": "prof_item_1",
                "created_at": 1_720_000_100,
                "total_bytes": 128,
                "manifest": {
                    "schema": SYNCTOOL_PROFILE_SCHEMA,
                    "created_at": 1_720_000_100,
                    "sender": {"device_id": peer_id, "label": "我的新 Pixel", "platform": "android"},
                    "inline_payload": {
                        "op": "device_rename",
                        "deviceId": peer_id,
                        "label": "我的新 Pixel",
                        "platform": "android",
                        "updatedAt": 1_720_000_105,
                    },
                    "blobs": [],
                },
            },
            {
                "item_id": "note_item_1",
                "created_at": 1_720_000_090,
                "total_bytes": 2048,
                "manifest": {
                    "schema": SYNCTOOL_SCHEMA,
                    "created_at": 1_720_000_090,
                    "sender": {"device_id": peer_id, "label": "过期的旧名字", "platform": "android"},
                    "inline_payload": {"title": "架构草图", "noteType": "topology"},
                    "blobs": [],
                },
            },
        ]

        def fake_cli(cmd, **kwargs):
            if "inbox" in cmd and "list" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"type": "result", "data": inbox_payload}) + "\n", stderr=""
                )
            if "recv" in cmd and "--item" in cmd:
                iid = cmd[cmd.index("--item") + 1]
                burned_items.append(iid)
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"type": "result", "data": {"manifest": {}, "files": []}}) + "\n", stderr=""
                )
            raise AssertionError(f"unexpected CLI call: {cmd}")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli):
            chk = self.engine.check_inbox()

        self.assertTrue(chk["ok"])
        # Profile item MUST be hidden from inbox items & badge count
        self.assertEqual(chk["count"], 1)
        self.assertEqual(len(chk["items"]), 1)
        self.assertEqual(chk["items"][0]["itemId"], "note_item_1")
        self.assertEqual(chk["items"][0]["noteType"], "topology")
        # Anti-rollback: older timestamp (1_720_000_090 < 1_720_000_105) did NOT revert "我的新 Pixel"
        self.assertEqual(chk["items"][0]["senderLabel"], "我的新 Pixel")
        # Profile item was silently burned via recv --item
        self.assertEqual(burned_items, ["prof_item_1"])

        # Keystore & vault note peer label updated; deviceLastTransferAt NOT refreshed by profile parcel!
        ks = self.engine._read_keystore_dict(cfg_dir)
        self.assertEqual(ks["devices"][peer_id]["label"], "我的新 Pixel")
        updated_note = self.vault.get_note(note["id"])
        self.assertEqual(updated_note["syncMeta"]["peers"][peer_id]["label"], "我的新 Pixel")
        meta = self.engine._read_sync_meta(cfg_dir)
        self.assertEqual(meta["deviceLabelUpdatedAt"][peer_id], 1_720_000_105)
        self.assertEqual(meta["deviceLastTransferAt"][peer_id], 1_715_000_000)

        # Spoofed deviceId in inline_payload is ignored
        spoof_manifest = {
            "schema": SYNCTOOL_PROFILE_SCHEMA,
            "created_at": 1_720_000_999,
            "sender": {"device_id": peer_id, "label": "我的新 Pixel"},
            "inline_payload": {
                "op": "device_rename",
                "deviceId": "f" * 32,
                "label": "伪造名称",
                "updatedAt": 1_720_000_999,
            },
        }
        self.engine._observe_verified_manifest(spoof_manifest, is_note_transfer=False)
        self.assertEqual(self.engine._read_keystore_dict(cfg_dir)["devices"][peer_id]["label"], "我的新 Pixel")

    def test_7day_inactive_device_prune_migration_guards_and_autopush_clear(self) -> None:
        cfg_dir = self._seed_paired_keystore(relay_mode="builtin_cn")
        peer_id = "b" * 32
        note, _ = self.vault.create_note({"type": "text", "title": "同步文档", "content": {"html": "<p>1</p>", "embeds": []}})
        self.vault.record_note_synced(note["id"], peer_id, "我的手机", "android", auto_push=True)
        self.assertTrue(self.vault.get_note(note["id"])["syncMeta"]["peers"][peer_id]["autoPush"])

        revoked_ids: list[str] = []
        pending_inbox_entries: list[dict] = []

        def fake_cli(cmd, **kwargs):
            if "inbox" in cmd and "list" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"type": "result", "data": pending_inbox_entries}) + "\n", stderr=""
                )
            if "device" in cmd and "revoke" in cmd:
                did = cmd[cmd.index("revoke") + 1]
                revoked_ids.append(did)
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps({"type": "result", "data": {"device_id": did, "revoked": True}}) + "\n", stderr=""
                )
            raise AssertionError(f"unexpected CLI call: {cmd}")

        t0 = 1_750_000_000
        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli):
            # 1) First-time migration initializes anchor >= t0 and does NOT revoke existing device
            pruned0 = self.engine.prune_inactive_devices(force=True, now_sec=t0)
            self.assertEqual(pruned0, [])
            self.assertEqual(revoked_ids, [])
            anchor = self.engine._read_sync_meta(cfg_dir)["deviceLastTransferAt"][peer_id]
            self.assertGreaterEqual(anchor, t0)

            # Force anchor to t0 for deterministic window checks
            self.engine._write_sync_meta(cfg_dir, {"deviceLastTransferAt": {peer_id: t0}})

            # 2) Clock rollback (now_sec <= anchor) & invalid clock (< 1_700_000_000) skip safely
            self.assertEqual(self.engine.prune_inactive_devices(force=True, now_sec=1_600_000_000), [])
            self.assertEqual(self.engine.prune_inactive_devices(force=True, now_sec=t0 - 500), [])
            self.assertEqual(self.engine.prune_inactive_devices(force=True, now_sec=t0 + INACTIVE_DEVICE_TTL_SEC - 1), [])

            # 3) Pending runnote.note.v2 in inbox blocks auto-revoke even past 7 days
            pending_inbox_entries.append(
                {
                    "item_id": "pending_note_1",
                    "manifest": {"schema": SYNCTOOL_SCHEMA, "sender": {"device_id": peer_id, "label": "手机"}},
                }
            )
            self.assertEqual(
                self.engine.prune_inactive_devices(force=True, now_sec=t0 + INACTIVE_DEVICE_TTL_SEC + 10),
                [],
            )
            self.assertEqual(revoked_ids, [])

            # 4) Active sync session blocks auto-revoke
            pending_inbox_entries.clear()
            dummy_proc = mock.MagicMock()
            dummy_proc.poll.return_value = None
            from runnote.sync_engine import _SyncSession

            self.engine._sessions["live1"] = _SyncSession(
                session_id="live1", kind="recv", mode="sas", proc=dummy_proc, state="awaiting_sas"
            )
            self.assertEqual(
                self.engine.prune_inactive_devices(force=True, now_sec=t0 + INACTIVE_DEVICE_TTL_SEC + 10),
                [],
            )
            self.engine._sessions.clear()

            # 5) Past 7 days with no active session and no pending note -> revokes & clears autoPush!
            pruned_done = self.engine.prune_inactive_devices(force=True, now_sec=t0 + INACTIVE_DEVICE_TTL_SEC + 10)
            self.assertEqual(pruned_done, [peer_id])
            self.assertEqual(revoked_ids, [peer_id])

        self.assertFalse(self.vault.get_note(note["id"])["syncMeta"]["peers"][peer_id]["autoPush"])
        self.assertNotIn(peer_id, self.engine._read_sync_meta(cfg_dir).get("deviceLastTransferAt", {}))

    def test_one_way_responder_sas_zero_second_click_and_initiator_retry(self) -> None:
        self._seed_paired_keystore()

        # Part A: Responder (`recv --stdin` in SAS mode) auto-acks `"y\n"` without UI confirm click!
        resp_script = self.base / "fake_responder_recv.py"
        out_note_file = self.base / "note.json"
        out_note_file.write_text(
            json.dumps(
                {
                    "schemaVersion": 2,
                    "id": "note-resp-1",
                    "type": "mindmap",
                    "title": "免二次点击导图",
                    "content": {"rootId": "r", "nodes": {"r": {"id": "r", "text": "中心主题", "children": []}}},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        resp_script.write_text(
            "\n".join(
                [
                    "import json, sys, time",
                    "code = sys.stdin.readline().strip()",
                    "assert code == '7K3M-9P2Q'",
                    "print(json.dumps({'type':'event','event':'sas_ready','sas':'654321'}), flush=True)",
                    "print(json.dumps({'type':'event','event':'awaiting_sas','sas':'654321','role':'responder'}), flush=True)",
                    "ack = sys.stdin.readline().strip()",
                    "assert ack.lower() == 'y', f'expected auto y, got {ack!r}'",
                    "time.sleep(0.18)",
                    "print(json.dumps({'type':'event','event':'transfer_progress','stage':'receiving','bytes_done':512,'bytes_total':1024}), flush=True)",
                    "time.sleep(0.18)",
                    f"print(json.dumps({{'type':'result','data':{{'manifest':{{'schema':'{SYNCTOOL_SCHEMA}','sender':{{'device_id':'{'b'*32}','label':'Pixel 9'}}}},'files':[{str(out_note_file)!r}]}}}}), flush=True)",
                ]
            ),
            encoding="utf-8",
        )

        orig_popen = subprocess.Popen

        def fake_resp_popen(cmd, **kwargs):
            return orig_popen([sys.executable, str(resp_script)], **{k: v for k, v in kwargs.items() if k != "creationflags"})

        with mock.patch("runnote.sync_engine.subprocess.Popen", side_effect=fake_resp_popen):
            started = self.api.sync_recv_oneshot("7K3M-9P2Q")
            self.assertTrue(started["ok"])
            sid = started["sessionId"]

            # Responder immediately holds 6-digit SAS in sas_required state while CLI already received "y\n"
            saw_sas = False
            saw_receiving = False
            final = started
            deadline = time.time() + 4.0
            while time.time() < deadline:
                if final.get("state") == "sas_required" and final.get("sas") == "654321":
                    saw_sas = True
                    self.assertEqual(final.get("role"), "responder")
                if final.get("state") == "receiving":
                    saw_receiving = True
                if final.get("state") == "completed":
                    break
                time.sleep(0.05)
                final = self.api.sync_pair_poll(sid)

            self.assertTrue(saw_sas, "Responder must expose 6-digit SAS while waiting for initiator")
            self.assertTrue(saw_receiving, "Responder must transition to live receiving state on transfer_progress")
            self.assertEqual(final["state"], "completed")
            self.assertEqual(final["count"], 1)
            self.assertEqual(final["imported"][0]["title"], "免二次点击导图")
            self.assertEqual(final["imported"][0]["type"], "mindmap")

        # Part B: Initiator multi-retry SAS (`sasAttempts` 1 -> 2 -> paired)
        init_script = self.base / "fake_initiator_retry.py"
        init_script.write_text(
            "\n".join(
                [
                    "import json, sys",
                    "print(json.dumps({'type':'event','event':'offer_ready','room_id':'r2','display_code':'1A2B-3C4D','mode':2}), flush=True)",
                    "print(json.dumps({'type':'event','event':'awaiting_sas','role':'initiator'}), flush=True)",
                    "s1 = sys.stdin.readline().strip()",
                    "assert s1 == '000000'",
                    "print(json.dumps({'type':'event','event':'awaiting_sas','role':'initiator'}), flush=True)",
                    "s2 = sys.stdin.readline().strip()",
                    "assert s2 == '654321'",
                    "print(json.dumps({'type':'result','data':{'device_id':'d'*32,'label':'iPad','platform':'ios','paired_at':1750000100}}), flush=True)",
                ]
            ),
            encoding="utf-8",
        )

        def fake_init_popen(cmd, **kwargs):
            return orig_popen([sys.executable, str(init_script)], **{k: v for k, v in kwargs.items() if k != "creationflags"})

        with mock.patch("runnote.sync_engine.subprocess.Popen", side_effect=fake_init_popen):
            offer = self.api.sync_pair_offer("sas")
            sid2 = offer["sessionId"]
            deadline = time.time() + 3.0
            cur = offer
            while time.time() < deadline and cur.get("sasAttempts", 0) < 1:
                time.sleep(0.04)
                cur = self.api.sync_pair_poll(sid2)
            self.assertEqual(cur["sasAttempts"], 1)

            self.api.sync_confirm_sas(sid2, "000000")
            while time.time() < deadline and cur.get("sasAttempts", 0) < 2:
                time.sleep(0.04)
                cur = self.api.sync_pair_poll(sid2)
            self.assertEqual(cur["sasAttempts"], 2)
            self.assertEqual(cur["state"], "sas_required")

            self.api.sync_confirm_sas(sid2, "654321")
            while time.time() < deadline and cur.get("state") != "completed":
                time.sleep(0.04)
                cur = self.api.sync_pair_poll(sid2)
            self.assertEqual(cur["state"], "completed")

        # Part C: Initiator cancel while in awaiting_sas closes stdin first so child sees EOF & closes room gracefully
        eof_marker = self.base / "graceful_eof_closed.txt"
        cancel_script = self.base / "fake_initiator_cancel.py"
        cancel_script.write_text(
            "\n".join(
                [
                    "import json, sys, pathlib",
                    "print(json.dumps({'type':'event','event':'offer_ready','room_id':'r3','display_code':'9Z8Y-7X6W','mode':2}), flush=True)",
                    "print(json.dumps({'type':'event','event':'awaiting_sas','role':'initiator'}), flush=True)",
                    "line = sys.stdin.readline()",
                    "if line == '':",
                    f"    pathlib.Path({str(eof_marker)!r}).write_text('EOF_OK', encoding='utf-8')",
                    "    sys.exit(4)",
                ]
            ),
            encoding="utf-8",
        )

        def fake_cancel_popen(cmd, **kwargs):
            return orig_popen([sys.executable, str(cancel_script)], **{k: v for k, v in kwargs.items() if k != "creationflags"})

        with mock.patch("runnote.sync_engine.subprocess.Popen", side_effect=fake_cancel_popen):
            offer3 = self.api.sync_pair_offer("sas")
            sid3 = offer3["sessionId"]
            deadline3 = time.time() + 3.0
            cur3 = offer3
            while time.time() < deadline3 and cur3.get("state") != "sas_required":
                time.sleep(0.04)
                cur3 = self.api.sync_pair_poll(sid3)
            self.assertEqual(cur3["state"], "sas_required")
            self.api.sync_pair_cancel(sid3)
            self.assertTrue(eof_marker.is_file(), "Initiator cancel must close stdin first so CLI receives EOF")

    def test_30day_trash_autopurge_backfill_backup_empty_trash_and_api_timers(self) -> None:
        asset_id, _ = self.vault.save_asset(TINY_PNG_DATA_URL, mime="image/png")
        n1, _ = self.vault.create_note(
            {
                "type": "text",
                "title": "待清理笔记",
                "content": {"html": f'<p>图</p><img data-asset-id="{asset_id}" />', "embeds": []},
            }
        )
        n2, _ = self.vault.create_note({"type": "sketch", "title": "近期删除笔记", "content": {"strokes": [], "shapes": []}})
        n3, _ = self.vault.create_note({"type": "topology", "title": "正常保留笔记", "content": {"nodes": [], "links": [], "groups": []}})
        self.vault.create_note_snapshot(n1["id"], label="快照1")

        # Simulate active autopush timer on n1, then soft-delete via API
        fake_timer = threading.Timer(60.0, lambda: None)
        self.api._autopush_timers[n1["id"]] = fake_timer
        hash_before_trash = compute_note_content_hash(self.vault.get_note(n1["id"]))

        del_res = self.api.delete_note(n1["id"], permanent=False)
        self.assertTrue(del_res["ok"])
        self.assertNotIn(n1["id"], self.api._autopush_timers)

        trashed_n1 = self.vault.get_note(n1["id"])
        self.assertTrue(trashed_n1["trashed"])
        self.assertTrue(trashed_n1.get("trashedAt"))
        self.assertEqual(compute_note_content_hash(trashed_n1), hash_before_trash)

        # Simulate legacy trashed note n2 missing trashedAt
        self.vault.delete_note(n2["id"], permanent=False)
        dek = bytes(self.vault._dek)
        from runnote.crypto import KIND_NOTE, atomic_write_bytes, decrypt_json, encrypt_json

        n2_disk = decrypt_json(self.vault._note_path(n2["id"]).read_bytes(), dek, expected_kind=KIND_NOTE, file_id=n2["id"])
        n2_disk.pop("trashedAt", None)
        atomic_write_bytes(self.vault._note_path(n2["id"]), encrypt_json(n2_disk, dek, kind=KIND_NOTE, file_id=n2["id"]))
        self.vault._index[n2["id"]]["trashedAt"] = None

        base_ts = parse_iso_to_epoch(trashed_n1["trashedAt"])
        assert base_ts is not None

        # First scan at base_ts + 100s: backfills n2.trashedAt without deleting n1 or n2
        purged_initial = self.vault.purge_expired_trash(30, now_sec=base_ts + 100)
        self.assertEqual(purged_initial, 0)
        backfilled_ts = self.vault.get_note(n2["id"]).get("trashedAt")
        self.assertEqual(backfilled_ts, _iso_at(base_ts + 100))

        # Clock rollback (now_sec < trashedAt) skips safely
        self.assertEqual(self.vault.purge_expired_trash(30, now_sec=base_ts - 3600), 0)

        # Backup & restore preserves trashedAt
        bak_path = self.base / "test_trash.rnbak"
        self.vault.export_backup(bak_path)
        self.vault.restore_backup(bak_path)
        self.vault.unlock("pass1234")
        self.assertEqual(self.vault.get_note(n1["id"])["trashedAt"], trashed_n1["trashedAt"])

        # Advance 30 days + 10s past n1's trashedAt (n2 is 90s younger -> stays!)
        purged_30d = self.vault.purge_expired_trash(30, now_sec=base_ts + 30 * 86400 + 10)
        self.assertEqual(purged_30d, 1)
        self.assertFalse(self.vault._note_path(n1["id"]).exists())
        self.assertFalse(self.vault._note_history_dir(n1["id"]).exists())
        # Orphan asset referenced only by purged n1 + its history is also GC'd!
        self.assertFalse((self.vault.assets_dir / f"{asset_id}.rna").exists())
        self.assertTrue(self.vault._note_path(n2["id"]).exists())

        # Restore + version restore schedule autopush when autoPush=True & dirty
        self.vault.record_note_synced(n3["id"], "b" * 32, "手机", "android", auto_push=True)
        v_old = self.vault.create_note_snapshot(n3["id"], label="v1")
        n3_cur = self.vault.get_note(n3["id"])
        n3_cur["title"] = "改后标题"
        self.vault.save_note(n3_cur)
        self.vault.record_note_synced(n3["id"], "b" * 32, "手机", "android", auto_push=True)
        r_ver = self.api.restore_note_version(n3["id"], v_old["versionId"])
        self.assertTrue(r_ver["ok"])
        self.assertIn(n3["id"], self.api._autopush_timers)
        self.api._cancel_all_autopush_timers()

        # empty_trash removes remaining trashed n2 while keeping active n3
        emp = self.api.empty_trash()
        self.assertTrue(emp["ok"])
        self.assertEqual(emp["removedCount"], 1)
        self.assertEqual(len(self.vault.list_notes({"trashed": True})), 0)
        self.assertTrue(any(x["id"] == n3["id"] for x in self.vault.list_notes({"trashed": False})))

    def test_v210_ui_contracts_and_module_byte_caps(self) -> None:
        capped_files = [
            *sorted((ROOT / "runnote").glob("*.py")),
            ROOT / "web" / "js" / "app.js",
            ROOT / "web" / "js" / "modals.js",
            ROOT / "web" / "js" / "sync_modal.js",
            ROOT / "web" / "js" / "history_preview.js",
            ROOT / "web" / "js" / "ocr_studio.js",
            ROOT / "web" / "js" / "ocr_settings.js",
            ROOT / "web" / "js" / "bridge.js",
        ]
        for fpath in capped_files:
            normalized = fpath.read_bytes().replace(b"\r\n", b"\n")
            self.assertNotIn(b"\r", normalized, f"Bare CR found in {fpath.name}")
            cap = 66_500 if fpath.suffix == ".js" else 68_000
            self.assertLess(len(normalized), cap, f"{fpath.name} exceeds {cap} B cap ({len(normalized)} B)")

        css = (ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")
        self.assertIn("flex-shrink: 0;", css)
        self.assertIn("white-space: nowrap;", css)
        self.assertIn(".sas-input-row", css)
        self.assertIn(".trash-banner", css)
        self.assertIn(".history-preview-stage", css)
        for required_sel in (
            ".text-toolbar-strip",
            ".text-embed-actions",
            ".ocr-rectify-pill",
            ".rn-topo-dock",
            ".rn-topo-group-header",
            ".rn-topo-link-hit",
            ".rn-topo-link-badge",
            'button[title*="纸面"]',
            'button[title*="快捷键"]',
        ):
            self.assertIn(required_sel, css)

        hp_js = (ROOT / "web" / "js" / "history_preview.js").read_text(encoding="utf-8")
        self.assertIn("openHistoryPreviewModal", hp_js)
        self.assertIn("await flushPendingSave()", hp_js)
        self.assertIn("restore_note_version", hp_js)
        self.assertIn("runnote:close-modals", hp_js)
        self.assertIn("确定恢复", hp_js)
        self.assertIn("previewApi", hp_js)
        self.assertIn("WINDOW_BLOCKED_EVENTS", hp_js)

        sm_js = (ROOT / "web" / "js" / "sync_modal.js").read_text(encoding="utf-8")
        relay_card_js = (ROOT / "web" / "js" / "core" / "relay-card.js").read_text(encoding="utf-8")
        self.assertIn("等待对方输入 6 位码", sm_js)
        self.assertIn("wireRelayConfigCard", sm_js)
        self.assertIn("sync_set_device_label", relay_card_js)
        self.assertIn("接收 (${inboxItems.length})", sm_js)
        self.assertIn("待接收 ${inboxItems.length} 篇", sm_js)


if __name__ == "__main__":
    unittest.main()
