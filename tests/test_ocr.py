"""Unit & integration tests for pure on-device `runnote/ocr_client.py` and auto-OCR worker."""

from __future__ import annotations

import base64
import io
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import pypdfium2 as pdfium

from runnote.api import RunNoteApi
from runnote.domains import offline_ai
from runnote.ocr_client import (
    MAX_OCR_FILE_BYTES,
    MAX_OCR_UPLOAD_BYTES,
    OcrClient,
    clear_session_cache,
    decode_data_url,
    get_ocr_public_config_dict,
    is_long_screenshot_bytes,
    is_pdf_bytes,
    make_tiny_png,
    migrate_ocr_config_dict,
    normalize_ocr_config_for_save,
    ocr_ping,
    ocr_recognize_bytes,
    ocr_recognize_data_url,
    parse_image_dimensions,
    prepare_image_for_ocr,
    recognize_pdf_zones,
)
from runnote.vault import VaultManager


class TestPureLocalOcrClient(unittest.TestCase):
    def setUp(self) -> None:
        clear_session_cache()
        offline_ai._ocr_provider_override = None

    def tearDown(self) -> None:
        offline_ai._ocr_provider_override = None

    def test_local_helpers_roi_crop_and_size_guards(self) -> None:
        self.assertEqual(MAX_OCR_FILE_BYTES, 15 * 1024 * 1024)
        self.assertEqual(MAX_OCR_UPLOAD_BYTES, MAX_OCR_FILE_BYTES)

        png = make_tiny_png(24, 18)
        self.assertEqual(parse_image_dimensions(png), (24, 18))
        self.assertFalse(is_pdf_bytes(png))
        self.assertTrue(is_pdf_bytes(b"%PDF-1.7\n1 0 obj\n%%EOF"))

        # ROI local crop via Pillow
        cropped_png, cropped_mime = prepare_image_for_ocr(png, mime="image/png", roi=(2, 3, 10, 8))
        self.assertEqual(cropped_mime, "image/png")
        self.assertEqual(parse_image_dimensions(cropped_png), (10, 8))

        # Invalid ROI types (booleans / malformed tuples) rejected cleanly
        for bad_roi in (True, False, [True, 0, 5, 5], "[true, 0, 5, 5]", (1, 2, 3), (-1, 0, 5, 5)):
            with self.assertRaises(ValueError):
                prepare_image_for_ocr(png, roi=bad_roi)  # type: ignore[arg-type]
            r_bad_roi = ocr_recognize_bytes(png, roi=bad_roi)  # type: ignore[arg-type]
            self.assertFalse(r_bad_roi["ok"])
            self.assertEqual(r_bad_roi["code"], "BAD_REQUEST")

        # 15 MiB payload limit
        r_over = ocr_recognize_bytes(b"\x00" * (MAX_OCR_UPLOAD_BYTES + 1))
        self.assertFalse(r_over["ok"])
        self.assertEqual(r_over["code"], "PAYLOAD_TOO_LARGE")
        self.assertEqual(r_over["error"], "文件体积过大")

        # Data URL decode + invalid data URL
        data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        dec, mime = decode_data_url(data_url)
        self.assertEqual(dec, png)
        self.assertEqual(mime, "image/png")
        r_inv = ocr_recognize_data_url("data:image/png;base64,%%%bad%%%")
        self.assertFalse(r_inv["ok"])
        self.assertEqual(r_inv["code"], "INVALID_IMAGE")

    def test_ocr_client_delegates_directly_to_offline_ai_and_pdf_zones(self) -> None:
        seen_dims: list[tuple[int, int] | None] = []

        def _fake_ocr(raw_b: bytes, mime: str) -> dict:
            seen_dims.append(parse_image_dimensions(raw_b))
            return {"ok": True, "text": f"LOCAL_OCR_{len(seen_dims)}", "lines": [{"text": "ok"}], "elapsedMs": 2}

        offline_ai._ocr_provider_override = _fake_ocr
        cli = OcrClient()
        self.assertEqual(cli.ping()["statusText"], "已就绪")
        self.assertEqual(ocr_ping()["statusText"], "已就绪")

        png = make_tiny_png(30, 20)
        res = cli.recognize_bytes(png, roi="4,5,12,10", fmt="json")
        self.assertTrue(res["ok"])
        self.assertEqual(res["text"], "LOCAL_OCR_1")
        self.assertEqual(res["format"], "json")
        self.assertEqual(seen_dims[-1], (12, 10))

        # recognize_pdf_zones renders via pypdfium2 and crops header / main / footer locally
        doc = pdfium.PdfDocument.new()
        doc.new_page(595, 842)
        doc.new_page(595, 842)
        buf = io.BytesIO()
        doc.save(buf)
        doc.close()

        z_res = cli.recognize_pdf_zones(
            buf.getvalue(),
            pages="1-2",
            z_header=(0.05, 0.02, 0.90, 0.08),
            z_main=(0.05, 0.12, 0.90, 0.76),
            z_footer=(0.05, 0.90, 0.90, 0.08),
        )
        self.assertTrue(z_res["ok"], z_res)
        self.assertEqual(z_res["processedPages"], 2)
        self.assertEqual(z_res["activeZoneCount"], 3)
        self.assertIn("LOCAL_OCR_", z_res["main"]["text"])
        self.assertIn("zones", z_res)

        # Config migration & normalization helpers
        mig, changed = migrate_ocr_config_dict({"mode": "custom", "host": "10.0.0.2", "port": 9000, "autoIndex": False})
        self.assertTrue(changed)
        self.assertEqual(mig, {"mode": "offline", "autoIndex": False})
        self.assertEqual(
            get_ocr_public_config_dict(mig),
            {"mode": "offline", "autoIndex": False, "configured": True, "statusText": "已就绪"},
        )
        self.assertEqual(normalize_ocr_config_for_save(mig, auto_index=True), {"mode": "offline", "autoIndex": True})

    def test_long_screenshot_detection_and_serialized_auto_ocr_queue(self) -> None:
        def _fake_png_header(w: int, h: int) -> bytes:
            ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
            return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr

        self.assertEqual(parse_image_dimensions(_fake_png_header(1080, 3600)), (1080, 3600))
        self.assertTrue(is_long_screenshot_bytes(_fake_png_header(1080, 3600)))
        self.assertFalse(is_long_screenshot_bytes(_fake_png_header(1920, 1080)))
        self.assertFalse(is_long_screenshot_bytes(_fake_png_header(800, 2400)))

        # JPEG with EXIF Orientation=6 rotates to 1080x3600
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

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            vm = VaultManager(
                data_dir=Path(tmp) / "vault",
                kdf_params={"time_cost": 1, "memory_cost": 8192, "parallelism": 1, "hash_len": 32},
            )
            vm.init_vault("local")
            api = RunNoteApi(vm)
            try:
                note, _ = vm.create_note({"type": "text", "title": "队列测试", "content": {"html": "<p></p>", "embeds": []}})

                # Long screenshot requested with fmt="markdown" auto-falls back to fmt="text"
                long_png_url = "data:image/png;base64," + base64.b64encode(_fake_png_header(1000, 3200)).decode()
                with mock.patch("runnote.domains.ai_services_api.ocr_recognize_bytes", return_value={"ok": True, "text": "长图文本", "elapsedMs": 10}) as m_rec:
                    res_long = api.ocr_recognize_data_url(long_png_url, note["id"], False, "markdown")
                    self.assertTrue(res_long["ok"])
                    self.assertEqual(res_long["format"], "text")
                    self.assertEqual(m_rec.call_args.kwargs["fmt"], "text")

                # PDF requested with fmt="markdown" keeps fmt="markdown"
                pdf_url = "data:application/pdf;base64," + base64.b64encode(b"%PDF-1.7\n1 0 obj\n%%EOF").decode()
                with mock.patch("runnote.domains.ai_services_api.ocr_recognize_bytes", return_value={"ok": True, "text": "| A | B |\n| --- | --- |\n| 1 | 2 |", "elapsedMs": 15}) as m_pdf:
                    res_pdf = api.ocr_recognize_data_url(pdf_url, note["id"], False, "markdown")
                    self.assertTrue(res_pdf["ok"])
                    self.assertEqual(res_pdf["format"], "markdown")
                    self.assertEqual(m_pdf.call_args.kwargs["fmt"], "markdown")

                # Serialized 1-worker auto-index queue: peak concurrency strictly == 1
                active = 0
                peak = 0
                seen: list[str] = []
                mu = threading.Lock()
                done_ev = threading.Event()

                def _slow_ocr(raw_b, **_kw):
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

                with mock.patch("runnote.domains.ai_services_api.ocr_recognize_bytes", side_effect=_slow_ocr):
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

    def test_auto_ocr_enqueue_deduplication(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            vm = VaultManager(
                data_dir=Path(tmpdir) / "RunNoteConfig",
                kdf_params={"time_cost": 1, "memory_cost": 8192, "parallelism": 1, "hash_len": 32},
            )
            vm.init_vault("local")
            api = RunNoteApi(vm)
            try:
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
            finally:
                api.shutdown()


if __name__ == "__main__":
    unittest.main()
