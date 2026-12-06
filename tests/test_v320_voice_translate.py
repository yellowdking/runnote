"""Regression suite for RunNote v3.2.0 voice notes, timestamped annotations, ASR & translation."""

from __future__ import annotations

import base64
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from runnote.qr_codec import _EXT_TO_MIME, _MIME_TO_EXT, collect_note_asset_ids
from runnote.sync_room_bridge import sanitize_text_note_embeds_and_body
from runnote.vault import VaultManager
from runnote.vault_codec import (
    VALID_NOTE_TYPES,
    extract_search_and_excerpt,
    html_to_markdown,
    markdown_to_html,
)
from runnote.voice_client import (
    DEFAULT_VOICE_PORT,
    _unseal_builtin_voice_endpoint,
    build_vhp_hmac_headers,
    clear_voice_session_cache,
    compute_vhp_handshake_proof,
    derive_vhp_session_key,
    voice_ping,
    voice_transcribe_bytes,
    voice_translate_text,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class _MockVoiceHubHandler(BaseHTTPRequestHandler):
    sessions: dict[str, str] = {}

    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _send_json(self, status: int, obj: dict, extra_headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(length) if length > 0 else b""
        if self.path == "/v1/handshake":
            payload = json.loads(body.decode("utf-8"))
            ts = int(payload["ts"])
            c_nonce = payload["client_nonce"]
            c_name = payload["client"]
            expected = compute_vhp_handshake_proof(ts, c_nonce, c_name)
            if self.headers.get("X-VHP-Proof") != expected:
                self._send_json(401, {"error": "bad_proof"})
                return
            s_nonce = "aa11bb22cc33dd44ee55ff6677889900"
            ticket = f"tkt-{c_nonce[:8]}"
            self.__class__.sessions[ticket] = derive_vhp_session_key(c_nonce, s_nonce)
            self._send_json(
                200,
                {
                    "ticket": ticket,
                    "server_nonce": s_nonce,
                    "expires_in": 600,
                    "server_time": int(time.time()),
                },
            )
            return

        ticket = self.headers.get("X-VHP-Ticket") or ""
        skey = self.__class__.sessions.get(ticket)
        if not skey:
            self._send_json(401, {"error": "invalid_ticket"})
            return
        ts = int(self.headers.get("X-VHP-Timestamp") or "0")
        nonce = self.headers.get("X-VHP-Nonce") or ""
        expected_sig = build_vhp_hmac_headers(
            skey, "POST", self.path, body, ticket=ticket, timestamp=ts, nonce=nonce
        )["X-VHP-Signature"]
        if self.headers.get("X-VHP-Signature") != expected_sig:
            self._send_json(401, {"error": "bad_sig"})
            return

        if self.path.startswith("/v1/transcribe"):
            self._send_json(
                200,
                {
                    "ok": True,
                    "text": "会议讨论了四端语音笔记与时间点批注方案。",
                    "segments": [{"start": 0.0, "end": 4.2, "text": "会议讨论了四端语音笔记与时间点批注方案。"}],
                    "duration_sec": 4.2,
                },
            )
            return

        if self.path == "/v1/translate":
            req = json.loads(body.decode("utf-8"))
            tgt = req.get("target_lang", "en")
            self._send_json(
                200,
                {
                    "ok": True,
                    "text": f"[{tgt}] Translated: {req.get('text', '')}",
                    "source_lang": req.get("source_lang", "auto"),
                    "target_lang": tgt,
                },
            )
            return

        self._send_json(404, {"error": "not_found"})

    def do_GET(self) -> None:
        if self.path == "/v1/capabilities":
            ticket = self.headers.get("X-VHP-Ticket") or ""
            skey = self.__class__.sessions.get(ticket)
            if not skey:
                self._send_json(401, {"error": "invalid_ticket"})
                return
            ts = int(self.headers.get("X-VHP-Timestamp") or "0")
            nonce = self.headers.get("X-VHP-Nonce") or ""
            expected_get_sig = build_vhp_hmac_headers(
                skey, "GET", self.path, b"", ticket=ticket, timestamp=ts, nonce=nonce
            )["X-VHP-Signature"]
            if self.headers.get("X-VHP-Signature") != expected_get_sig:
                self._send_json(401, {"error": "bad_sig"})
                return
            self._send_json(
                200,
                {"ok": True, "asr_langs": ["zh"], "translate_langs": ["zh", "en", "ja", "ko"]},
            )
            return
        self._send_json(404, {"error": "not_found"})


class V320VoiceAndTranslateTests(unittest.TestCase):
    def test_sealed_builtin_voice_endpoint_and_zero_plaintext_ip_leak(self) -> None:
        host, port = _unseal_builtin_voice_endpoint()
        expected_host = ".".join(["43", "155", "231", "14"])
        self.assertEqual(host, expected_host)
        self.assertEqual(port, DEFAULT_VOICE_PORT)

        for folder in ("runnote", "web", "tests"):
            for path in (REPO_ROOT / folder).rglob("*"):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                if path.suffix.lower() not in {".py", ".js", ".css", ".html"}:
                    continue
                text = path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8", errors="ignore")
                self.assertNotIn(expected_host, text, f"Plaintext official IP leaked in {path}")

    def test_vhp_v1_ping_transcribe_and_four_lang_translate(self) -> None:
        from unittest import mock
        from runnote.api import RunNoteApi

        clear_voice_session_cache()

        # 1. Default mode="builtin" MUST be disabled (默认不通，测试也不通) with zero unsealing/network calls
        with mock.patch("runnote.voice_client._unseal_builtin_voice_endpoint") as m_unseal:
            self.assertEqual(voice_ping(mode="builtin"), {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"})
            self.assertEqual(voice_ping(), {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"})
            self.assertEqual(
                voice_transcribe_bytes(b"fake-m4a", mode="builtin"),
                {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"},
            )
            self.assertEqual(
                voice_translate_text("你好", target_lang="en", mode="builtin"),
                {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"},
            )
            m_unseal.assert_not_called()

        server = HTTPServer(("127.0.0.1", 0), _MockVoiceHubHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Direct 2-arg custom host ping works cleanly
            ping_direct = voice_ping("127.0.0.1", port)
            self.assertTrue(ping_direct["ok"], ping_direct)

            ping_res = voice_ping("127.0.0.1", port, mode="custom")
            self.assertTrue(ping_res["ok"], ping_res)
            self.assertIn("已连通", ping_res["statusText"])

            asr_res = voice_transcribe_bytes(
                b"fake-m4a-audio-bytes",
                host="127.0.0.1",
                port=port,
                mode="custom",
            )
            self.assertTrue(asr_res["ok"], asr_res)
            self.assertIn("时间点批注", asr_res["text"])
            self.assertEqual(asr_res["segments"][0]["endMs"], 4200)

            for lang in ("zh", "en", "ja", "ko"):
                tr_res = voice_translate_text(
                    "测试多语种互译",
                    target_lang=lang,
                    host="127.0.0.1",
                    port=port,
                    mode="custom",
                )
                self.assertTrue(tr_res["ok"], tr_res)
                self.assertTrue(tr_res["text"].startswith(f"[{lang}]"))

            # 2. RunNoteApi default disabled vs 7-tap passcode unlock ("builtin_cn")
            cn_code = "".join(map(chr, (49, 48, 48, 49, 120, 120, 98, 111, 120)))
            with tempfile.TemporaryDirectory() as tmp:
                vm = VaultManager(Path(tmp) / "vault")
                vm.init_vault("local", "")
                api = RunNoteApi(vm)
                try:
                    vcfg0 = api.voice_get_config()
                    self.assertEqual(vcfg0["mode"], "builtin")
                    self.assertFalse(vcfg0["configured"])
                    self.assertEqual(vcfg0["statusText"], "官方中继")

                    b64_audio = base64.b64encode(b"m4a-audio-data").decode("ascii")
                    aid, _ = vm.save_asset(f"data:audio/mp4;base64,{b64_audio}", "audio/mp4")
                    with mock.patch("runnote.voice_client._unseal_builtin_voice_endpoint") as m_api_unseal:
                        self.assertEqual(api.voice_ping(), {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"})
                        self.assertEqual(api.voice_ping("", 0, "builtin"), {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"})
                        self.assertEqual(api.voice_transcribe_asset(aid), {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"})
                        self.assertEqual(api.voice_translate("你好", "en"), {"ok": False, "code": "VOICE_DISABLED", "error": "连接失败"})
                        m_api_unseal.assert_not_called()

                    self.assertEqual(api.voice_use_cn_relay("wrong"), {"ok": False, "error": "口令错误"})
                    ok_cn = api.voice_use_cn_relay(cn_code)
                    self.assertTrue(ok_cn["ok"])
                    self.assertEqual(ok_cn["mode"], "builtin_cn")
                    self.assertTrue(ok_cn["configured"])
                    self.assertEqual(ok_cn["statusText"], "真·官方中继")

                    with mock.patch(
                        "runnote.voice_client._unseal_builtin_voice_endpoint",
                        return_value=("127.0.0.1", port),
                    ):
                        p_cn = api.voice_ping()
                        self.assertTrue(p_cn["ok"], p_cn)
                        tr_cn = api.voice_translate("你好世界", "en")
                        self.assertTrue(tr_cn["ok"], tr_cn)
                        asr_cn = api.voice_transcribe_asset(aid)
                        self.assertTrue(asr_cn["ok"], asr_cn)
                finally:
                    api.shutdown()

            voice_js = (REPO_ROOT / "web" / "js" / "editors" / "voice-editor.js").read_text(encoding="utf-8")
            self.assertIn(">官方默认</button>", voice_js)
            self.assertIn("api.voice_use_cn_relay(", voice_js)
            self.assertIn("openCnRelayPasscodePrompt", voice_js)
        finally:
            server.shutdown()
            server.server_close()

    def test_voice_note_and_inline_voice_clip_codecs_and_vault(self) -> None:
        self.assertIn("voice", VALID_NOTE_TYPES)
        self.assertEqual(_MIME_TO_EXT["audio/mp4"], ".m4a")
        self.assertEqual(_EXT_TO_MIME[".m4a"], "audio/mp4")

        md = "纪要开头\n\n![语音](voice://vc-meet01)\n\n结论总结"
        html = markdown_to_html(md)
        self.assertIn('class="rn-voice-block"', html)
        self.assertIn('data-voice-id="vc-meet01"', html)
        self.assertEqual(html_to_markdown(html), md)

        clip_aid = "b" * 64
        text_content = {
            "html": html,
            "markdown": md,
            "embeds": [],
            "voiceClips": [
                {
                    "id": "vc-meet01",
                    "title": "上午例会",
                    "segments": [{"assetId": clip_aid, "mime": "audio/mp4", "durationMs": 600000}],
                    "durationMs": 600000,
                    "transcript": "确认下周上线计划",
                    "annotations": [{"id": "ann-1", "timestampMs": 15000, "text": "里程碑节点"}],
                }
            ],
        }
        sanitized = sanitize_text_note_embeds_and_body(text_content, markdown_to_html)
        self.assertEqual(len(sanitized["voiceClips"]), 1)
        self.assertIn(clip_aid, collect_note_asset_ids({"type": "text", "content": sanitized}))

        search_txt, _ = extract_search_and_excerpt({"type": "text", "content": sanitized})
        self.assertIn("确认下周上线计划", search_txt)
        self.assertIn("里程碑节点", search_txt)

        with tempfile.TemporaryDirectory() as tmp:
            v = VaultManager(Path(tmp))
            v.init_vault("local", "")
            b64_audio = base64.b64encode(b"m4a-binary-chunk").decode("ascii")
            aid, _ = v.save_asset(f"data:audio/mp4;base64,{b64_audio}", "audio/mp4")
            vnote, _ = v.create_note({"type": "voice", "title": "整场产品评审录音"})
            vnote["content"] = {
                "segments": [{"assetId": aid, "mime": "audio/mp4", "durationMs": 1200000}],
                "durationMs": 1200000,
                "transcript": "评审通过全部交互细节",
                "transcriptSegments": [{"startMs": 0, "endMs": 3200, "text": "评审通过全部交互细节"}],
                "translation": {"targetLang": "en", "text": "Review approved all interaction details."},
                "annotations": [{"id": "ann-9", "timestampMs": 85000, "text": "重点跟进项"}],
                "summaryNote": "全员一致同意",
            }
            v.save_note(vnote)
            hits = v.search_notes("重点跟进项")
            self.assertEqual(len(hits), 1)
            hit_id = hits[0].get("id") or hits[0].get("summary", {}).get("id")
            self.assertEqual(hit_id, vnote["id"])
            self.assertEqual(v.prune_orphan_assets(), 0)

            voice_cfg = v.save_voice_config("127.0.0.1", 18630, mode="custom")
            self.assertEqual(voice_cfg["mode"], "custom")
            self.assertEqual(voice_cfg["port"], 18630)

    def test_module_size_caps_respected(self) -> None:
        for py_file in (REPO_ROOT / "runnote").glob("*.py"):
            size = len(py_file.read_bytes().replace(b"\r\n", b"\n"))
            self.assertLess(size, 68_000, f"{py_file.name} exceeded 68,000B: {size}")
        for js_file in list((REPO_ROOT / "web" / "js").glob("*.js")) + [
            REPO_ROOT / "web" / "js" / "editors" / "voice-editor.js"
        ]:
            size = len(js_file.read_bytes().replace(b"\r\n", b"\n"))
            self.assertLess(size, 66_500, f"{js_file.name} exceeded 66,500B: {size}")


if __name__ == "__main__":
    unittest.main()
