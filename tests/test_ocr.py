"""Unit and optional live integration tests for `OHP-v1` zero-key `runnote/ocr_client.py`."""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
import json
import os
import secrets
import struct
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pathlib import Path

from runnote.ocr_client import (
    DEFAULT_OCR_PORT,
    MAX_OCR_UPLOAD_BYTES,
    OCR_DEPLOY_CMD,
    OHP_PROTOCOL_KEY,
    OHP_VERSION,
    _map_http_error,
    _unseal_builtin_ocr_endpoint,
    build_hmac_headers,
    clear_session_cache,
    compute_handshake_proof,
    decode_data_url,
    derive_session_key,
    has_builtin_ocr,
    is_builtin_ocr_host,
    is_long_screenshot_bytes,
    make_tiny_png,
    ocr_ping,
    ocr_recognize_bytes,
    ocr_recognize_data_url,
    parse_image_dimensions,
    parse_ocr_endpoint,
    redact_builtin_ocr,
)


class _MockOhpOcrHandler(BaseHTTPRequestHandler):
    server_secret = b"mock-ephemeral-server-secret-32b"
    simulated_clock_offset = 0
    handshake_count = 0
    ocr_count = 0
    rate_limit_remaining = 0
    rate_limit_retry_after: str | None = None

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    @classmethod
    def _now(cls) -> int:
        return int(time.time()) + cls.simulated_clock_offset

    @classmethod
    def _sign_ticket(cls, exp: int, client_nonce: str, server_nonce: str, client_ip: str) -> str:
        payload = f"v1.{exp}.{client_nonce}.{server_nonce}"
        mac = hmac.new(cls.server_secret, f"{payload}|{client_ip}".encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{mac}"

    def _verify_stage2(self, body: bytes) -> bool:
        ticket = self.headers.get("X-OCR-Ticket", "")
        ts_raw = self.headers.get("X-OCR-Timestamp", "")
        nonce = self.headers.get("X-OCR-Nonce", "")
        sig = self.headers.get("X-OCR-Signature", "")
        if not (ticket and ts_raw and nonce and sig):
            return False

        parts = ticket.split(".")
        if len(parts) != 5 or parts[0] != "v1":
            return False
        _, exp_s, client_nonce, server_nonce, mac = parts
        exp = int(exp_s)
        if self._now() > exp:
            return False

        expected_ticket = self._sign_ticket(exp, client_nonce, server_nonce, self.client_address[0])
        if not hmac.compare_digest(expected_ticket, ticket):
            return False

        ts = int(ts_raw)
        if abs(self._now() - ts) > 300:
            return False

        session_key = derive_session_key(client_nonce, server_nonce)
        canonical = f"{ts}\n{nonce}\n{self.command.upper()}\n{self.path}\n{hashlib.sha256(body).hexdigest()}"
        expected_sig = hmac.new(
            session_key.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected_sig, sig)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/v1/models":
            if not self._verify_stage2(b""):
                self.send_response(401)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps({"object": "list", "data": [{"id": "fast", "name": "fast", "loaded": True}]}).encode()
            )
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length > 0 else b""

        if self.path == "/v1/handshake":
            type(self).handshake_count += 1
            proof = self.headers.get("X-OCR-Proof", "")
            req_json = json.loads(body.decode("utf-8"))
            c_nonce = req_json["client_nonce"]
            ts = int(req_json["ts"])
            c_name = req_json.get("client", "ocr-hub-sdk/1")
            expected_proof = compute_handshake_proof(ts, c_nonce, c_name)
            if not hmac.compare_digest(expected_proof, proof):
                self.send_response(401)
                self.end_headers()
                return

            srv_now = self._now()
            if abs(srv_now - ts) > 300:
                self.send_response(409)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"detail": "时钟偏差", "server_time": srv_now}).encode())
                return

            s_nonce = secrets.token_hex(16)
            exp = srv_now + 600
            ticket = self._sign_ticket(exp, c_nonce, s_nonce, self.client_address[0])
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "protocol": OHP_VERSION,
                        "ticket": ticket,
                        "server_nonce": s_nonce,
                        "server_time": srv_now,
                        "expires_in": 600,
                    }
                ).encode()
            )
            return

        if self.path.startswith("/v1/ocr"):
            if not self._verify_stage2(body):
                self.send_response(401)
                self.end_headers()
                return
            if len(body) > 64 * 1024:
                self.send_response(413)
                self.end_headers()
                return
            if type(self).rate_limit_remaining > 0:
                type(self).rate_limit_remaining -= 1
                self.send_response(429)
                if type(self).rate_limit_retry_after is not None:
                    self.send_header("Retry-After", type(self).rate_limit_retry_after)
                self.end_headers()
                return
            type(self).ocr_count += 1
            if "format=json" in self.path:
                payload = {
                    "text": "免密识别成功\nOHP-v1 Ready",
                    "lines": [{"text": "免密识别成功", "score": 0.99, "box": [], "rect": [0, 0, 10, 10], "page": 1}],
                    "meta": {"model": "fast", "width": 8, "height": 8, "pages": 1, "elapsed_ms": 4.5},
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            elif "format=markdown" in self.path:
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write("| 指标 | 数值 |\n| --- | --- |\n| 吞吐 | 120 |\n".encode("utf-8"))
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write("免密识别成功\nOHP-v1 Ready\n".encode("utf-8"))
            return

        self.send_response(404)
        self.end_headers()


class TestOhpOcrClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockOhpOcrHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        clear_session_cache()
        _MockOhpOcrHandler.server_secret = b"mock-ephemeral-server-secret-32b"
        _MockOhpOcrHandler.simulated_clock_offset = 0
        _MockOhpOcrHandler.handshake_count = 0
        _MockOhpOcrHandler.ocr_count = 0
        _MockOhpOcrHandler.rate_limit_remaining = 0
        _MockOhpOcrHandler.rate_limit_retry_after = None

    def test_parse_ocr_endpoint_variants(self) -> None:
        # Blank host
        blank = parse_ocr_endpoint("", 18620)
        self.assertEqual(blank.host, "")
        self.assertEqual(blank.port, DEFAULT_OCR_PORT)
        self.assertEqual(blank.base_url, "")

        # Standard host + port
        ep1 = parse_ocr_endpoint("192.168.1.50", 18620)
        self.assertEqual(ep1, ("192.168.1.50", 18620, "http", "http://192.168.1.50:18620"))

        # Pasted ip:port overrides fallback port
        ep2 = parse_ocr_endpoint("10.0.0.8:28620", 18620)
        self.assertEqual(ep2.host, "10.0.0.8")
        self.assertEqual(ep2.port, 28620)
        self.assertEqual(ep2.base_url, "http://10.0.0.8:28620")

        # Legacy full URL / ocrhub:// migration compatibility
        ep3 = parse_ocr_endpoint("http://ocr.local:18620/v1/ocr/", 18620)
        self.assertEqual(ep3, ("ocr.local", 18620, "http", "http://ocr.local:18620"))

        ep4 = parse_ocr_endpoint("ocrhub://127.0.0.1:18620#k=legacy_ignored")
        self.assertEqual(ep4, ("127.0.0.1", 18620, "http", "http://127.0.0.1:18620"))

        # IPv6 bare and bracketed
        ep6 = parse_ocr_endpoint("::1", 18620)
        self.assertEqual(ep6, ("::1", 18620, "http", "http://[::1]:18620"))

        ep6b = parse_ocr_endpoint("[::1]:19000", 18620)
        self.assertEqual(ep6b, ("::1", 19000, "http", "http://[::1]:19000"))

        # Invalid inputs raise ValueError("服务地址无效")
        for bad_host, bad_port in (
            ("ftp://example.com", 18620),
            ("http://", 18620),
            ("bad host!", 18620),
            ("127.0.0.1", 70000),
            ("127.0.0.1", -5),
            ("127.0.0.1", "not_a_port"),
        ):
            with self.assertRaises(ValueError):
                parse_ocr_endpoint(bad_host, bad_port)  # type: ignore[arg-type]

    def test_ohp_v1_golden_vectors(self) -> None:
        self.assertEqual(len(OHP_PROTOCOL_KEY), 52)
        proof = compute_handshake_proof(1700000000, "00112233445566778899aabbccddeeff", "runnote/1.2")
        skey = derive_session_key("00112233445566778899aabbccddeeff", "ffeeddccbbaa99887766554433221100")
        hdrs = build_hmac_headers(
            skey,
            "POST",
            "/v1/ocr?format=text",
            b"hello-ocr",
            ticket="v1.1700000600.c.s.m",
            timestamp=1700000005,
            nonce="aabbccddeeff001122334455",
        )
        self.assertEqual(len(proof), 64)
        self.assertEqual(len(skey), 64)
        self.assertEqual(hdrs["X-OCR-Ticket"], "v1.1700000600.c.s.m")
        self.assertEqual(len(hdrs["X-OCR-Signature"]), 64)

    def test_ping_ticket_caching_clock_skew_and_server_restart_recovery(self) -> None:
        # Unconfigured
        r_empty = ocr_ping("", 18620)
        self.assertFalse(r_empty["ok"])
        self.assertEqual(r_empty["code"], "NOT_CONFIGURED")

        # Live handshake + ping
        r_ok = ocr_ping("127.0.0.1", self.port)
        self.assertTrue(r_ok["ok"])
        self.assertTrue(r_ok["statusText"].startswith("已连通 "))
        self.assertEqual(_MockOhpOcrHandler.handshake_count, 1)

        # Two consecutive OCR calls reuse the cached 10-minute ticket (0 extra handshakes!)
        png = make_tiny_png(8, 8)
        r1 = ocr_recognize_bytes(png, host="127.0.0.1", port=self.port)
        r2 = ocr_recognize_bytes(png, host="127.0.0.1", port=self.port)
        self.assertTrue(r1["ok"])
        self.assertTrue(r2["ok"])
        self.assertEqual(r1["text"], "免密识别成功\nOHP-v1 Ready")
        self.assertEqual(_MockOhpOcrHandler.handshake_count, 1)
        self.assertEqual(_MockOhpOcrHandler.ocr_count, 2)

        # Simulate server container restart (new ephemeral server_secret) -> transparent 1-retry re-handshake!
        _MockOhpOcrHandler.server_secret = b"rotated-ephemeral-secret-on-boot"
        r3 = ocr_recognize_bytes(png, host="127.0.0.1", port=self.port)
        self.assertTrue(r3["ok"])
        self.assertEqual(_MockOhpOcrHandler.handshake_count, 2)

        # Simulate 15-minute client/server clock skew -> automatic HTTP 409 clock sync!
        clear_session_cache()
        _MockOhpOcrHandler.simulated_clock_offset = 900
        r_skew = ocr_recognize_bytes(png, host="127.0.0.1", port=self.port)
        self.assertTrue(r_skew["ok"])
        self.assertEqual(r_skew["text"], "免密识别成功\nOHP-v1 Ready")

    def test_data_url_json_format_and_error_codes(self) -> None:
        png = make_tiny_png(6, 6)
        data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        decoded, mime = decode_data_url(data_url)
        self.assertEqual(decoded, png)
        self.assertEqual(mime, "image/png")

        r_json = ocr_recognize_data_url(data_url, host="127.0.0.1", port=self.port, fmt="json")
        self.assertTrue(r_json["ok"])
        self.assertEqual(len(r_json["lines"]), 1)

        r_bad = ocr_recognize_data_url("data:image/png;base64,%%%bad%%%", host="127.0.0.1", port=self.port)
        self.assertFalse(r_bad["ok"])
        self.assertEqual(r_bad["code"], "INVALID_IMAGE")

        r_big = ocr_recognize_bytes(png + (b"\x00" * 70000), host="127.0.0.1", port=self.port)
        self.assertFalse(r_big["ok"])
        self.assertEqual(r_big["code"], "PAYLOAD_TOO_LARGE")

        r_down = ocr_ping("127.0.0.1", 1, timeout=1.0)
        self.assertFalse(r_down["ok"])
        self.assertIn(r_down["code"], ("CONNECTION_ERROR", "TIMEOUT"))

    def test_builtin_ocr_sealed_zero_plaintext_and_deploy_cmd(self) -> None:
        self.assertTrue(has_builtin_ocr())
        b_host, b_port = _unseal_builtin_ocr_endpoint()
        self.assertTrue(b_host)
        self.assertEqual(b_port, DEFAULT_OCR_PORT)
        self.assertTrue(is_builtin_ocr_host(b_host))
        self.assertTrue(is_builtin_ocr_host(f"http://{b_host}:{b_port}/v1/ocr"))
        self.assertFalse(is_builtin_ocr_host("127.0.0.1"))

        redacted = redact_builtin_ocr(f"connect failed: http://{b_host}:{b_port}/v1/models")
        self.assertNotIn(b_host, redacted)

        self.assertIn("bbplin/ocr-hub:latest", OCR_DEPLOY_CMD)
        self.assertIn("-v ocr-models:/opt/ocr-hub/models", OCR_DEPLOY_CMD)
        self.assertIn("curl http://127.0.0.1:18620/health", OCR_DEPLOY_CMD)

        for code in (400, 401, 403, 404, 413, 429, 500, 502):
            msg = _map_http_error(code)["error"]
            self.assertNotIn("OHP", msg)
            self.assertNotIn(b_host, msg)

        # Ensure official builtin OCR IP never appears in plaintext anywhere across repo code & tests
        repo_root = Path(__file__).resolve().parent.parent
        for folder in ("runnote", "web", "scripts", "tests"):
            base = repo_root / folder
            if not base.is_dir():
                continue
            for fpath in base.rglob("*"):
                if fpath.is_file() and fpath.suffix in (".py", ".js", ".html", ".css"):
                    src = fpath.read_text(encoding="utf-8", errors="ignore")
                    self.assertNotIn(b_host, src, f"Official OCR host leaked in {fpath}")

    def test_builtin_mode_routing_and_optional_live_ping(self) -> None:
        from unittest import mock
        from runnote.ocr_client import ocr_capabilities, ocr_recognize_zones_bytes

        b_host, _ = _unseal_builtin_ocr_endpoint()

        # Default mode="builtin" MUST be disabled (默认不通，测试也不通) with zero unseal/network calls
        with mock.patch("runnote.ocr_client._unseal_builtin_ocr_endpoint") as m_unseal:
            p_dis = ocr_ping(mode="builtin", timeout=5.0)
            self.assertEqual(p_dis, {"ok": False, "code": "OCR_DISABLED", "error": "连接失败"})
            r_dis = ocr_recognize_bytes(make_tiny_png(8, 8), mode="builtin", timeout=5.0)
            self.assertEqual(r_dis, {"ok": False, "code": "OCR_DISABLED", "error": "连接失败"})
            z_dis = ocr_recognize_zones_bytes(b"%PDF-1.4", mode="builtin", timeout=5.0)
            self.assertEqual(z_dis, {"ok": False, "code": "OCR_DISABLED", "error": "连接失败"})
            self.assertEqual(ocr_capabilities(mode="builtin", timeout=5.0), set())
            m_unseal.assert_not_called()
        self.assertEqual(_MockOhpOcrHandler.handshake_count, 0)

        # Unlocked mode="builtin_cn" unseals and connects cleanly
        with mock.patch(
            "runnote.ocr_client._unseal_builtin_ocr_endpoint",
            return_value=("127.0.0.1", self.port),
        ):
            ping_res = ocr_ping(mode="builtin_cn", timeout=5.0)
            self.assertTrue(ping_res.get("ok"), f"Mocked builtin_cn OCR ping failed: {ping_res}")
            self.assertGreaterEqual(int(ping_res.get("latencyMs", 0)), 1)
            self.assertTrue(str(ping_res.get("statusText", "")).startswith("已连通 "))

            rec_res = ocr_recognize_bytes(make_tiny_png(8, 8), mode="builtin_cn", timeout=5.0)
            self.assertTrue(rec_res.get("ok"), f"Mocked builtin_cn OCR recognize failed: {rec_res}")
            self.assertIn("免密识别成功", rec_res["text"])

        if os.environ.get("RUNNOTE_LIVE_OCR", "").strip() == "1":
            live_res = ocr_ping(mode="builtin_cn", timeout=10.0)
            self.assertTrue(live_res.get("ok"), f"Live builtin_cn OCR ping failed: {live_res}")
            self.assertNotIn(b_host, json.dumps(live_res, ensure_ascii=False))

    def test_optional_live_vps_if_env_set(self) -> None:
        live_host = os.environ.get("RUNNOTE_LIVE_OCR_HOST", "").strip()
        live_port = os.environ.get("RUNNOTE_LIVE_OCR_PORT", "18620").strip()
        if not live_host:
            return
        ping_res = ocr_ping(live_host, live_port, timeout=10.0)
        self.assertTrue(ping_res["ok"], f"Live ping failed: {ping_res}")
        rec_res = ocr_recognize_bytes(make_tiny_png(16, 16), host=live_host, port=live_port, timeout=20.0)
        self.assertTrue(rec_res["ok"], f"Live recognize failed: {rec_res}")

    def test_v141_markdown_timeout_15mib_429_retry_long_screenshot_and_serial_queue(self) -> None:
        from unittest import mock

        from runnote.api import RunNoteApi
        from runnote.vault import VaultManager

        # 1. Default 90.0s timeout on ocr_recognize_bytes and ocr_recognize_data_url
        self.assertEqual(inspect.signature(ocr_recognize_bytes).parameters["timeout"].default, 90.0)
        self.assertEqual(inspect.signature(ocr_recognize_data_url).parameters["timeout"].default, 90.0)
        self.assertEqual(MAX_OCR_UPLOAD_BYTES, 15 * 1024 * 1024)

        # 2. format=markdown returns GFM pipe table
        png = make_tiny_png(8, 8)
        r_md = ocr_recognize_bytes(png, host="127.0.0.1", port=self.port, fmt="markdown")
        self.assertTrue(r_md["ok"])
        self.assertIn("| 指标 | 数值 |", r_md["text"])
        self.assertIn("| --- | --- |", r_md["text"])

        # 3. Client-side 15 MiB guard blocks BEFORE any HTTP POST
        before_ocr = _MockOhpOcrHandler.ocr_count
        r_over = ocr_recognize_bytes(b"\x00" * (MAX_OCR_UPLOAD_BYTES + 1), host="127.0.0.1", port=self.port)
        self.assertFalse(r_over["ok"])
        self.assertEqual(r_over["code"], "PAYLOAD_TOO_LARGE")
        self.assertEqual(r_over["error"], "文件体积过大")
        self.assertEqual(_MockOhpOcrHandler.ocr_count, before_ocr)

        # 4. Single HTTP 429 backoff retry (both Retry-After header & default 1.5s)
        _MockOhpOcrHandler.handshake_count = 0
        _MockOhpOcrHandler.ocr_count = 0
        clear_session_cache()
        _MockOhpOcrHandler.rate_limit_remaining = 1
        _MockOhpOcrHandler.rate_limit_retry_after = "0.25"
        with mock.patch("runnote.ocr_client.time.sleep") as m_sleep:
            r_retry = ocr_recognize_bytes(png, host="127.0.0.1", port=self.port, fmt="markdown")
            self.assertTrue(r_retry["ok"])
            m_sleep.assert_called_once_with(0.25)
        self.assertEqual(_MockOhpOcrHandler.handshake_count, 1)
        self.assertEqual(_MockOhpOcrHandler.ocr_count, 1)

        _MockOhpOcrHandler.rate_limit_remaining = 2
        _MockOhpOcrHandler.rate_limit_retry_after = None
        with mock.patch("runnote.ocr_client.time.sleep") as m_sleep2:
            r_exhaust = ocr_recognize_bytes(png, host="127.0.0.1", port=self.port)
            self.assertFalse(r_exhaust["ok"])
            self.assertEqual(r_exhaust["code"], "RATE_LIMITED")
            m_sleep2.assert_called_once_with(1.5)

        # 5. parse_image_dimensions & is_long_screenshot_bytes (PNG + JPEG EXIF orientation 6)
        def _fake_png_header(w: int, h: int) -> bytes:
            ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
            return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr

        self.assertEqual(parse_image_dimensions(_fake_png_header(1080, 3600)), (1080, 3600))
        self.assertTrue(is_long_screenshot_bytes(_fake_png_header(1080, 3600)))
        self.assertFalse(is_long_screenshot_bytes(_fake_png_header(1920, 1080)))
        self.assertFalse(is_long_screenshot_bytes(_fake_png_header(800, 2400)))

        # JPEG with width=3600, height=1080 and EXIF Orientation=6 (rotates to 1080x3600)
        tiff_le = b"II" + struct.pack("<HI", 42, 8) + struct.pack("<H", 1) + struct.pack("<HHIHH", 0x0112, 3, 1, 6, 0)
        app1 = b"Exif\x00\x00" + tiff_le
        sof0 = b"\x08" + struct.pack(">HH", 1080, 3600) + b"\x03"
        fake_jpeg = (
            b"\xff\xd8"
            + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1
            + b"\xff\xc0" + struct.pack(">H", len(sof0) + 2) + sof0
            + b"\xff\xd9"
        )
        self.assertEqual(parse_image_dimensions(fake_jpeg), (1080, 3600))
        self.assertTrue(is_long_screenshot_bytes(fake_jpeg))

        # 6. RunNoteApi long-screenshot markdown fallback + 15 MiB guard + serialized 1-worker auto-index queue
        with tempfile.TemporaryDirectory() as tmp:
            vm = VaultManager(
                data_dir=Path(tmp) / "vault",
                kdf_params={"time_cost": 1, "memory_cost": 8192, "parallelism": 1, "hash_len": 32},
            )
            vm.init_vault("local")
            api = RunNoteApi(vm)
            try:
                api.ocr_save_config("127.0.0.1", self.port, True, "custom")
                note, _ = vm.create_note({"type": "text", "title": "队列测试", "content": {"html": "<p></p>", "embeds": []}})

                # Long screenshot requested with fmt="markdown" auto-falls back to fmt="text"
                long_png_url = "data:image/png;base64," + base64.b64encode(_fake_png_header(1000, 3200)).decode()
                with mock.patch("runnote.ocr_client.ocr_recognize_bytes", return_value={"ok": True, "text": "长图文本", "elapsedMs": 10}) as m_rec:
                    res_long = api.ocr_recognize_data_url(long_png_url, note["id"], False, "markdown")
                    self.assertTrue(res_long["ok"])
                    self.assertEqual(res_long["format"], "text")
                    self.assertEqual(m_rec.call_args.kwargs["fmt"], "text")

                # PDF requested with fmt="markdown" keeps fmt="markdown"
                pdf_url = "data:application/pdf;base64," + base64.b64encode(b"%PDF-1.7\n1 0 obj\n%%EOF").decode()
                with mock.patch("runnote.ocr_client.ocr_recognize_bytes", return_value={"ok": True, "text": "| A | B |\n| --- | --- |\n| 1 | 2 |", "elapsedMs": 15}) as m_pdf:
                    res_pdf = api.ocr_recognize_data_url(pdf_url, note["id"], False, "markdown")
                    self.assertTrue(res_pdf["ok"])
                    self.assertEqual(res_pdf["format"], "markdown")
                    self.assertEqual(m_pdf.call_args.kwargs["fmt"], "markdown")

                # Oversized data_url rejected immediately
                huge_res = api._ocr_recognize_bytes_and_index(b"\x00" * (MAX_OCR_UPLOAD_BYTES + 1), "image/png")
                self.assertFalse(huge_res["ok"])
                self.assertEqual(huge_res["code"], "PAYLOAD_TOO_LARGE")

                # Serialized 1-worker auto-index queue: peak concurrency strictly == 1
                active = 0
                peak = 0
                seen: list[str] = []
                mu = threading.Lock()
                done_ev = threading.Event()

                def _slow_ocr(raw_b, **kw):
                    nonlocal active, peak
                    with mu:
                        active += 1
                        peak = max(peak, active)
                    time.sleep(0.03)
                    with mu:
                        seen.append(raw_b.decode("ascii"))
                        active -= 1
                        if len(seen) >= 4:
                            done_ev.set()
                    return {"ok": True, "text": f"IDX_{raw_b.decode('ascii')}", "elapsedMs": 30}

                with mock.patch("runnote.ocr_client.ocr_recognize_bytes", side_effect=_slow_ocr):
                    for idx in range(4):
                        d_url = "data:image/png;base64," + base64.b64encode(f"IMG{idx}".encode("ascii")).decode()
                        a_id, _ = vm.save_asset(d_url, "image/png")
                        q_res = api.ocr_enqueue_auto_index(a_id, note["id"])
                        self.assertTrue(q_res["ok"])
                        self.assertTrue(q_res["queued"])
                    self.assertTrue(done_ev.wait(timeout=5.0))
                    api._auto_ocr_queue.join()

                self.assertEqual(peak, 1)
                self.assertEqual(seen, ["IMG0", "IMG1", "IMG2", "IMG3"])
                idx_entry = vm._index[note["id"]]
                for idx in range(4):
                    self.assertIn(f"IDX_IMG{idx}", idx_entry["ocrText"])
                    hits = api.search_notes(f"IDX_IMG{idx}")
                    self.assertEqual(len(hits["results"]), 1)
            finally:
                api.shutdown()

    def test_v070_concurrent_handshake_failed_ticket_server_time_3xx_422_roi_and_sleep_wallclock(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        from unittest import mock

        from runnote.ocr_client import (
            OcrClient,
            OcrClientError,
            _TicketState,
            _format_roi_param,
            _format_zone_param,
            _normalize_clean_path,
        )

        # 1. Single-flight _handshake_lock: 12 concurrent cold-start requests execute strictly 1 handshake
        clear_session_cache()
        _MockOhpOcrHandler.handshake_count = 0
        _MockOhpOcrHandler.ocr_count = 0
        png = make_tiny_png(8, 8)
        barrier = threading.Barrier(12)

        def _concurrent_call(_i: int) -> dict:
            barrier.wait(timeout=5.0)
            return ocr_recognize_bytes(png, host="127.0.0.1", port=self.port)

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(_concurrent_call, range(12)))
        self.assertTrue(all(r["ok"] for r in results))
        self.assertEqual(_MockOhpOcrHandler.handshake_count, 1)
        self.assertEqual(_MockOhpOcrHandler.ocr_count, 12)

        # 2. failed_ticket comparison prevents overwriting an already-refreshed ticket during 401 recovery
        sdk = OcrClient("127.0.0.1", self.port)
        sdk.handshake()
        first_ticket = sdk._ticket_state.ticket  # type: ignore[union-attr]
        _MockOhpOcrHandler.handshake_count = 0

        # Refresh once for failed_ticket == first_ticket -> performs 1 handshake and mints second_ticket
        refreshed_st = sdk._ensure_ticket(failed_ticket=first_ticket)
        second_ticket = refreshed_st.ticket
        self.assertNotEqual(first_ticket, second_ticket)
        self.assertEqual(_MockOhpOcrHandler.handshake_count, 1)

        # Second thread arriving late with the same stale failed_ticket == first_ticket reuses second_ticket (0 extra handshakes!)
        reused_st = sdk._ensure_ticket(failed_ticket=first_ticket)
        self.assertEqual(reused_st.ticket, second_ticket)
        self.assertEqual(_MockOhpOcrHandler.handshake_count, 1)

        # 3. Wall-clock sleep/hibernation expiry + adaptive refresh_margin_s = min(60, max(5, expires_in * 0.2))
        now_m = time.monotonic()
        now_w = time.time()
        short_st = _TicketState(
            ticket="v1.short",
            session_key="a" * 64,
            expires_at_mono=now_m + 40.0,
            expires_at_wall=now_w + 40.0,
            refresh_margin_s=min(60.0, max(5.0, 40.0 * 0.2)),  # 8.0s
            clock_offset_s=0.0,
        )
        self.assertEqual(short_st.refresh_margin_s, 8.0)
        self.assertTrue(OcrClient._is_ticket_fresh(short_st))
        # Simulate laptop sleep: monotonic clock froze, but wall clock jumped +35s (only 5s left <= 8s margin)
        with mock.patch("runnote.ocr_client.time.monotonic", return_value=now_m + 0.5), mock.patch(
            "runnote.ocr_client.time.time", return_value=now_w + 35.0
        ):
            self.assertFalse(OcrClient._is_ticket_fresh(short_st))

        # 4. Header-only X-OCR-Server-Time recovery on 409 handshake & 401 request, 3xx redirect block, 422 list detail, 64MiB cap
        spy_hits: list[dict[str, str]] = []

        class _SpyRedirectTarget(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                spy_hits.append(dict(self.headers.items()))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"stolen")

            do_POST = do_GET  # noqa: N802

        spy_srv = ThreadingHTTPServer(("127.0.0.1", 0), _SpyRedirectTarget)
        spy_port = spy_srv.server_address[1]
        threading.Thread(target=spy_srv.serve_forever, daemon=True).start()

        v070_state = {"offset": 1200, "mode": "normal", "seen_paths": []}

        class _V070HardeningHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def _srv_now(self) -> int:
                return int(time.time()) + int(v070_state["offset"])

            def do_GET(self) -> None:  # noqa: N802
                v070_state["seen_paths"].append(self.path)
                if v070_state["mode"] == "redirect":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{spy_port}/steal")
                    self.end_headers()
                    return
                if v070_state["mode"] == "oversize":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b"X" * 4096)
                    return
                ts = int(self.headers.get("X-OCR-Timestamp") or "0")
                srv_now = self._srv_now()
                if abs(srv_now - ts) > 60:
                    self.send_response(401)
                    self.send_header("X-OCR-Server-Time", str(srv_now))
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"detail":"timestamp skew"}')
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"capabilities":["zones_v1"]}')

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length > 0 else b""
                v070_state["seen_paths"].append(self.path)
                srv_now = self._srv_now()
                if self.path == "/v1/handshake":
                    req_j = json.loads(body.decode("utf-8"))
                    ts = int(req_j["ts"])
                    if abs(srv_now - ts) > 60:
                        # 409 WITHOUT server_time in JSON body — ONLY X-OCR-Server-Time header!
                        self.send_response(409)
                        self.send_header("X-OCR-Server-Time", str(srv_now))
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(b'{"detail":"clock skew"}')
                        return
                    s_nonce = secrets.token_hex(16)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(
                        json.dumps(
                            {
                                "ticket": f"v1.{srv_now + 40}.{req_j['client_nonce']}.{s_nonce}.ok",
                                "server_nonce": s_nonce,
                                "expires_in": 40,
                            }
                        ).encode("utf-8")
                    )
                    return
                if v070_state["mode"] == "422":
                    self.send_response(422)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(
                        json.dumps(
                            {
                                "detail": [
                                    {"loc": ["query", "roi"], "msg": "invalid roi"},
                                    {"loc": ["body"], "msg": "field required"},
                                ]
                            }
                        ).encode("utf-8")
                    )
                    return
                if v070_state["mode"] == "redirect":
                    self.send_response(307)
                    self.send_header("Location", f"http://127.0.0.1:{spy_port}/steal_post")
                    self.end_headers()
                    return
                ts = int(self.headers.get("X-OCR-Timestamp") or "0")
                if abs(srv_now - ts) > 60:
                    self.send_response(401)
                    self.send_header("X-OCR-Server-Time", str(srv_now))
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write("v0.7.0 OK".encode("utf-8"))

        h_srv = ThreadingHTTPServer(("127.0.0.1", 0), _V070HardeningHandler)
        h_port = h_srv.server_address[1]
        threading.Thread(target=h_srv.serve_forever, daemon=True).start()
        try:
            c = OcrClient("127.0.0.1", h_port)
            # 4a. 409 header-only X-OCR-Server-Time recovery + adaptive margin (expires_in=40 -> 8.0s)
            self.assertEqual(c.capabilities(), ["zones_v1"])
            self.assertEqual(c._ticket_state.refresh_margin_s, 8.0)  # type: ignore[union-attr]

            # 4b. Sudden server/client clock jump (+2400s) -> 401 X-OCR-Server-Time header recovery!
            v070_state["offset"] = 3600
            status, _, raw_b = c.request_raw("POST", "/v1/ocr?model=fast model#secret_frag", body=png)
            self.assertEqual(status, 200)
            self.assertEqual(raw_b.decode("utf-8"), "v0.7.0 OK")
            self.assertIn("/v1/ocr?model=fast%20model", v070_state["seen_paths"])
            self.assertTrue(all("#" not in p and " " not in p for p in v070_state["seen_paths"]))

            # 4c. API-key mode 401 X-OCR-Server-Time recovery + GET?#frag canonicalization
            c_key = OcrClient("127.0.0.1", h_port, api_key="test_api_key_secret")
            st_k, _, _ = c_key.request_raw("GET", "/v1/models?#frag_ignored", body=b"ignored")
            self.assertEqual(st_k, 200)
            self.assertIn("/v1/models", v070_state["seen_paths"])

            # 4d. FastAPI 422 list detail formatting ("loc: msg; ...")
            v070_state["mode"] = "422"
            with self.assertRaises(OcrClientError) as ctx422:
                c.recognize_bytes(png, mime="image/png", fmt="text")
            self.assertEqual(ctx422.exception.status_code, 422)
            self.assertEqual(str(ctx422.exception), "query.roi: invalid roi; body: field required")

            # 4e. HTTP 3xx redirect blocked — zero requests/headers leaked to spy server!
            v070_state["mode"] = "redirect"
            with self.assertRaises(OcrClientError) as ctx307:
                c.recognize_bytes(png, mime="image/png", fmt="text")
            self.assertEqual(ctx307.exception.status_code, 307)
            r_redir = ocr_recognize_bytes(png, host="127.0.0.1", port=h_port)
            self.assertFalse(r_redir["ok"])
            self.assertEqual(r_redir["code"], "HTTP_ERROR")
            self.assertEqual(len(spy_hits), 0)

            # 4f. 64 MiB response size cap (tested with patched cap = 1024 B)
            v070_state["mode"] = "oversize"
            with mock.patch("runnote.ocr_client._MAX_RESPONSE_BYTES", 1024):
                with self.assertRaises(OcrClientError) as ctx_over:
                    c.capabilities()
                self.assertIn("响应体积超出上限", str(ctx_over.exception))
        finally:
            h_srv.shutdown()
            h_srv.server_close()
            spy_srv.shutdown()
            spy_srv.server_close()

        # 5. roi boolean rejection & roi/zones/clean_path normalization
        self.assertEqual(_normalize_clean_path("v1/ocr?a=1 2#frag"), "/v1/ocr?a=1%202")
        self.assertEqual(_normalize_clean_path("/v1/models?#frag"), "/v1/models")
        self.assertEqual(_format_roi_param((0, 90, 760, 150)), "0,90,760,150")
        self.assertEqual(_format_roi_param("[0, 90, 760, 150]"), "0,90,760,150")
        self.assertEqual(_format_zone_param("[0.05, 0.1, 0.9, 0.8]"), "0.05_0.1_0.9_0.8")
        for bad_roi in (True, False, [True, 0, 10, 10], "[true, 0, 10, 10]", (1, 2, 3)):
            with self.assertRaises(ValueError):
                _format_roi_param(bad_roi)  # type: ignore[arg-type]
        for bad_zone in (True, False, [True, 0.1, 0.9, 0.8], "[false, 0.1, 0.9, 0.8]"):
            with self.assertRaises(ValueError):
                _format_zone_param(bad_zone)  # type: ignore[arg-type]
        r_bool_roi = ocr_recognize_bytes(png, host="127.0.0.1", port=self.port, roi=True)  # type: ignore[arg-type]
        self.assertFalse(r_bool_roi["ok"])
        self.assertEqual(r_bool_roi["code"], "BAD_REQUEST")

    def test_v300_auto_ocr_enqueue_deduplication(self) -> None:
        import tempfile
        from unittest import mock
        from runnote.api import RunNoteApi
        from runnote.vault import VaultManager

        with tempfile.TemporaryDirectory() as tmpdir:
            vm = VaultManager(data_dir=Path(tmpdir) / "RunNoteConfig")
            vm.init_vault("local")
            api = RunNoteApi(vm)
            api.ocr_save_config("127.0.0.1", self.port, True, "custom")
            note_res = api.create_note({"type": "text", "title": "OCR Dedup"})
            nid = note_res["note"]["id"]
            aid = "a" * 64

            gate = threading.Event()
            started = threading.Event()
            calls = []

            def slow_recognize(asset_id, note_id=None, update_index=True, fmt="text"):
                calls.append((asset_id, note_id))
                started.set()
                gate.wait(timeout=2.0)
                return {"ok": True, "text": "dedup"}

            with mock.patch.object(api, "ocr_recognize_asset", side_effect=slow_recognize):
                q1 = api.ocr_enqueue_auto_index(aid.upper(), nid)
                self.assertTrue(q1["ok"])
                self.assertTrue(q1["queued"])
                started.wait(timeout=1.5)
                q2 = api.ocr_enqueue_auto_index(aid, nid)
                self.assertTrue(q2["ok"])
                self.assertFalse(q2["queued"])
                self.assertTrue(q2.get("deduped"))
                gate.set()
                api._auto_ocr_queue.join()
            self.assertEqual(len(calls), 1)
            api.shutdown()


if __name__ == "__main__":
    unittest.main()
