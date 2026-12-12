"""Regression suite for RunNote Desktop v4.4.0 pure on-device OCR & Voice/Translation architecture."""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import math
import socket
import struct
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.request
import wave
from pathlib import Path
from unittest import mock

import pypdfium2 as pdfium

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import RunNoteApi
from runnote.crypto import KIND_CONFIG, atomic_write_bytes, decrypt_json, encrypt_json
from runnote.domains import offline_ai
from runnote.domains.relay_gate import RelayGate
from runnote.ocr_client import OcrClient, make_tiny_png, recognize_pdf_zones
from runnote.sync_engine import SyncEngine
from runnote.vault import VaultManager
from runnote.voice_client import SUPPORTED_TRANSLATE_LANGS, VoiceClient

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}

EXPECTED_IOS_VENDORED_SHA256: dict[str, str] = {
    "web/styles/tokens.css": "73290488460499FEABB361829D066C7000217310FC4E12934F3835027A5C5A05",
    "web/styles/editors.css": "B751C3B7C7BA9ABF137A1D313AFB6F745612A24BA3BBEF87E26439A55167B9CC",
    "web/js/icons.js": "FD66F14C81A3A7666D3E6B008AF7D1AFD1F474EDE07F0ED4135C187718E18087",
    "web/js/editors/sketch-editor.js": "650175874C9D33BB70B3618948DCCF58034E39E7FE4F9E531C29E0B528802BAA",
    "web/js/editors/mindmap-editor.js": "BC4A09B65DB153A33649C3C6DDBA37F8D3D69214CB73A9284C731D84811ED44B",
    "web/js/editors/topology-editor.js": "F3F5C5C6112EAFC2EDF1577F09EFEF1AD95735EF0E579ABA5AD9F8C1FDD8E7E9",
}


def _make_wav_bytes(sample_rate: int = 16000, duration_sec: float = 0.3) -> bytes:
    n_frames = max(1, int(round(sample_rate * duration_sec)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            val = math.sin(2.0 * math.pi * 440.0 * (i / sample_rate)) * 0.3
            frames.extend(struct.pack("<h", int(round(val * 32767))))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


class TestV440PureLocalAi(unittest.TestCase):
    def tearDown(self) -> None:
        offline_ai._ocr_provider_override = None
        offline_ai._asr_provider_override = None
        offline_ai._mt_factory_override = None
        offline_ai.unload_offline_models()

    def test_01_zero_remote_ocr_or_voice_endpoints_in_runnote_and_web(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")

        forbidden_tokens = (
            ".".join(("43", "155", "231", "14")),
            "18620",
            "18630",
            "OHP-v1",
            "VHP-v1",
            "voice-hub",
            "ocr-hub",
            "3ad98c232d070dc6f1166478614fb609d2ddd4",
            "0b72e6ea33ea15bb691cb4e1f9a071108fac6b",
            "set-voice-relay-box",
            "set-ocr-relay-box",
            "set-ocr-host",
            "renderVoiceSettingGroupHtml",
            "bindVoiceSettingsControls",
        )
        for folder in ("runnote", "web"):
            for fp in sorted((REPO_ROOT / folder).rglob("*")):
                if not fp.is_file() or "__pycache__" in fp.parts:
                    continue
                if fp.suffix.lower() not in {".py", ".js", ".html", ".css"}:
                    continue
                text = fp.read_text(encoding="utf-8", errors="replace")
                for tok in forbidden_tokens:
                    self.assertNotIn(tok, text, f"Forbidden remote OCR/Voice token {tok!r} found in {fp}")

    def test_02_legacy_config_enc_builtin_and_custom_upgrade_to_offline(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data_dir = Path(tmp) / "RunNoteConfig"
            vm = VaultManager(data_dir, kdf_params=FAST_KDF)
            vm.init_vault("password", "UpgradePass440")

            # Case A: legacy "builtin" config with autoIndex=True
            dek = vm._require_unlocked()
            legacy_builtin = {
                "theme": "dark",
                "ocr": {"mode": "builtin", "scheme": "http", "host": "", "port": 9999, "autoIndex": True},
                "voice": {"mode": "builtin", "scheme": "http", "host": "", "port": 9998},
            }
            atomic_write_bytes(vm.config_path, encrypt_json(legacy_builtin, dek, kind=KIND_CONFIG, file_id="config"))
            vm.lock()

            unl_a = vm.unlock("UpgradePass440")
            self.assertEqual(unl_a["config"]["ocr"], {"mode": "offline", "autoIndex": True, "configured": True, "statusText": "已就绪"})
            self.assertEqual(unl_a["config"]["voice"], {"mode": "offline", "configured": True, "statusText": "已就绪"})

            # Verify migrated config.enc on disk is normalized without legacy host/port keys
            disk_cfg_a = decrypt_json(vm.config_path.read_bytes(), vm._require_unlocked(), expected_kind=KIND_CONFIG, file_id="config")
            self.assertEqual(disk_cfg_a["ocr"], {"mode": "offline", "autoIndex": True})
            self.assertEqual(disk_cfg_a["voice"], {"mode": "offline"})

            # Case B: legacy "custom" config with autoIndex=False
            legacy_custom = {
                "theme": "light",
                "ocr": {
                    "mode": "custom",
                    "scheme": "https",
                    "host": "ocr.legacy.example",
                    "port": 8443,
                    "endpoint": "https://ocr.legacy.example:8443/v1/ocr",
                    "apiKey": "old-secret",
                    "autoIndex": False,
                },
                "voice": {
                    "mode": "custom",
                    "scheme": "https",
                    "host": "voice.legacy.example",
                    "port": 9443,
                },
            }
            atomic_write_bytes(
                vm.config_path,
                encrypt_json(legacy_custom, vm._require_unlocked(), kind=KIND_CONFIG, file_id="config"),
            )
            vm.lock()

            unl_b = vm.unlock("UpgradePass440")
            self.assertEqual(unl_b["config"]["ocr"], {"mode": "offline", "autoIndex": False, "configured": True, "statusText": "已就绪"})
            self.assertEqual(unl_b["config"]["voice"], {"mode": "offline", "configured": True, "statusText": "已就绪"})

            disk_cfg_b = decrypt_json(vm.config_path.read_bytes(), vm._require_unlocked(), expected_kind=KIND_CONFIG, file_id="config")
            self.assertEqual(disk_cfg_b["ocr"], {"mode": "offline", "autoIndex": False})
            self.assertEqual(disk_cfg_b["voice"], {"mode": "offline"})

    def test_03_out_of_the_box_pure_local_ocr_pdf_voice_translate_and_intact_sync_relay(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            base = Path(tmp)
            vm = VaultManager(base / "FreshVault", kdf_params=FAST_KDF)
            vm.init_vault("local", "")
            fake_sync_bin = base / ("synctool.exe" if sys.platform == "win32" else "synctool")
            fake_sync_bin.write_bytes(b"MZ-fake-synctool")
            sync_engine = SyncEngine(vm, bin_path=fake_sync_bin)
            api = RunNoteApi(vm)
            api._sync_engine = sync_engine

            try:
                # 1. Zero configuration required on brand-new vault
                self.assertEqual(
                    api.ocr_get_config(),
                    {"ok": True, "mode": "offline", "autoIndex": True, "configured": True, "statusText": "已就绪"},
                )
                self.assertEqual(
                    api.voice_get_config(),
                    {"ok": True, "mode": "offline", "configured": True, "statusText": "已就绪"},
                )

                offline_ai._ocr_provider_override = lambda _raw, _mime: {
                    "ok": True,
                    "text": "开箱即用本地识图TOKEN",
                    "lines": [{"text": "开箱即用本地识图TOKEN"}],
                    "boxes": [{"text": "开箱即用本地识图TOKEN", "x": 0.1, "y": 0.1, "w": 0.5, "h": 0.1}],
                    "elapsedMs": 2,
                }
                offline_ai._asr_provider_override = lambda _s, _sr: (
                    "开箱即用本地转写TOKEN",
                    [{"start": 0.0, "end": 0.3, "text": "开箱即用本地转写TOKEN"}],
                )
                offline_ai._mt_factory_override = lambda _d: (
                    types.SimpleNamespace(
                        translate_batch=lambda b, target_prefix=None, **_k: [
                            types.SimpleNamespace(hypotheses=[[target_prefix[0][0], "tok_ok", "</s>"]]) for _ in b
                        ]
                    ),
                    types.SimpleNamespace(
                        encode=lambda _c, add_special_tokens=False: types.SimpleNamespace(tokens=["tok_in"]),
                        token_to_id=lambda t: 1 if t == "tok_ok" else None,
                        decode=lambda ids, skip_special_tokens=True: "Local_Translation_OK",
                    ),
                )

                def _forbid_outbound_socket(*_a, **_kw):
                    raise AssertionError("No outbound network call allowed for OCR/Voice/Translation!")

                note = api.create_note({"type": "text", "title": "v4.4 纯本地测试", "content": {"html": "<p>正文</p>", "embeds": []}})["note"]
                nid = note["id"]
                png_bytes = make_tiny_png(16, 16)
                png_url = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
                wav_bytes = _make_wav_bytes()
                wav_url = "data:audio/wav;base64," + base64.b64encode(wav_bytes).decode("ascii")

                pdf_doc = pdfium.PdfDocument.new()
                pdf_doc.new_page(300, 400)
                pdf_buf = io.BytesIO()
                pdf_doc.save(pdf_buf)
                pdf_doc.close()
                pdf_bytes = pdf_buf.getvalue()
                pdf_url = "data:application/pdf;base64," + base64.b64encode(pdf_bytes).decode("ascii")

                with (
                    mock.patch.object(socket, "create_connection", side_effect=_forbid_outbound_socket),
                    mock.patch.object(http.client.HTTPConnection, "request", side_effect=_forbid_outbound_socket),
                    mock.patch.object(http.client.HTTPSConnection, "request", side_effect=_forbid_outbound_socket),
                    mock.patch.object(urllib.request, "urlopen", side_effect=_forbid_outbound_socket),
                ):
                    # Direct client & API OCR
                    self.assertEqual(OcrClient().ping()["statusText"], "已就绪")
                    self.assertEqual(api.ocr_ping()["statusText"], "已就绪")
                    saved_img = api.save_asset(png_url, "image/png", nid)
                    self.assertTrue(saved_img["ok"])
                    api._auto_ocr_queue.join()
                    self.assertEqual(len(api.search_notes("开箱即用本地识图TOKEN")["results"]), 1)

                    # PDF multi-zone OCR (both direct helper & RunNoteApi session)
                    z_direct = recognize_pdf_zones(pdf_bytes, pages="1", z_main=(0.05, 0.1, 0.9, 0.8), z_header=(0.05, 0.02, 0.9, 0.06))
                    self.assertTrue(z_direct["ok"], z_direct)
                    self.assertIn("开箱即用本地识图TOKEN", z_direct["text"])

                    opened_pdf = api.pdf_open_data_url(pdf_url, "local.pdf")
                    self.assertTrue(opened_pdf["ok"])
                    z_api = api.pdf_recognize_zones(opened_pdf["sessionId"], {"main": {"x": 0.05, "y": 0.1, "w": 0.9, "h": 0.8}, "pages": "1"})
                    self.assertTrue(z_api["ok"], z_api)
                    self.assertEqual(z_api["main"]["text"], "开箱即用本地识图TOKEN")
                    api.pdf_close_session(opened_pdf["sessionId"])

                    # Direct client & API Voice ASR + 4-language translation
                    self.assertEqual(VoiceClient().ping()["statusText"], "已就绪")
                    self.assertEqual(api.voice_ping()["statusText"], "已就绪")
                    asr_res = api.voice_transcribe_segment(wav_url, note_id=nid, offset_ms=500, lang="zh")
                    self.assertTrue(asr_res["ok"], asr_res)
                    self.assertEqual(asr_res["text"], "开箱即用本地转写TOKEN")
                    self.assertEqual(asr_res["segments"][0]["startMs"], 500)

                    for tgt in SUPPORTED_TRANSLATE_LANGS:
                        src_txt = "Hello world" if tgt != "en" else "你好世界"
                        tr_res = api.voice_translate_text(src_txt, tgt, "auto")
                        self.assertTrue(tr_res["ok"], tr_res)
                        self.assertEqual(tr_res["targetLang"], tgt)
                        self.assertTrue(tr_res["text"])

                # 2. Multi-Device Sync still enforces default-blocked official relay + 7-tap passcode unlock!
                st0 = api.sync_get_status()
                self.assertEqual(st0["relayMode"], "builtin")
                self.assertEqual(st0["statusText"], "未配置中继")
                self.assertEqual(api.sync_ping(), {"ok": False, "code": "RELAY_DISABLED", "error": "连接失败"})

                cn_passcode = "".join(map(chr, (49, 48, 48, 49, 120, 120, 98, 111, 120)))
                self.assertEqual(RelayGate.verify_seven_tap_passcode("wrong"), (False, "口令错误"))
                self.assertEqual(RelayGate.verify_seven_tap_passcode(cn_passcode), (True, "builtin_cn"))

                def _fake_synctool(cmd, *, input=None, env=None, **_kwargs):
                    del input
                    cfg_dir = Path(env["SYNCTOOL_CONFIG"])
                    lbl = cmd[cmd.index("--label") + 1] if "--label" in cmd else "润记"
                    ep = "https://cn.relay.invalid:36125"
                    (cfg_dir / "keystore.json").write_text(
                        json.dumps(
                            {
                                "version": 1,
                                "master_seed_b64u": "SEED_OK",
                                "local_label": lbl,
                                "relays": {"r1": {"relay_id": "r1", "endpoint": ep, "is_default": True}},
                                "devices": {},
                            }
                        ),
                        encoding="utf-8",
                    )
                    out = json.dumps({"type": "result", "data": {"device_id": "d" * 32, "label": lbl, "endpoint": ep, "rtt_ms": 66}})
                    return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

                with mock.patch("runnote.sync_engine.subprocess.run", side_effect=_fake_synctool):
                    self.assertFalse(api.sync_use_cn_relay("wrong", "桌面端")["ok"])
                    ok_sync_cn = api.sync_use_cn_relay(cn_passcode, "桌面端")
                    self.assertTrue(ok_sync_cn["ok"], ok_sync_cn)
                    self.assertEqual(ok_sync_cn["relayMode"], "builtin_cn")
                    self.assertEqual(ok_sync_cn["status"]["statusText"], "官方默认中继")
            finally:
                api.shutdown()
                sync_engine.close()

    def test_04_frontend_minimalist_settings_caps_lf_and_vendored_hashes(self) -> None:
        modals_js = (REPO_ROOT / "web" / "js" / "modals.js").read_text(encoding="utf-8")
        ocr_settings_js = (REPO_ROOT / "web" / "js" / "ocr_settings.js").read_text(encoding="utf-8")
        voice_editor_js = (REPO_ROOT / "web" / "js" / "editors" / "voice-editor.js").read_text(encoding="utf-8")
        sync_modal_js = (REPO_ROOT / "web" / "js" / "sync_modal.js").read_text(encoding="utf-8")

        # Settings modal has 图片识别 -> 自动索引图片文字 ONLY, zero 语音与翻译 relay section, and intact 同步与备份
        self.assertIn("<span>图片识别</span>", ocr_settings_js)
        self.assertIn("<span>自动索引图片文字</span>", ocr_settings_js)
        self.assertIn('id="set-ocr-auto"', ocr_settings_js)
        self.assertNotIn("btn-set-ocr-ping", ocr_settings_js)
        self.assertNotIn("OCR_DEPLOY_CMD", ocr_settings_js)
        self.assertNotIn("语音与翻译", modals_js)
        self.assertNotIn("语音与翻译", voice_editor_js)
        self.assertIn('id="set-sync-relay-box"', modals_js)
        relay_card_js = (REPO_ROOT / "web" / "js" / "core" / "relay-card.js").read_text(encoding="utf-8")
        self.assertIn("sync_use_cn_relay", relay_card_js)
        self.assertIn("wireRelayConfigCard", ocr_settings_js)
        self.assertIn("wireRelayConfigCard", sync_modal_js)

        # 6 iOS-vendored files untouched
        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            actual = hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest().upper()
            self.assertEqual(actual, expected_sha, f"Modified vendored file {rel_path}")

        # Architectural size/line caps & pure LF line endings
        self.assertLess(len((REPO_ROOT / "runnote" / "api.py").read_text(encoding="utf-8").splitlines()), 300)
        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes()
            self.assertNotIn(b"\r", raw, df.name)
            self.assertLess(len(raw.decode("utf-8").splitlines()), 500, df.name)
        for py_f in sorted((REPO_ROOT / "runnote").glob("*.py")):
            raw = py_f.read_bytes()
            self.assertNotIn(b"\r", raw, py_f.name)
            self.assertLess(len(raw), 68_000, py_f.name)
        for js_name in ("app.js", "bridge.js", "modals.js", "ocr_settings.js", "sync_modal.js"):
            raw = (REPO_ROOT / "web" / "js" / js_name).read_bytes()
            self.assertNotIn(b"\r", raw, js_name)
            self.assertLess(len(raw), 66_500, js_name)


if __name__ == "__main__":
    unittest.main()
