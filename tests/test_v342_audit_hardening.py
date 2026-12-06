"""Regression suite for RunNote v3.4.2 audit hardening (D-01 .. D-08)."""

from __future__ import annotations

import os
import struct
import sys
import tempfile
import threading
import time
import types
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from runnote.api import SAFE_EXTERNAL_DOC_EXTS, RunNoteApi
from runnote.app import STALE_TEMP_PREFIXES, _pid_is_alive
from runnote.lan_scan import _score_interface
from runnote.mac_window import (
    call_on_main_thread,
    clamp_macos_window_size,
    is_allowed_local_mic_origin,
)
from runnote.office_codec import (
    MAX_SHEET_COLS,
    MAX_SHEET_ROWS,
    XLSX_MIME,
    build_docx_bytes,
    build_xlsx_bytes,
    parse_delimited_bytes,
    parse_doc_legacy_bytes,
    parse_office_bytes,
    parse_rtf_bytes,
)
from runnote.pdf_tools import PdfSessionManager, _PdfSession
from runnote.qr_codec import _MIME_TO_EXT, collect_note_asset_ids
from runnote.sync_engine import SyncEngine, _SyncSession, find_synctool_binary
from runnote.tray import (
    PBT_APMSUSPEND,
    WM_POWERBROADCAST,
    WM_WTSSESSION_CHANGE,
    WTS_SESSION_LOCK,
    RunNoteTray,
)
from runnote.vault import VaultManager
from runnote.vault_codec import compute_note_content_hash, extract_search_and_excerpt
from runnote.voice_client import VoiceClient, _SESSION_CACHE, clear_voice_session_cache

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}


def _build_ole2_single_stream(stream_name: str, payload: bytes) -> bytes:
    sec_size = 512
    padded_payload = payload.ljust(((len(payload) + sec_size - 1) // sec_size) * sec_size, b"\x00")
    n_data_secs = max(1, len(padded_payload) // sec_size)
    if not padded_payload:
        padded_payload = b"\x00" * sec_size

    fat = [-1] * (sec_size // 4)
    fat[0] = -3  # FATSECT
    fat[1] = -2  # Dir sector
    for idx in range(n_data_secs):
        sec_id = 2 + idx
        fat[sec_id] = (sec_id + 1) if (idx + 1 < n_data_secs) else -2
    fat_bytes = struct.pack(f"<{len(fat)}i", *fat)

    def _dir_entry(name: str, obj_type: int, start_sec: int, size: int) -> bytes:
        ent = bytearray(128)
        nb = (name + "\x00").encode("utf-16-le")
        ent[0 : len(nb)] = nb
        struct.pack_into("<H", ent, 0x40, len(nb))
        ent[0x42] = obj_type
        ent[0x43] = 1
        struct.pack_into("<iii", ent, 0x44, -1, -1, 1 if obj_type == 5 else -1)
        struct.pack_into("<iI", ent, 0x74, start_sec, size)
        return bytes(ent)

    dir_sec = (
        _dir_entry("Root Entry", 5, -2, 0)
        + _dir_entry(stream_name, 2, 2, len(payload))
        + bytes(256)
    )

    hdr = bytearray(sec_size)
    hdr[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HH", hdr, 0x18, 0x003E, 0x0003)
    struct.pack_into("<HH", hdr, 0x1C, 0xFFFE, 9)
    struct.pack_into("<H", hdr, 0x20, 6)
    struct.pack_into("<II", hdr, 0x2C, 1, 1)
    struct.pack_into("<I", hdr, 0x38, 64)  # force regular stream chain (>= 64B)
    struct.pack_into("<iI", hdr, 0x3C, -2, 0)
    struct.pack_into("<iI", hdr, 0x44, -2, 0)
    for k in range(109):
        struct.pack_into("<i", hdr, 0x4C + k * 4, 0 if k == 0 else -1)

    return bytes(hdr) + fat_bytes + dir_sec + padded_payload


class V342AuditHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.vm = VaultManager(self.root / "RunNoteConfig", kdf_params=FAST_KDF)
        self.vm.init_vault("password", "AuditPass42")
        self.api = RunNoteApi(self.vm)

    def tearDown(self) -> None:
        self.api.shutdown()
        self._tmp.cleanup()

    def test_d01_voice_blank_title_and_dual_ocr_voice_save_config(self) -> None:
        vnote, vsummary = self.vm.create_note({"type": "voice", "title": "   "})
        self.assertEqual(vnote["title"], "未命名语音笔记")
        self.assertEqual(vsummary["title"], "未命名语音笔记")

        saved = self.vm.save_config(
            {
                "theme": "dark",
                "idleLockMin": 15,
                "ocr": {"mode": "custom", "host": "https://ocr.internal.example:8443", "autoIndex": False},
                "voice": {"mode": "custom", "host": "https://voice.internal.example:9443"},
            }
        )
        self.assertEqual(saved["theme"], "dark")
        self.assertEqual(saved["idleLockMin"], 15)
        self.assertEqual(saved["ocr"]["mode"], "custom")
        self.assertEqual(saved["ocr"]["scheme"], "https")
        self.assertEqual(saved["ocr"]["host"], "ocr.internal.example")
        self.assertEqual(saved["ocr"]["port"], 8443)
        self.assertFalse(saved["ocr"]["autoIndex"])
        self.assertEqual(saved["voice"]["mode"], "custom")
        self.assertEqual(saved["voice"]["scheme"], "https")
        self.assertEqual(saved["voice"]["host"], "voice.internal.example")
        self.assertEqual(saved["voice"]["port"], 9443)

        self.vm.lock()
        unlocked = self.vm.unlock("AuditPass42")
        self.assertEqual(unlocked["config"]["theme"], "dark")
        self.assertEqual(unlocked["config"]["ocr"]["scheme"], "https")
        self.assertEqual(unlocked["config"]["voice"]["scheme"], "https")
        self.assertEqual(unlocked["config"]["voice"]["port"], 9443)

    def test_d02_external_doc_allowlist_staging_wipe_and_asset_bytes(self) -> None:
        self.assertIn("RunNote_doc_", STALE_TEMP_PREFIXES)
        self.assertIn(".rtf", SAFE_EXTERNAL_DOC_EXTS)

        raw_docx = build_docx_bytes("# 安全外部打开\n\n正文")
        aid, saved_mime = self.vm.save_asset_bytes(raw_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.assertEqual(self.vm.get_asset_bytes(aid)[0], raw_docx)
        self.assertEqual(saved_mime, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

        for dangerous in ("payload.exe", "evil.bat", "run.cmd", "s.ps1", "bad.lnk", "go.command", "App.app", "sneaky.exe. "):
            res = self.api.office_open_external(aid, dangerous)
            self.assertFalse(res["ok"], f"Should reject {dangerous}")
            self.assertEqual(res["code"], "INVALID_ARGUMENT")
            self.assertEqual(res["error"], "不支持外部打开该格式")

        with (
            mock.patch("os.startfile", create=True),
            mock.patch("subprocess.Popen"),
        ):
            ok_open = self.api.office_open_external(aid, "季度报告.docx")
        self.assertTrue(ok_open["ok"], ok_open)
        staged_file = Path(ok_open["path"])
        self.assertTrue(staged_file.is_file())
        self.assertTrue(staged_file.parent.name.startswith(f"RunNote_doc_{os.getpid()}_"))

        # Locking vault wipes staged external document temp directory
        self.assertTrue(self.api.lock_vault()["ok"])
        self.assertFalse(staged_file.exists())
        self.assertFalse(staged_file.parent.exists())
        self.assertTrue(self.api.unlock_vault("AuditPass42")["ok"])

        # _pick_save_path appends missing extension from default_name
        fake_win = types.SimpleNamespace(create_file_dialog=lambda *_a, **_kw: str(self.root / "无后缀导出"))
        self.api.attach_window(fake_win)
        picked = self.api._pick_save_path("报表.xlsx", ("所有文件 (*.*)",))
        self.assertEqual(picked, str(self.root / "无后缀导出.xlsx"))

        # NFC filename normalization & *.rtf filter in office_pick_file
        nfd_rtf = self.root / unicodedata.normalize("NFD", "Cafe\u0301.rtf")
        nfd_rtf.write_bytes(b"{\\rtf1\\ansi Hello\\par}")
        seen_filters: list[tuple[str, ...]] = []

        def _fake_pick_open(ftypes):
            seen_filters.append(tuple(ftypes))
            return str(nfd_rtf)

        with mock.patch.object(self.api, "_pick_open_path", side_effect=_fake_pick_open):
            picked_doc = self.api.office_pick_file()
        self.assertTrue(picked_doc["ok"])
        self.assertIn("*.rtf", seen_filters[0][0])
        self.assertEqual(picked_doc["fileName"], "Café.rtf")

    def test_d03_win32_pid_is_alive_access_denied_and_invalid_param(self) -> None:
        if sys.platform == "win32":
            self.assertTrue(_pid_is_alive(os.getpid()))
            self.assertFalse(_pid_is_alive(0))
            fake_k32 = mock.MagicMock()
            fake_k32.OpenProcess.return_value = None
            with (
                mock.patch("runnote.app._get_win32_kernel32", return_value=fake_k32),
                mock.patch("ctypes.set_last_error"),
                mock.patch("ctypes.get_last_error", return_value=5),
            ):
                self.assertTrue(_pid_is_alive(4))
            with (
                mock.patch("runnote.app._get_win32_kernel32", return_value=fake_k32),
                mock.patch("ctypes.set_last_error"),
                mock.patch("ctypes.get_last_error", return_value=87),
            ):
                self.assertFalse(_pid_is_alive(99999999))

    def test_d04_office_truncation_encrypted_ole2_badzip_and_rtf_bin_macroman(self) -> None:
        # 1. Truncated XLSX (> MAX_SHEET_ROWS) sets editable=False & truncated=True
        big_rows = [[f"R{i}"] for i in range(MAX_SHEET_ROWS + 5)]
        xlsx_raw = build_xlsx_bytes([{"name": "Big", "rows": big_rows}])
        parsed_xlsx = parse_office_bytes(xlsx_raw, "big.xlsx", XLSX_MIME)
        self.assertFalse(parsed_xlsx["editable"])
        self.assertTrue(parsed_xlsx.get("truncated"))
        self.assertEqual(len(parsed_xlsx["sheets"][0]["rows"]), MAX_SHEET_ROWS)

        # 2. Truncated CSV (> MAX_SHEET_COLS) sets editable=False & truncated=True
        wide_csv = (",".join(f"C{c}" for c in range(MAX_SHEET_COLS + 8)) + "\n").encode("utf-8")
        parsed_csv = parse_delimited_bytes(wide_csv)
        self.assertFalse(parsed_csv["editable"])
        self.assertTrue(parsed_csv.get("truncated"))
        self.assertEqual(len(parsed_csv["sheets"][0]["rows"][0]), MAX_SHEET_COLS)

        # 3. Corrupted ZIP raises clean ValueError
        with self.assertRaises(ValueError):
            parse_office_bytes(b"PK\x03\x04CORRUPT_ZIP_PAYLOAD", "broken.docx", "")

        # 4. Encrypted MS-DOC (FIB flags & 0x0100) and Encrypted OOXML (EncryptedPackage)
        enc_fib = bytearray(128)
        struct.pack_into("<HH", enc_fib, 0x00, 0xA5EC, 0x00C1)
        struct.pack_into("<H", enc_fib, 0x0A, 0x0100)  # fEncrypted = 1
        enc_doc_ole = _build_ole2_single_stream("WordDocument", bytes(enc_fib))
        res_enc_doc = parse_office_bytes(enc_doc_ole, "机密.doc", "application/msword")
        self.assertFalse(res_enc_doc["editable"])
        self.assertTrue(res_enc_doc["externalOnly"])
        self.assertEqual(res_enc_doc["summary"], "加密文档")

        enc_ooxml_ole = _build_ole2_single_stream("EncryptedPackage", b"\xfe\xdc\xba\x98" * 32)
        res_enc_xlsx = parse_office_bytes(enc_ooxml_ole, "加密表.xlsx", XLSX_MIME)
        self.assertEqual(res_enc_xlsx["docKind"], "sheet")
        self.assertFalse(res_enc_xlsx["editable"])
        self.assertTrue(res_enc_xlsx["externalOnly"])
        self.assertEqual(res_enc_xlsx["summary"], "加密文档")

        # 5. RTF \binN skips raw binary braces `{}` and MacRoman (\mac) decodes cleanly
        rtf_bin_mac = b"{\\rtf1\\mac{\\pict\\bin6 }}}}}}}{\\b Caf\\'8e}\\par End}"
        parsed_rtf = parse_rtf_bytes(rtf_bin_mac)
        self.assertTrue(parsed_rtf["editable"])
        self.assertIn("Café", parsed_rtf["editableText"])
        self.assertIn("End", parsed_rtf["editableText"])
        self.assertEqual(parse_doc_legacy_bytes(rtf_bin_mac)["editableText"], parsed_rtf["editableText"])

    def test_d05_syncmeta_ocr_persistence_conflict_merge_orphan_age_and_search(self) -> None:
        note, _ = self.vm.create_note(
            {"type": "text", "title": "OCR 持久化", "content": {"html": "<p>v1</p>", "embeds": []}}
        )
        nid = note["id"]
        hash_before_ocr = compute_note_content_hash(self.vm.get_note(nid))

        # update_note_ocr_text writes syncMeta.ocrText into notes/<id>.rn without altering contentHash
        self.vm.update_note_ocr_text(nid, "发票号 INV_889900", append=True)
        disk_note = self.vm.get_note(nid)
        self.assertEqual(disk_note["syncMeta"]["ocrText"], "发票号 INV_889900")
        self.assertEqual(compute_note_content_hash(disk_note), hash_before_ocr)

        # Stale client save_note without syncMeta.ocrText preserves existing ocrText
        stale_client = dict(note)
        stale_client["content"] = {"html": "<p>v2</p>", "embeds": []}
        self.vm.save_note(stale_client)
        self.assertEqual(self.vm.get_note(nid)["syncMeta"]["ocrText"], "发票号 INV_889900")

        # Deleting index.enc and unlocking rebuilds ocrText from notes/<id>.rn syncMeta.ocrText
        self.vm.index_path.unlink()
        self.vm.lock()
        self.vm.unlock("AuditPass42")
        hits = self.vm.search_notes("INV_889900")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], nid)
        self.assertEqual(hits[0]["matchSource"], "ocr")

        # Sync conflict: fractional ISO timestamp wins AND preserves local OCR when inc has no OCR
        cur_local = self.vm.get_note(nid)
        cur_local["updatedAt"] = "2026-06-01T10:00:00Z"
        self.vm.save_note(cur_local)
        # Force exact updatedAt in note file for deterministic conflict comparison
        n_exact = self.vm.get_note(nid)
        n_exact["updatedAt"] = "2026-06-01T10:00:00Z"
        from runnote.crypto import KIND_NOTE, atomic_write_bytes, encrypt_json

        atomic_write_bytes(
            self.vm._note_path(nid),
            encrypt_json(n_exact, self.vm._require_unlocked(), kind=KIND_NOTE, file_id=nid),
        )

        inc_newer_frac = {
            "id": nid,
            "type": "text",
            "title": "远端微秒更新",
            "updatedAt": "2026-06-01T10:00:00.450Z",  # 450ms newer than ...:00Z (even though '.' < 'Z' in ASCII!)
            "content": {"html": "<p>remote fractional win</p>", "markdown": "remote fractional win", "embeds": []},
        }
        c_res = self.vm.apply_incoming_sync_note(
            inc_newer_frac,
            sender_id="peer_ios_1",
            sender_label="iPhone",
            sender_platform="ios",
            incoming_meta={"rev": 5, "baseHash": "deadbeef" * 8, "ocrText": ""},
        )
        self.assertEqual(c_res["action"], "conflict")
        self.assertEqual(self.vm.get_note(nid)["title"], "远端微秒更新")
        self.assertEqual(self.vm.get_note_ocr_text(nid), "发票号 INV_889900")

        # Local wins conflict (after local edit diverges from lastSyncedHash) -> synced_rev uses max(local_rev, inc_rev)
        local_diverged = self.vm.get_note(nid)
        local_diverged["content"] = {"html": "<p>local newer edit</p>", "markdown": "local newer edit", "embeds": []}
        self.vm.save_note(local_diverged)
        inc_older = {
            "id": nid,
            "type": "text",
            "title": "旧远端版本",
            "updatedAt": "2026-06-01T09:00:00Z",
            "content": {"html": "<p>older remote</p>", "markdown": "older remote", "embeds": []},
        }
        c_res2 = self.vm.apply_incoming_sync_note(
            inc_older,
            sender_id="peer_ios_1",
            sender_label="iPhone",
            sender_platform="ios",
            incoming_meta={"rev": 2, "baseHash": "11111111" * 8},
        )
        self.assertEqual(c_res2["action"], "conflict")
        peer_rec = self.vm.get_note(nid)["syncMeta"]["peers"]["peer_ios_1"]
        self.assertGreaterEqual(peer_rec["lastSyncedRev"], 7)

        # prune_orphan_assets(min_age_sec=300.0) protects fresh draft assets while 0.0 prunes immediately
        fresh_aid, _ = self.vm.save_asset_bytes(b"FRESH_UNSAVED_DRAFT_ASSET", "image/png")
        temp_n, _ = self.vm.create_note({"type": "text", "title": "temp"})
        self.vm.delete_note(temp_n["id"], permanent=True)  # triggers min_age_sec=300.0
        self.assertTrue((self.vm.assets_dir / f"{fresh_aid}.rna").is_file())
        self.assertEqual(self.vm.prune_orphan_assets(min_age_sec=300.0), 0)
        self.assertEqual(self.vm.prune_orphan_assets(min_age_sec=0.0), 1)
        self.assertFalse((self.vm.assets_dir / f"{fresh_aid}.rna").exists())

        # Long 3,600-char body does NOT starve docAttachments or voiceClips.summaryNote in 4,000-char searchText
        long_body = "正文填充" * 900  # 3600 chars
        rich_note = {
            "id": "n-search-cap",
            "type": "text",
            "title": "长文附件检索",
            "content": {
                "html": f"<p>{long_body}</p>",
                "markdown": long_body,
                "voiceClips": [{"id": "vc1", "summaryNote": "董事会决议核心纪要TOKEN"}],
                "docAttachments": [{"id": "d1", "fileName": "年度审计底稿_FINAL.xlsx"}],
            },
        }
        search_txt, _ = extract_search_and_excerpt(rich_note)
        self.assertIn("董事会决议核心纪要TOKEN", search_txt)
        self.assertIn("年度审计底稿_FINAL.xlsx", search_txt)

    def test_d06_https_ocr_voice_guardrail_and_ipv6_voice_client(self) -> None:
        # HTTP default MUST call ocr_client.ocr_ping(host, port) with strictly 2 positional args
        self.api.ocr_save_config("127.0.0.1:19988", 0, True, "custom")
        with mock.patch("runnote.ocr_client.ocr_ping", return_value={"ok": True, "latencyMs": 12, "statusText": "已连通 12ms"}) as m_http:
            r1 = self.api.ocr_ping()
            self.assertTrue(r1["ok"])
            m_http.assert_called_once_with("127.0.0.1", 19988)

        # HTTPS custom OCR passes ("https://<host>", port)
        self.api.ocr_save_config("https://ocr.sec.example:18443", 0, True, "custom")
        with mock.patch("runnote.ocr_client.ocr_ping", return_value={"ok": True, "latencyMs": 20, "statusText": "已连通 20ms"}) as m_https:
            r2 = self.api.ocr_ping()
            self.assertTrue(r2["ok"])
            m_https.assert_called_once_with("https://ocr.sec.example", 18443)

        # Default builtin voice is disabled; voice_use_cn_relay unlocks builtin_cn and save_config preserves it
        self.assertEqual(self.api.voice_ping(), {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"})
        cn_code = "".join(map(chr, (49, 48, 48, 49, 120, 120, 98, 111, 120)))
        v_cn = self.api.voice_use_cn_relay(cn_code)
        self.assertTrue(v_cn["ok"])
        self.assertEqual(v_cn["mode"], "builtin_cn")
        self.assertTrue(v_cn["configured"])
        self.assertEqual(v_cn["statusText"], "真·官方中继")
        kept_cn = self.vm.save_config({"voice": {"port": 18630}})["voice"]
        self.assertEqual(kept_cn["mode"], "builtin_cn")

        # VoiceClient bare IPv6 bracketing + session cache invalidation on voice_save_config
        vc6 = VoiceClient("::1", 18630, scheme="https")
        self.assertEqual(vc6.host, "::1")
        self.assertEqual(vc6.port, 18630)
        self.assertEqual(vc6.scheme, "https")

        _SESSION_CACHE[("dummy.local", 18630, "http")] = vc6
        self.assertTrue(len(_SESSION_CACHE) > 0)
        v_saved = self.api.voice_save_config("https://[::1]:19443", 0, "custom")
        self.assertTrue(v_saved["ok"])
        self.assertEqual(v_saved["scheme"], "https")
        self.assertEqual(v_saved["host"], "::1")
        self.assertEqual(v_saved["port"], 19443)
        self.assertEqual(len(_SESSION_CACHE), 0)
        clear_voice_session_cache()

    def test_d07_mac_window_main_thread_single_exec_mic_origin_and_clamp(self) -> None:
        calls = 0

        def _boom():
            nonlocal calls
            calls += 1
            raise RuntimeError("boom_once")

        fake_appkit = types.SimpleNamespace(NSThread=types.SimpleNamespace(isMainThread=lambda: True))
        fake_pyobjc = types.SimpleNamespace(AppHelper=mock.MagicMock())
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.dict(sys.modules, {"AppKit": fake_appkit, "PyObjCTools": fake_pyobjc}),
        ):
            with self.assertRaises(RuntimeError):
                call_on_main_thread(_boom)
        self.assertEqual(calls, 1, "fn() must NEVER execute a second time when raising on main thread")

        self.assertTrue(is_allowed_local_mic_origin("127.0.0.1", "http", 1))
        self.assertTrue(is_allowed_local_mic_origin("localhost", "http", 1))
        self.assertTrue(is_allowed_local_mic_origin("", "file", 1))
        self.assertFalse(is_allowed_local_mic_origin("127.0.0.1", "http", 0))  # Camera denied
        self.assertFalse(is_allowed_local_mic_origin("evil.example.com", "https", 1))

        fake_screen = types.SimpleNamespace(visibleFrame=lambda: ((0, 0), (1440, 860)))
        fake_screen_appkit = types.SimpleNamespace(NSScreen=types.SimpleNamespace(mainScreen=lambda: fake_screen))
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.dict(sys.modules, {"AppKit": fake_screen_appkit}),
        ):
            self.assertEqual(clamp_macos_window_size(1920, 1200), (1440, 860))

    def test_d08_qr_mime_sync_pdf_lan_and_tray_hooks(self) -> None:
        # 1. qr_codec: uppercase asset:// hex normalized .lower() & ;codecs=... stripped
        upper_aid = "AB" * 32
        ids = collect_note_asset_ids({"content": {"markdown": f"![录音图](asset://{upper_aid})"}})
        self.assertEqual(ids, [upper_aid.lower()])
        self.assertEqual(_MIME_TO_EXT.get("audio/webm;codecs=opus"), ".webm")
        self.assertEqual(_MIME_TO_EXT["audio/mp4; codecs=mp4a.40.2"], ".m4a")

        # 2. sync_engine: check_inbox skips when session active; set_device_label keeps builtin_cn; X_OK check
        fake_bin = self.root / ("synctool.exe" if sys.platform == "win32" else "synctool")
        fake_bin.write_bytes(b"MZ-fake")
        eng = SyncEngine(self.vm, bin_path=fake_bin)
        try:
            eng._sessions["s1"] = _SyncSession(session_id="s1", kind="pair_offer", mode="qr", state="waiting")
            with mock.patch.object(eng, "list_inbox") as m_list:
                chk = eng.check_inbox()
                self.assertEqual(chk, {"ok": True, "count": 0, "items": []})
                m_list.assert_not_called()
            eng._sessions.clear()

            cfg_dir = eng._ensure_hydrated()
            eng._write_sync_meta(cfg_dir, {"relayMode": "builtin", "deviceLabel": "旧名"})
            with mock.patch.object(eng, "_init_with_relay_uri") as m_no_init:
                lbl_res = eng.set_device_label("默认态主机名", broadcast=False)
                self.assertTrue(lbl_res["ok"])
                self.assertEqual(lbl_res["relayMode"], "builtin")
                self.assertEqual(lbl_res["deviceLabel"], "默认态主机名")
                m_no_init.assert_not_called()

            eng._write_sync_meta(cfg_dir, {"relayMode": "builtin_cn", "deviceLabel": "旧名"})
            with mock.patch.object(eng, "_init_with_relay_uri", return_value={"ok": True, "relayMode": "builtin_cn"}) as m_init:
                eng.set_device_label("新主机名", broadcast=False)
                self.assertEqual(m_init.call_args.kwargs["relay_mode"], "builtin_cn")
        finally:
            eng.close()

        non_exec_dir = self.root / "noexec_bin"
        non_exec_dir.mkdir()
        (non_exec_dir / "synctool").write_bytes(b"#!/bin/sh\n")
        with (
            mock.patch("os.access", return_value=False),
            mock.patch("os.chmod", side_effect=PermissionError("rofs")),
        ):
            self.assertIsNone(find_synctool_binary(plat="darwin", root_dir=non_exec_dir))

        # 3. pdf_tools: active_refs defers temp unlink until release
        pm = PdfSessionManager()
        spooled = self.root / "spooled_test.pdf"
        spooled.write_bytes(b"%PDF-1.4 test")
        pm._sessions["ps1"] = _PdfSession(
            session_id="ps1",
            file_name="t.pdf",
            page_count=1,
            page_sizes=[(595.0, 842.0)],
            file_path=spooled,
            owns_temp_file=True,
        )
        acquired = pm._acquire_session("ps1")
        pm.close_session("ps1")
        self.assertTrue(spooled.is_file(), "Must NOT unlink spooled PDF while active_refs > 0")
        pm._release_session(acquired)
        self.assertFalse(spooled.exists(), "Must unlink spooled PDF once active_refs drops to 0")

        # 4. lan_scan: Clash Fake-IP & CGNAT rejected in _score_interface
        self.assertEqual(_score_interface("198.18.0.1", 16, {"ifType": 6, "operStatus": 5}, "198.18.0.1"), -10000)
        self.assertEqual(_score_interface("100.64.1.2", 10, {"ifType": 6, "operStatus": 5}, "100.64.0.1"), -10000)
        self.assertGreater(_score_interface("192.168.1.20", 24, {"ifType": 6, "operStatus": 5}, "192.168.1.1"), 100)

        # 5. tray: WM_WTSSESSION_CHANGE & WM_POWERBROADCAST invoke on_session_lock
        ev_locked = threading.Event()
        tray = RunNoteTray(auto_start=False, on_session_lock=ev_locked.set)
        if sys.platform == "win32":
            self.assertEqual(tray._wndproc(0, WM_WTSSESSION_CHANGE, WTS_SESSION_LOCK, 0), 0)
            self.assertTrue(ev_locked.wait(timeout=1.0))
            ev_locked.clear()
            self.assertEqual(tray._wndproc(0, WM_POWERBROADCAST, PBT_APMSUSPEND, 0), 1)
            self.assertTrue(ev_locked.wait(timeout=1.0))


if __name__ == "__main__":
    unittest.main()
