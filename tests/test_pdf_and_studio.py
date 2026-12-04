"""Unit & integration tests for RunNote Desktop v2.0.0:
- Heckbert `3x3` projective homography & Zhang-He 2-VP physical aspect ratio recovery
- `pypdfium2` multi-page PDF preview, `/Rotate 90`, lossless sub-PDF batching, zero Windows file locks
- `ocr-hub v0.6.0` RFC-3986 unreserved `zones_v1` query signing, cross-batch CJK/EN stitching, header dedupe, footer filter & `v0.5.0` fallback
- `replace_note_asset` immutable SHA-256 replacement & history preservation
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import math
import secrets
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from runnote.api import RunNoteApi
from runnote.ocr_client import (
    OHP_VERSION,
    clear_session_cache,
    compute_handshake_proof,
    derive_session_key,
    ocr_capabilities,
    ocr_recognize_zones_bytes,
)
from runnote.pdf_tools import (
    NormalizedRect,
    PdfSessionManager,
    compose_merged_zones,
    compute_heckbert_homography,
    dedupe_headers,
    encode_rgb_png,
    filter_footers,
    format_page_spec_unreserved,
    is_bare_page_number,
    is_quad_convex,
    order_quad_clockwise,
    parse_page_selection,
    recover_physical_aspect_ratio,
    stitch_text_pages,
)
from runnote.vault import VaultManager

FAST_KDF = {"time_cost": 1, "memory_cost": 8192, "parallelism": 1, "hash_len": 32}


class _MockV06OcrHandler(BaseHTTPRequestHandler):
    server_secret = b"v200-test-ohp-server-secret-32b!"
    advertise_zones_v1 = True
    captured_paths: list[str] = []

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    @classmethod
    def _sign_ticket(cls, exp: int, c_nonce: str, s_nonce: str, ip: str) -> str:
        payload = f"v1.{exp}.{c_nonce}.{s_nonce}"
        mac = hmac.new(cls.server_secret, f"{payload}|{ip}".encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{payload}.{mac}"

    def _verify_ohp(self, body: bytes) -> bool:
        ticket = self.headers.get("X-OCR-Ticket", "")
        ts_s = self.headers.get("X-OCR-Timestamp", "")
        nonce = self.headers.get("X-OCR-Nonce", "")
        sig = self.headers.get("X-OCR-Signature", "")
        if not (ticket and ts_s and nonce and sig):
            return False
        parts = ticket.split(".")
        if len(parts) != 5:
            return False
        _, exp_s, c_nonce, s_nonce, mac = parts
        expected_mac = hmac.new(
            self.server_secret,
            f"v1.{exp_s}.{c_nonce}.{s_nonce}|{self.client_address[0]}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(mac, expected_mac):
            return False
        skey = derive_session_key(c_nonce, s_nonce)
        body_hash = hashlib.sha256(body).hexdigest()
        canonical = f"{ts_s}\n{nonce}\n{self.command.upper()}\n{self.path}\n{body_hash}"
        expected_sig = hmac.new(skey.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected_sig)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/v1/models":
            if not self._verify_ohp(b""):
                self.send_response(401)
                self.end_headers()
                return
            caps = ["zones_v1", "pages_v1", "dual_markdown"] if type(self).advertise_zones_v1 else []
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"default": "fast", "models": ["fast"], "capabilities": caps}).encode("utf-8"))
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(length) if length > 0 else b""
        if self.path == "/v1/handshake":
            data = json.loads(body.decode("utf-8"))
            c_nonce = data["client_nonce"]
            ts = int(data["ts"])
            c_name = data.get("client", "ocr-hub-sdk/1")
            if not hmac.compare_digest(self.headers.get("X-OCR-Proof", ""), compute_handshake_proof(ts, c_nonce, c_name)):
                self.send_response(401)
                self.end_headers()
                return
            now = int(time.time())
            s_nonce = secrets.token_hex(16)
            ticket = self._sign_ticket(now + 600, c_nonce, s_nonce, self.client_address[0])
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "protocol": OHP_VERSION,
                        "ticket": ticket,
                        "server_nonce": s_nonce,
                        "server_time": now,
                        "expires_in": 600,
                    }
                ).encode("utf-8")
            )
            return

        if self.path.startswith("/v1/ocr"):
            if not self._verify_ohp(body):
                self.send_response(401)
                self.end_headers()
                return
            type(self).captured_paths.append(self.path)
            if "z_main=" in self.path or "page_map=" in self.path:
                # Parse page_map to simulate per-page v0.6.0 structured output
                from urllib.parse import parse_qs, urlsplit

                qs = parse_qs(urlsplit(self.path).query)
                pmap_raw = (qs.get("page_map") or ["1"])[0]
                pages = parse_page_selection(pmap_raw, 500)
                m_pages = []
                h_pages = []
                f_pages = []
                for p in pages:
                    if p == 10:
                        txt = "第一行基准长度用于验证跨页宽度阈值判断逻辑正常\n第二行基准长度用于验证跨页宽度阈值判断逻辑正常\n这是一段跨越第十页末尾的连续中文句"
                    elif p == 11:
                        txt = "子，在第十一页开头无缝拼接完成。"
                    else:
                        txt = f"第{p}页独立段落内容。"
                    m_pages.append({"page": p, "text": txt, "markdown": txt})
                    h_pages.append({"page": p, "text": f"{p} 第三章 计算机网络"})
                    f_pages.append({"page": p, "text": str(p) if p != 11 else "注1：RFC 3986 非保留字符说明"})
                payload = {
                    "text": "ok",
                    "markdown": "ok",
                    "zones": {
                        "main": {"text": "", "markdown": "", "pages": m_pages},
                        "header": {"text": "", "pages": h_pages},
                        "footer": {"text": "", "pages": f_pages},
                    },
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                return

            # Legacy v0.5.0 plain-text response
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("旧版裁剪回退文本".encode("utf-8"))
            return

        self.send_response(404)
        self.end_headers()


def _make_multipage_pdf(num_pages: int = 12, rotate_page_2: bool = False) -> bytes:
    doc = pdfium.PdfDocument.new()
    try:
        for i in range(num_pages):
            p = doc.new_page(595, 842)
            if rotate_page_2 and i == 1:
                pdfium_c.FPDFPage_SetRotation(p, 1)  # 90 deg clockwise
            p.close()
        bio = io.BytesIO()
        doc.save(bio)
        return bio.getvalue()
    finally:
        doc.close()


class TestPerspectiveAndAspectMath(unittest.TestCase):
    def test_heckbert_homography_exact_corners_and_convexity(self) -> None:
        raw_pts = [(820.0, 910.0), (120.0, 140.0), (860.0, 190.0), (95.0, 870.0)]
        ordered = order_quad_clockwise(raw_pts)
        self.assertEqual(ordered[0], (120.0, 140.0))  # TL
        self.assertEqual(ordered[1], (860.0, 190.0))  # TR
        self.assertEqual(ordered[2], (820.0, 910.0))  # BR
        self.assertEqual(ordered[3], (95.0, 870.0))   # BL
        self.assertTrue(is_quad_convex(ordered))

        # Self-intersecting bowtie is rejected
        bowtie = [(0.1, 0.1), (0.9, 0.9), (0.9, 0.1), (0.1, 0.9)]
        self.assertFalse(is_quad_convex(bowtie))

        a, b, c, d, e, f, g, h = compute_heckbert_homography(ordered)
        for (u, v), (ex, ey) in zip([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)], ordered):
            w = g * u + h * v + 1.0
            sx = (a * u + b * v + c) / w
            sy = (d * u + e * v + f) / w
            self.assertAlmostEqual(sx, ex, places=9)
            self.assertAlmostEqual(sy, ey, places=9)

    def test_zhang_he_aspect_ratio_42deg_classroom_slide(self) -> None:
        # Simulate a true 16:9 (W=1.6m, H=0.9m) classroom screen shot at 42 deg yaw, 18 deg pitch
        img_w, img_h = 4000.0, 3000.0
        focal = 0.78 * max(img_w, img_h)  # 3120 px
        cx, cy = img_w / 2.0, img_h / 2.0
        yaw = math.radians(42.0)
        pitch = math.radians(18.0)

        cyaw, syaw = math.cos(yaw), math.sin(yaw)
        cp, sp = math.cos(pitch), math.sin(pitch)

        def _proj(wx: float, wy: float, wz: float) -> tuple[float, float]:
            # Rotate around Y (yaw) then X (pitch), translate Z + 3.6m
            x1 = cyaw * wx + syaw * wz
            z1 = -syaw * wx + cyaw * wz
            y2 = cp * wy - sp * z1
            z2 = sp * wy + cp * z1 + 3.6
            return (cx + focal * (x1 / z2), cy + focal * (y2 / z2))

        hw, hh = 0.8, 0.45  # 1.6 / 0.9 = 1.7778
        quad_2d = [
            _proj(-hw, -hh, 0.0),
            _proj(hw, -hh, 0.0),
            _proj(hw, hh, 0.0),
            _proj(-hw, hh, 0.0),
        ]
        # Verify naive 2D Euclidean ratio is significantly distorted while Zhang-He recovers 16:9!
        naive_w = math.hypot(quad_2d[1][0] - quad_2d[0][0], quad_2d[1][1] - quad_2d[0][1]) + math.hypot(
            quad_2d[2][0] - quad_2d[3][0], quad_2d[2][1] - quad_2d[3][1]
        )
        naive_h = math.hypot(quad_2d[3][0] - quad_2d[0][0], quad_2d[3][1] - quad_2d[0][1]) + math.hypot(
            quad_2d[2][0] - quad_2d[1][0], quad_2d[2][1] - quad_2d[1][1]
        )
        self.assertLess(abs((naive_w / naive_h) - (16.0 / 9.0)), 0.5)
        self.assertGreater(abs((naive_w / naive_h) - (16.0 / 9.0)), 0.12)

        recovered = recover_physical_aspect_ratio(quad_2d, img_w, img_h, preset="auto")
        self.assertAlmostEqual(recovered, 16.0 / 9.0, delta=0.02)
        self.assertAlmostEqual(recover_physical_aspect_ratio(quad_2d, img_w, img_h, preset="4:3"), 4.0 / 3.0, places=5)
        self.assertAlmostEqual(recover_physical_aspect_ratio(quad_2d, img_w, img_h, preset="a4"), math.sqrt(2.0), places=5)

        # Degenerate horizon / negative scale guard (k2 <= 0.05 or k3 <= 0.05) falls back to clamped Euclidean ratio
        degen_quad = [(100.0, 100.0), (900.0, 100.0), (110.0, 120.0), (100.0, 400.0)]
        degen_ratio = recover_physical_aspect_ratio(degen_quad, 1000.0, 800.0, preset="auto")
        self.assertGreaterEqual(degen_ratio, 0.15)
        self.assertLessEqual(degen_ratio, 6.5)


class TestPdfZonesStitchingAndAssetReplace(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockV06OcrHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        clear_session_cache()
        _MockV06OcrHandler.advertise_zones_v1 = True
        _MockV06OcrHandler.captured_paths = []

    def test_page_selection_mirror_and_cross_page_stitching(self) -> None:
        self.assertEqual(parse_page_selection("1-3, 5, 8~10", 12), [1, 2, 3, 5, 8, 9, 10])
        self.assertEqual(format_page_spec_unreserved([1, 2, 3, 5, 8, 9, 10]), "1-3_5_8-10")
        with self.assertRaises(ValueError):
            parse_page_selection("1-15", 10)

        rect = NormalizedRect(0.08, 0.10, 0.82, 0.80)
        even_rect = rect.effective_for_page(2, mirror_even=True)
        self.assertAlmostEqual(even_rect.x, 0.10, places=6)
        self.assertAlmostEqual(rect.effective_for_page(3, mirror_even=True).x, 0.08, places=6)
        self.assertAlmostEqual(rect.effective_for_page(2, mirror_even=True, is_landscape_foldout=True).x, 0.08, places=6)

        # English hyphenation + CJK continuous join vs non-consecutive page gap (P2 -> P5)
        stitched_en = stitch_text_pages(
            [
                (1, "The projective transfor-\nmation preserves straight-\nness of lines across pages\nin computer vision mod-"),
                (2, "els for classroom slides."),
                (5, "Chapter 2 starts after a gap."),
            ]
        )
        self.assertIn("models for classroom slides.", stitched_en)
        self.assertIn("\n\nChapter 2 starts after a gap.", stitched_en)

        # Multi-page single-page median check + block-start guard across 5 pages
        multi_pages = [
            (1, "短标题\n短句\n短语"),
            (2, "这是一段每行都很长的标准教材排版正文第一行内容示例文字\n这是一段每行都很长的标准教材排版正文第二行内容示例文字\n这是一段每行都很长的标准教材排版正文第三行内容示例文字\n短尾行无句号"),
            (3, "新段落由于上页末行明显短于单页中位行宽不应强行拼接，且本页末行填满整行宽度继续延"),
            (4, "伸到下一页开头完成跨页无缝拼接且无句号结尾"),
            (5, "    indented_code_block_never_merges()"),
        ]
        stitched_multi = stitch_text_pages(multi_pages)
        self.assertIn("短尾行无句号\n\n新段落", stitched_multi)
        self.assertIn("继续延伸到下一页开头完成跨页无缝拼接且无句号结尾", stitched_multi)
        self.assertIn("\n\n    indented_code_block_never_merges()", stitched_multi)

        # Header deduplication & bare footer filtering (including static section prefix "3 传输层" across P3-P5)
        hdr_txt, hdr_quotes = dedupe_headers([(1, "1 第一章 导论"), (2, "第一章 导论 2"), (3, "3 第一章 导论")])
        self.assertEqual(hdr_txt, "[P1-3] 第一章 导论")
        self.assertEqual(hdr_quotes, ["> 第一章 导论（P1-3）"])
        sec_txt, sec_quotes = dedupe_headers([(3, "3 传输层"), (4, "3 传输层 4"), (5, "3 传输层 5")])
        self.assertEqual(sec_txt, "[P3-5] 3 传输层")
        self.assertEqual(sec_quotes, ["> 3 传输层（P3-5）"])
        unit_txt, _ = dedupe_headers([(8, "3 章传输层")])
        self.assertEqual(unit_txt, "[P8] 3 章传输层")

        self.assertTrue(is_bare_page_number(" - 14 - "))
        self.assertTrue(is_bare_page_number("第 8 / 120 页"))
        self.assertTrue(is_bare_page_number("xii"))
        self.assertFalse(is_bare_page_number("① 参见张正友单视图矩形校正算法"))
        ftr_txt = filter_footers([(1, "- 1 -"), (2, "① 参见张正友单视图矩形校正算法"), (3, "3")])
        self.assertEqual(ftr_txt, "[P2] ① 参见张正友单视图矩形校正算法")

        merged = compose_merged_zones("正文内容。", "正文内容。", hdr_quotes, ftr_txt)
        self.assertNotIn("---", merged["text"])
        self.assertNotIn("> ", merged["text"])
        self.assertIn("> 第一章 导论（P1-3）", merged["markdown"])
        self.assertIn("---\n\n[P2] ①", merged["markdown"])

    def test_pypdfium_preview_rotate_subpdf_no_file_lock_and_v06_v05_modes(self) -> None:
        pdf_bytes = _make_multipage_pdf(15, rotate_page_2=True)
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "textbook.pdf"
            pdf_path.write_bytes(pdf_bytes)

            mgr = PdfSessionManager()
            opened = mgr.open_file(pdf_path)
            sid = opened["sessionId"]
            self.assertEqual(opened["pageCount"], 15)
            self.assertTrue(opened["firstPage"]["dataUrl"].startswith("data:image/png;base64,"))

            # Rotated page 2 (90 deg) has upright landscape dimensions (842 x 595 pt)
            p2 = mgr.render_page(sid, 2, max_side=842)
            self.assertGreater(p2["widthPx"], p2["heightPx"])

            # Verify zero idle file lock on Windows: renaming/copying while session exists works!
            renamed_path = Path(tmp) / "textbook_unlocked_check.pdf"
            pdf_path.rename(renamed_path)
            renamed_path.rename(pdf_path)

            # Sub-PDF batching splits 15 pages into [10, 5] lossless PDFs
            batches = mgr.build_subpdf_batches(sid, list(range(1, 16)))
            self.assertEqual([len(b[0]) for b in batches], [10, 5])
            self.assertTrue(all(b[1].startswith(b"%PDF-") for b in batches))

            # Full end-to-end v0.6.0 zones_v1 recognition across batch boundary P10 -> P11!
            caps = ocr_capabilities("127.0.0.1", self.port)
            self.assertIn("zones_v1", caps)

            z_res = mgr.recognize_zones(
                sid,
                host="127.0.0.1",
                port=self.port,
                z_main=NormalizedRect(0.05, 0.09, 0.90, 0.81),
                z_header=NormalizedRect(0.05, 0.02, 0.90, 0.07),
                z_footer=NormalizedRect(0.05, 0.90, 0.90, 0.08),
                mirror_even=True,
                page_spec="9-12",
            )
            self.assertTrue(z_res["ok"])
            self.assertEqual(z_res["processedPages"], 4)
            # P10 -> P11 crosses batch 1 (P9..P12 or if max_pages=2) - check CJK sentence stitched seamlessly!
            self.assertIn("连续中文句子，在第十一页开头无缝拼接完成。", z_res["main"]["text"])
            self.assertIn("[P9-12] 第三章 计算机网络", z_res["header"]["text"])
            self.assertEqual(z_res["footer"]["text"], "[P11] 注1：RFC 3986 非保留字符说明")

            # Verify every query string sent over OHP-v1 used ONLY RFC-3986 unreserved chars (zero `%` encoding!)
            self.assertGreaterEqual(len(_MockV06OcrHandler.captured_paths), 1)
            for req_path in _MockV06OcrHandler.captured_paths:
                self.assertNotIn("%", req_path)
                self.assertIn("z_main=0.0500_0.0900_0.9000_0.8100", req_path)
                self.assertIn("mirror=1", req_path)

            # Test automatic fallback when custom server is older v0.5.0 (no `zones_v1` capability)
            clear_session_cache()
            _MockV06OcrHandler.advertise_zones_v1 = False
            v05_res = mgr.recognize_zones(
                sid,
                host="127.0.0.1",
                port=self.port,
                z_main=NormalizedRect(0.05, 0.09, 0.90, 0.81),
                z_header=None,
                z_footer=None,
                mirror_even=False,
                page_spec="1",
            )
            self.assertTrue(v05_res["ok"])
            self.assertIn("旧版裁剪回退文本", v05_res["main"]["text"])

            # Verify _jobs dictionary stays bounded (<= 16) across repeated finished jobs
            for j_idx in range(25):
                st = mgr.start_job(f"job-{j_idx}", 3)
                st.status = "completed"
            self.assertLessEqual(len(mgr._jobs), 16)
            mgr.close_all()

    def test_open_bytes_spools_large_pdf_and_marks_failed_job_status(self) -> None:
        from unittest import mock
        import runnote.pdf_tools as pdf_tools_mod

        pdf_bytes = _make_multipage_pdf(3)
        mgr = PdfSessionManager()
        try:
            with mock.patch.object(pdf_tools_mod, "PDF_SPOOL_THRESHOLD_BYTES", 512):
                opened = mgr.open_bytes(pdf_bytes, "spooled_lecture.pdf")
            sid = opened["sessionId"]
            sess = mgr._get_session(sid)
            self.assertTrue(sess.owns_temp_file)
            self.assertIsNone(sess.raw_bytes)
            self.assertIsNotNone(sess.file_path)
            assert sess.file_path is not None
            spooled_file = sess.file_path
            self.assertTrue(spooled_file.is_file())
            self.assertTrue(spooled_file.name.startswith("RunNote_pdf_"))

            p2 = mgr.render_page(sid, 2, max_side=600)
            self.assertTrue(p2["dataUrl"].startswith("data:image/png;base64,"))

            # Verify recognize_zones sets job status to 'failed' (never 'done') on error return or exception
            with mock.patch(
                "runnote.ocr_client.ocr_recognize_zones_bytes",
                return_value={"ok": False, "error": "模拟节点错误"},
            ):
                err_res = mgr.recognize_zones(
                    sid,
                    host="127.0.0.1",
                    port=self.port,
                    z_main=NormalizedRect(0.1, 0.1, 0.8, 0.8),
                    z_header=None,
                    z_footer=None,
                    page_spec="1",
                    job_id="job-err-ret",
                )
            self.assertFalse(err_res["ok"])
            self.assertEqual(mgr.get_job("job-err-ret")["status"], "failed")

            with mock.patch(
                "runnote.ocr_client.ocr_recognize_zones_bytes",
                side_effect=RuntimeError("boom"),
            ):
                with self.assertRaises(RuntimeError):
                    mgr.recognize_zones(
                        sid,
                        host="127.0.0.1",
                        port=self.port,
                        z_main=NormalizedRect(0.1, 0.1, 0.8, 0.8),
                        z_header=None,
                        z_footer=None,
                        page_spec="1",
                        job_id="job-err-exc",
                    )
            self.assertEqual(mgr.get_job("job-err-exc")["status"], "failed")

            mgr.close_session(sid)
            self.assertFalse(spooled_file.exists())

            with mock.patch.object(pdf_tools_mod, "MAX_PDF_OPEN_BYTES", 256):
                with self.assertRaises(ValueError):
                    mgr.open_bytes(pdf_bytes, "too_large.pdf")
        finally:
            mgr.close_all()

    def test_replace_note_asset_immutability_and_api_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vm = VaultManager(data_dir=Path(tmp) / "vault", kdf_params=FAST_KDF)
            vm.init_vault("local")
            api = RunNoteApi(vm)
            try:
                raw_png_1 = encode_rgb_png(b"\xff\x00\x00" * 16, 4, 4)
                raw_png_2 = encode_rgb_png(b"\x00\xff\x00" * 16, 4, 4)
                url_1 = "data:image/png;base64," + base64.b64encode(raw_png_1).decode("ascii")
                url_2 = "data:image/png;base64," + base64.b64encode(raw_png_2).decode("ascii")

                old_aid, _ = vm.save_asset(url_1, "image/png")
                note, _ = vm.create_note(
                    {
                        "type": "text",
                        "title": "课堂斜拍测试",
                        "content": {
                            "html": f'<figure class="text-image-wrap" data-asset-id="{old_aid}"><img data-asset-id="{old_aid}" /></figure>',
                            "markdown": f"![图片](asset://{old_aid})",
                            "embeds": [{"sourceNoteId": "n1", "snapshotAssetId": old_aid}],
                        },
                    }
                )
                # Note: NO manual create_note_snapshot call here — replace_note_asset MUST force
                # an automatic pre-replacement snapshot so old_aid.rna is preserved across prune!
                rep = api.replace_note_asset(note["id"], old_aid, url_2, "image/png")
                self.assertTrue(rep["ok"])
                new_aid = rep["newAssetId"]
                self.assertNotEqual(new_aid, old_aid)

                # Verify automatic pre-replacement snapshot was written
                snaps = vm.list_note_history(note["id"])
                self.assertGreaterEqual(len(snaps), 1)
                self.assertTrue(any(s.get("label") == "替换原图前" for s in snaps))

                # Verify ocr_save_config clears _CAPABILITIES_CACHE
                from runnote import ocr_client
                ocr_client._CAPABILITIES_CACHE[("127.0.0.1", self.port)] = (9999999999.0, ("zones_v1",))
                api.ocr_save_config({"mode": "custom", "customHost": "127.0.0.1", "customPort": self.port})
                self.assertEqual(len(ocr_client._CAPABILITIES_CACHE), 0)

                # Both old_aid (for history rollback) and new_aid exist on disk!
                self.assertTrue((vm.assets_dir / f"{old_aid}.rna").is_file())
                self.assertTrue((vm.assets_dir / f"{new_aid}.rna").is_file())

                updated_note = vm.get_note(note["id"])
                self.assertIn(new_aid, updated_note["content"]["html"])
                self.assertNotIn(old_aid, updated_note["content"]["html"])
                self.assertEqual(updated_note["content"]["markdown"], f"![图片](asset://{new_aid})")
                self.assertEqual(updated_note["content"]["embeds"][0]["snapshotAssetId"], new_aid)
                self.assertIn(new_aid, updated_note["syncMeta"]["ocrAssetIds"])
                self.assertGreaterEqual(updated_note["syncMeta"]["rev"], 2)

                # Subsequent editor save_note with stale client syncMeta preserves new_aid in ocrAssetIds!
                stale_client_note = dict(note)
                stale_client_note["content"] = dict(updated_note["content"])
                stale_client_note["content"]["html"] += "<p>课后补充笔记</p>"
                api.save_note(stale_client_note)
                after_save = vm.get_note(note["id"])
                self.assertIn(new_aid, after_save["syncMeta"]["ocrAssetIds"])

                # Pruning orphan assets keeps BOTH old_aid (referenced in snapshot) and new_aid (live)!
                self.assertEqual(vm.prune_orphan_assets(), 0)
                self.assertTrue((vm.assets_dir / f"{old_aid}.rna").is_file())
                self.assertTrue((vm.assets_dir / f"{new_aid}.rna").is_file())
            finally:
                api.shutdown()


if __name__ == "__main__":
    unittest.main()
