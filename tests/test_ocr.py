"""Unit and optional live integration tests for `OHP-v1` zero-key `runnote/ocr_client.py`."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pathlib import Path

from runnote.ocr_client import (
    DEFAULT_OCR_PORT,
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
    make_tiny_png,
    ocr_ping,
    ocr_recognize_bytes,
    ocr_recognize_data_url,
    parse_ocr_endpoint,
    redact_builtin_ocr,
)


class _MockOhpOcrHandler(BaseHTTPRequestHandler):
    server_secret = b"mock-ephemeral-server-secret-32b"
    simulated_clock_offset = 0
    handshake_count = 0
    ocr_count = 0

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

        b_host, _ = _unseal_builtin_ocr_endpoint()
        with mock.patch(
            "runnote.ocr_client._unseal_builtin_ocr_endpoint",
            return_value=("127.0.0.1", self.port),
        ):
            ping_res = ocr_ping(mode="builtin", timeout=5.0)
            self.assertTrue(ping_res.get("ok"), f"Mocked builtin OCR ping failed: {ping_res}")
            self.assertGreaterEqual(int(ping_res.get("latencyMs", 0)), 1)
            self.assertTrue(str(ping_res.get("statusText", "")).startswith("已连通 "))

            rec_res = ocr_recognize_bytes(make_tiny_png(8, 8), mode="builtin", timeout=5.0)
            self.assertTrue(rec_res.get("ok"), f"Mocked builtin OCR recognize failed: {rec_res}")
            self.assertIn("免密识别成功", rec_res["text"])

        if os.environ.get("RUNNOTE_LIVE_OCR", "").strip() == "1":
            live_res = ocr_ping(mode="builtin", timeout=10.0)
            self.assertTrue(live_res.get("ok"), f"Live builtin OCR ping failed: {live_res}")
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


if __name__ == "__main__":
    unittest.main()
