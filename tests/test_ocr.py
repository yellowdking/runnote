"""Unit and optional live integration tests for `runnote/ocr_client.py`."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from runnote.ocr_client import (
    build_hmac_headers,
    decode_data_url,
    make_tiny_png,
    mask_api_key,
    ocr_ping,
    ocr_recognize_bytes,
    ocr_recognize_data_url,
    parse_ocr_config,
)


def _expected_sig(secret: str, ts: str, nonce: str, method: str, path_with_query: str, body: bytes) -> str:
    payload = f"{ts}\n{nonce}\n{method.upper()}\n{path_with_query}\n{hashlib.sha256(body).hexdigest()}"
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


class _MockOcrHandler(BaseHTTPRequestHandler):
    secret_key = "test_ocr_secret_key_99"
    omit_models_route = False
    seen_requests: list[dict] = []

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _verify_hmac(self, body: bytes) -> bool:
        ts = self.headers.get("X-OCR-Timestamp", "")
        nonce = self.headers.get("X-OCR-Nonce", "")
        sig = self.headers.get("X-OCR-Signature", "")
        if not (ts and nonce and sig):
            return False
        if abs(int(time.time()) - int(ts)) > 300:
            return False
        expected = _expected_sig(self.secret_key, ts, nonce, self.command, self.path, body)
        return hmac.compare_digest(expected, sig)

    def do_GET(self) -> None:  # noqa: N802
        type(self).seen_requests.append({"method": "GET", "path": self.path, "headers": dict(self.headers)})
        if self.path.startswith("/v1/models"):
            if self.omit_models_route:
                self.send_response(404)
                self.end_headers()
                return
            if not self._verify_hmac(b""):
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"detail": "需签名认证"}).encode("utf-8"))
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps([{"name": "fast", "loaded": True}]).encode("utf-8"))
            return

        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length > 0 else b""
        type(self).seen_requests.append(
            {"method": "POST", "path": self.path, "headers": dict(self.headers), "size": len(body)}
        )

        if not self.path.startswith("/v1/ocr"):
            self.send_response(404)
            self.end_headers()
            return

        if not self._verify_hmac(body):
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"detail": "签名无效"}).encode("utf-8"))
            return

        if len(body) > 64 * 1024:
            self.send_response(413)
            self.end_headers()
            return

        if not body.startswith(b"\x89PNG\r\n\x1a\n"):
            self.send_response(400)
            self.end_headers()
            return

        if "format=json" in self.path:
            payload = {
                "text": "润记识别结果\nRunNote 2026",
                "lines": [{"text": "润记识别结果", "score": 0.99, "box": [], "rect": [0, 0, 10, 10], "page": 1}],
                "meta": {"model": "fast", "width": 8, "height": 8, "pages": 1, "elapsed_ms": 5.2},
            }
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("润记识别结果\nRunNote 2026\n".encode("utf-8"))


class TestOcrClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockOcrHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        _MockOcrHandler.omit_models_route = False
        _MockOcrHandler.seen_requests = []

    def test_parse_ocr_config_variants(self) -> None:
        # Empty endpoint
        ep, key = parse_ocr_config("", "abc")
        self.assertEqual(ep, "")
        self.assertEqual(key, "abc")

        # Standard http URL + trailing /v1/ocr stripped
        cfg = parse_ocr_config("http://127.0.0.1:18620/v1/ocr/", "sec_123")
        self.assertEqual(cfg.endpoint, "http://127.0.0.1:18620")
        self.assertEqual(cfg.api_key, "sec_123")

        # Single-paste ocrhub:// URI with fragment key preserving '+' and '_'
        cfg2 = parse_ocr_config("ocrhub://ocr.local:18620/v1/ocr#k=ocr_AbC+123_xyz-99")
        self.assertEqual(cfg2.endpoint, "http://ocr.local:18620")
        self.assertEqual(cfg2.api_key, "ocr_AbC+123_xyz-99")

        # ocrhubs:// -> https:// with reverse-proxy prefix preserved
        cfg3 = parse_ocr_config("ocrhubs://example.com/subpath/v1/ocr#key=my_secret")
        self.assertEqual(cfg3.endpoint, "https://example.com/subpath")
        self.assertEqual(cfg3.api_key, "my_secret")

        # Host:port without scheme
        cfg4 = parse_ocr_config("192.168.1.10:18620", "k1")
        self.assertEqual(cfg4.endpoint, "http://192.168.1.10:18620")
        self.assertEqual(cfg4.api_key, "k1")

        # Malformed URLs
        with self.assertRaises(ValueError):
            parse_ocr_config("ftp://example.com:21")
        with self.assertRaises(ValueError):
            parse_ocr_config("http://")

    def test_build_hmac_headers_exact_spec(self) -> None:
        body = b"raw-image-payload"
        hdrs = build_hmac_headers(
            "my-secret",
            "post",
            "/v1/ocr?format=text",
            body,
            timestamp="1700000000",
            nonce="00112233445566778899aabb",
        )
        self.assertEqual(hdrs["X-OCR-Timestamp"], "1700000000")
        self.assertEqual(hdrs["X-OCR-Nonce"], "00112233445566778899aabb")
        self.assertEqual(
            hdrs["X-OCR-Signature"],
            _expected_sig(
                "my-secret",
                "1700000000",
                "00112233445566778899aabb",
                "POST",
                "/v1/ocr?format=text",
                body,
            ),
        )
        # Never sends raw secret in headers
        for v in hdrs.values():
            self.assertNotIn("my-secret", v)

    def test_mask_api_key_and_tiny_png(self) -> None:
        self.assertEqual(mask_api_key(""), "")
        self.assertEqual(mask_api_key("short"), "••••••••")
        masked = mask_api_key("ocr_1234567890abcdef")
        self.assertEqual(masked, "ocr_••••cdef")
        self.assertNotIn("567890", masked)

        png = make_tiny_png(4, 4)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        decoded, mime = decode_data_url("data:image/png;base64," + base64.b64encode(png).decode("ascii"))
        self.assertEqual(decoded, png)
        self.assertEqual(mime, "image/png")

    def test_ping_success_fallback_and_auth_redaction(self) -> None:
        # Unconfigured
        r_empty = ocr_ping("", "")
        self.assertFalse(r_empty["ok"])
        self.assertEqual(r_empty["error"], "未配置识别服务")

        # Wrong key -> minimalist error, secret redacted
        bad_key = "wrong_secret_should_never_leak"
        r_bad = ocr_ping(self.base_url, bad_key)
        self.assertFalse(r_bad["ok"])
        self.assertEqual(r_bad["code"], "AUTH_FAILED")
        self.assertEqual(r_bad["error"], "密钥校验失败")
        self.assertNotIn(bad_key, json.dumps(r_bad, ensure_ascii=False))

        # Valid signed ping via /v1/models
        r_ok = ocr_ping(f"{self.base_url}/v1/ocr", _MockOcrHandler.secret_key)
        self.assertTrue(r_ok["ok"])
        self.assertGreaterEqual(r_ok["latencyMs"], 1)
        self.assertTrue(r_ok["statusText"].startswith("已连通 "))

        # Valid signed ping fallback via POST /v1/ocr?format=text when /v1/models returns 404
        _MockOcrHandler.omit_models_route = True
        r_fb = ocr_ping(f"ocrhub://127.0.0.1:{self.port}#k={_MockOcrHandler.secret_key}")
        self.assertTrue(r_fb["ok"])
        self.assertEqual(_MockOcrHandler.seen_requests[-1]["method"], "POST")

        # Unreachable port
        r_down = ocr_ping("http://127.0.0.1:1", _MockOcrHandler.secret_key, timeout=1.0)
        self.assertFalse(r_down["ok"])
        self.assertIn(r_down["code"], ("CONNECTION_ERROR", "TIMEOUT"))

    def test_recognize_bytes_and_data_url(self) -> None:
        png = make_tiny_png(8, 8)
        r_txt = ocr_recognize_bytes(
            png,
            "image/png",
            endpoint=self.base_url,
            api_key=_MockOcrHandler.secret_key,
            fmt="text",
        )
        self.assertTrue(r_txt["ok"])
        self.assertEqual(r_txt["text"], "润记识别结果\nRunNote 2026")
        self.assertGreaterEqual(r_txt["elapsedMs"], 1)

        # Verify raw secret was never transmitted in HTTP headers
        last_headers = _MockOcrHandler.seen_requests[-1]["headers"]
        self.assertNotIn(_MockOcrHandler.secret_key, json.dumps(last_headers))

        # Data URL + JSON format
        data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        r_json = ocr_recognize_data_url(
            data_url,
            endpoint=self.base_url,
            api_key=_MockOcrHandler.secret_key,
            fmt="json",
        )
        self.assertTrue(r_json["ok"])
        self.assertEqual(r_json["text"], "润记识别结果\nRunNote 2026")
        self.assertEqual(len(r_json["lines"]), 1)

        # Invalid data URL & oversized payload
        r_bad_b64 = ocr_recognize_data_url("data:image/png;base64,%%%bad%%%", endpoint=self.base_url)
        self.assertFalse(r_bad_b64["ok"])
        self.assertEqual(r_bad_b64["code"], "INVALID_IMAGE")

        r_big = ocr_recognize_bytes(
            png + (b"\x00" * 70000),
            endpoint=self.base_url,
            api_key=_MockOcrHandler.secret_key,
        )
        self.assertFalse(r_big["ok"])
        self.assertEqual(r_big["code"], "PAYLOAD_TOO_LARGE")

    def test_optional_live_endpoint_if_env_provided(self) -> None:
        live_ep = os.environ.get("RUNNOTE_LIVE_OCR_ENDPOINT", "").strip()
        live_key = os.environ.get("RUNNOTE_LIVE_OCR_KEY", "").strip()
        if not (live_ep and live_key):
            return
        ping_res = ocr_ping(live_ep, live_key, timeout=10.0)
        self.assertTrue(ping_res["ok"], f"Live ping failed: {ping_res}")
        rec_res = ocr_recognize_bytes(
            make_tiny_png(16, 16),
            endpoint=live_ep,
            api_key=live_key,
            timeout=20.0,
        )
        self.assertTrue(rec_res["ok"], f"Live recognize failed: {rec_res}")


if __name__ == "__main__":
    unittest.main()
