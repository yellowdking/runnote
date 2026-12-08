"""Comprehensive regression suite for RunNote Desktop v4.3.0 — Unified Six-Module Upgrade."""

from __future__ import annotations

import base64
import hashlib
import io
import math
import os
import struct
import sys
import tarfile
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import (
    OcrLayoutApiMixin,
    RunNoteApi,
    SemanticVisionApiMixin,
    SketchSmartApiMixin,
    TtsApiMixin,
    VideoNotesApiMixin,
    VoicePlusApiMixin,
)
from runnote.crypto import KIND_INDEX, decrypt_json
from runnote.domains import (
    attachment_block_registry,
    offline_ai,
    ocr_layout_api,
    semantic_vision,
    sketch_smart_api,
    tts_api,
    video_notes_api,
    voice_plus_api,
)
from runnote.domains.note_export_render import render_note_long_pil, slice_long_image_to_a4_pages
from runnote.qr_codec import collect_note_asset_ids
from runnote.vault import VaultManager

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}

EXPECTED_IOS_VENDORED_SHA256 = {
    "web/styles/tokens.css": "A8A4D6080933824FF494207F6CA331D183ED68A27383B24D002E2B6A9474E900",
    "web/styles/editors.css": "4E3DD6353EA01DE4C30298F6724B7B5FEC8A857C28FF7390C6A43A1EEA036C5E",
    "web/js/icons.js": "1DAA08CD1665F23D9FB0790A0DD015B166D0A3CD89CC1D5026FEC4EBD649DB1B",
    "web/js/editors/sketch-editor.js": "650175874C9D33BB70B3618948DCCF58034E39E7FE4F9E531C29E0B528802BAA",
    "web/js/editors/mindmap-editor.js": "BC4A09B65DB153A33649C3C6DDBA37F8D3D69214CB73A9284C731D84811ED44B",
    "web/js/editors/topology-editor.js": "F3F5C5C6112EAFC2EDF1577F09EFEF1AD95735EF0E579ABA5AD9F8C1FDD8E7E9",
}


def _make_noisy_speech_wav(sample_rate: int = 16000, duration_sec: float = 1.2) -> bytes:
    n = int(sample_rate * duration_sec)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        pcm = bytearray()
        for i in range(n):
            t = i / sample_rate
            noise = (((i * 1103515245 + 12345) & 0x7FFFFFFF) / 2147483647.0 - 0.5) * 0.14
            voice = math.sin(2.0 * math.pi * 320.0 * t) * 0.55 if (0.25 <= t <= 0.55 or 0.75 <= t <= 1.05) else 0.0
            s = max(-1.0, min(1.0, voice + noise))
            pcm.extend(struct.pack("<h", int(round(s * 32767))))
        wf.writeframes(bytes(pcm))
    return buf.getvalue()


def _png_data_url(im: Image.Image) -> tuple[bytes, str]:
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    raw = buf.getvalue()
    return raw, "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


def _make_scene_png(kind: str) -> tuple[bytes, str]:
    im = Image.new("RGB", (200, 140), (255, 255, 255))
    d = ImageDraw.Draw(im)
    if kind == "sky_ocean":
        d.rectangle((0, 0, 200, 80), fill=(52, 148, 235))
        d.rectangle((0, 80, 200, 140), fill=(18, 92, 178))
    elif kind == "foliage":
        d.rectangle((0, 0, 200, 140), fill=(48, 148, 66))
        for i in range(0, 200, 20):
            d.ellipse((i, 20, i + 30, 90), fill=(34, 120, 48))
    elif kind == "dark_code":
        d.rectangle((0, 0, 200, 140), fill=(20, 24, 28))
        for y in range(16, 124, 12):
            d.line([(18, y), (64 + (y * 3) % 95, y)], fill=(115, 218, 178), width=2)
            d.line([(72, y + 4), (150, y + 4)], fill=(130, 175, 240), width=1)
    elif kind == "whiteboard":
        d.rectangle((0, 0, 200, 140), fill=(250, 250, 248))
        d.rectangle((22, 26, 86, 74), outline=(45, 55, 52), width=3)
        d.ellipse((116, 28, 178, 76), outline=(45, 55, 52), width=3)
        d.line([(86, 50), (116, 50)], fill=(45, 55, 52), width=3)
    elif kind == "red_stamp":
        d.rectangle((0, 0, 200, 140), fill=(252, 251, 248))
        for y in range(20, 96, 14):
            d.line([(24, y), (168, y)], fill=(180, 184, 182), width=1)
        d.ellipse((118, 68, 174, 124), outline=(218, 32, 36), width=5)
        d.ellipse((130, 80, 162, 112), fill=(222, 38, 42))
    return _png_data_url(im)


def _make_synthetic_mp4_bytes(duration_ms: int = 2400) -> bytes:
    """Generate a synthetic `.mp4` with keyframe + 16kHz audio using `PyAV` if installed, else ISO-BMFF `ftyp+moov/mvhd+mdat`."""
    try:
        import av  # type: ignore
        import numpy as np  # type: ignore

        buf = io.BytesIO()
        with av.open(buf, mode="w", format="mp4") as out:
            v_stream = out.add_stream("mpeg4", rate=10)
            v_stream.width = 320
            v_stream.height = 180
            v_stream.pix_fmt = "yuv420p"

            a_stream = out.add_stream("aac", rate=16000)
            a_stream.layout = "mono"

            n_frames = max(4, int(round((duration_ms / 1000.0) * 10)))
            for fi in range(n_frames):
                rgb = np.zeros((180, 320, 3), dtype=np.uint8)
                rgb[:, :, 0] = 44
                rgb[:, :, 1] = 138
                rgb[:, :, 2] = 196
                vf = av.VideoFrame.from_ndarray(rgb, format="rgb24")
                for pkt in v_stream.encode(vf):
                    out.mux(pkt)
            for pkt in v_stream.encode():
                out.mux(pkt)

            total_samples = int(16000 * (duration_ms / 1000.0))
            t = np.arange(total_samples, dtype=np.float32) / 16000.0
            pcm = (np.sin(2.0 * math.pi * 440.0 * t) * 0.35).reshape(1, -1)
            af = av.AudioFrame.from_ndarray(pcm, format="fltp", layout="mono")
            af.sample_rate = 16000
            for pkt in a_stream.encode(af):
                out.mux(pkt)
            for pkt in a_stream.encode():
                out.mux(pkt)
        return buf.getvalue()
    except Exception:
        def _box(btype: bytes, payload: bytes) -> bytes:
            return struct.pack(">I4s", 8 + len(payload), btype) + payload

        ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
        timescale = 1000
        mvhd_payload = (
            b"\x00\x00\x00\x00"  # version 0 + flags
            + struct.pack(">IIII", 0, 0, timescale, int(duration_ms))
            + struct.pack(">IH10s", 0x00010000, 0x0100, b"\x00" * 10)
            + b"\x00" * 36
            + b"\x00" * 24
            + struct.pack(">I", 2)
        )
        moov = _box(b"moov", _box(b"mvhd", mvhd_payload))
        frame_im = Image.new("RGB", (320, 180), (44, 138, 196))
        ImageDraw.Draw(frame_im).rectangle((40, 40, 280, 140), outline=(252, 251, 248), width=4)
        jbuf = io.BytesIO()
        frame_im.save(jbuf, format="JPEG", quality=88)
        wav_bytes = _make_noisy_speech_wav(16000, duration_ms / 1000.0)
        mdat = _box(b"mdat", jbuf.getvalue() + b"\x00\x00\x00\x00" + wav_bytes)
        return ftyp + moov + mdat


class V430SixModulesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name).resolve()
        self.vm = VaultManager(self.root / "RunNoteConfig", kdf_params=FAST_KDF)
        self.vm.init_vault("password", "DesktopV430!")
        self.api = RunNoteApi(self.vm)

    def tearDown(self) -> None:
        offline_ai._ocr_provider_override = None
        offline_ai._asr_provider_override = None
        offline_ai._mt_factory_override = None
        voice_plus_api._diarizer_override = None
        voice_plus_api._denoiser_override = None
        tts_api._tts_override = None
        video_notes_api._video_probe_override = None
        self.api.shutdown()
        self._tmp.cleanup()

    def test_01_sensevoice_provisioner_speaker_diarization_and_speech_denoising(self) -> None:
        # 1. Verify ensure_offline_models provisions SenseVoice, Pyannote, 3D-Speaker, GTCRN, and ONLY 8 Kokoro TTS files
        def _make_tar_bz2(entries: dict[str, bytes]) -> bytes:
            b = io.BytesIO()
            with tarfile.open(fileobj=b, mode="w:bz2") as tf:
                for path_str, data in entries.items():
                    ti = tarfile.TarInfo(name=path_str)
                    ti.size = len(data)
                    tf.addfile(ti, io.BytesIO(data))
            return b.getvalue()

        sv_tar = _make_tar_bz2({
            "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/model.int8.onnx": b"SV_ONNX",
            "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/tokens.txt": b"<blk> 0\n",
        })
        pyannote_tar = _make_tar_bz2({
            "sherpa-onnx-pyannote-segmentation-3-0/model.int8.onnx": b"SEG_INT8",
        })
        kokoro_entries = {f"kokoro-int8-multi-lang-v1_0/{fn}": f"KOKORO_{fn}".encode() for fn in offline_ai.TTS_FILES}
        kokoro_entries["kokoro-int8-multi-lang-v1_0/espeak-ng-data/phontab"] = b"FORBIDDEN_ESPEAK"
        kokoro_entries["kokoro-int8-multi-lang-v1_0/dict/hmm_model.utf8"] = b"FORBIDDEN_DICT"
        kokoro_tar = _make_tar_bz2(kokoro_entries)

        def _fake_urlopen(req, timeout=60):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "sense-voice" in url:
                return io.BytesIO(sv_tar)
            if "pyannote-segmentation" in url:
                return io.BytesIO(pyannote_tar)
            if "kokoro-int8-multi-lang" in url:
                return io.BytesIO(kokoro_tar)
            return io.BytesIO(f"BIN_{url.rsplit('/', 1)[-1]}".encode())

        mdir = self.root / "models_v430"
        with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            offline_ai.ensure_offline_models(mdir)

        self.assertTrue(offline_ai.offline_models_ready(mdir))
        self.assertTrue(offline_ai.diarization_models_ready(mdir))
        self.assertTrue(offline_ai.denoiser_models_ready(mdir))
        self.assertTrue(offline_ai.tts_models_ready(mdir))
        self.assertFalse((mdir / "tts" / "espeak-ng-data").exists())
        self.assertFalse((mdir / "tts" / "dict").exists())
        self.assertEqual(len(list((mdir / "tts").iterdir())), 8)

        # Verify _get_asr_engine prefers OfflineRecognizer.from_sense_voice(..., use_itn=True)
        fake_rec = mock.MagicMock()
        fake_from_sv = mock.MagicMock(return_value=fake_rec)
        fake_sherpa = types.SimpleNamespace(
            OfflineRecognizer=types.SimpleNamespace(from_sense_voice=fake_from_sv, from_paraformer=mock.MagicMock()),
        )
        with mock.patch.dict(sys.modules, {"sherpa_onnx": fake_sherpa}):
            offline_ai.unload_offline_models()
            rec_out, _vad = offline_ai._get_asr_engine(mdir)
            self.assertIs(rec_out, fake_rec)
            fake_from_sv.assert_called_once()
            self.assertTrue(fake_from_sv.call_args.kwargs.get("use_itn"))

        # 2. Multi-speaker diarization assigning 说话人 1 / 说话人 2
        self.api.voice_save_config(mode="offline")
        noisy_wav = _make_noisy_speech_wav(16000, 1.2)
        wav_aid, _ = self.vm.save_asset_bytes(noisy_wav, mime="audio/wav")

        offline_ai._asr_provider_override = lambda _samples, _sr: (
            "第一阶段进度正常我们下午评审接口",
            [
                {"start": 0.10, "end": 0.55, "text": "第一阶段进度正常"},
                {"start": 0.65, "end": 1.15, "text": "我们下午评审接口"},
            ],
        )
        voice_plus_api._diarizer_override = lambda _samples, _sr: [
            types.SimpleNamespace(start=0.05, end=0.58, speaker=7),
            types.SimpleNamespace(start=0.62, end=1.18, speaker=3),
        ]

        tr_res = self.api.voice_transcribe_asset(wav_aid, offset_ms=1000, lang="zh")
        self.assertTrue(tr_res["ok"], tr_res)
        self.assertEqual(len(tr_res["segments"]), 2)
        self.assertEqual(tr_res["segments"][0]["speaker"], "说话人 1")
        self.assertEqual(tr_res["segments"][0]["speakerId"], 1)
        self.assertEqual(tr_res["segments"][0]["startMs"], 1100)
        self.assertEqual(tr_res["segments"][1]["speaker"], "说话人 2")
        self.assertEqual(tr_res["segments"][1]["speakerId"], 2)

        # 3. Speech Denoising (GTCRN mock + spectral gate fallback)
        den_fb = self.api.denoise_voice_asset(wav_aid)
        self.assertTrue(den_fb["ok"], den_fb)
        self.assertEqual(den_fb["mime"], "audio/wav")
        self.assertAlmostEqual(den_fb["durationMs"], 1200, delta=60)
        clean_wav_bytes, stored_mime = self.vm.get_asset_bytes(den_fb["assetId"])
        self.assertEqual(stored_mime, "audio/wav")
        self.assertEqual(clean_wav_bytes[:4], b"RIFF")

        voice_plus_api._denoiser_override = lambda smp, sr: ([s * 0.5 for s in smp], sr)
        den_ov = self.api.denoise_voice_asset(wav_aid)
        self.assertTrue(den_ov["ok"], den_ov)
        self.assertNotEqual(den_ov["assetId"], wav_aid)

    def test_02_layout_aware_ocr_table_reconstruction_and_math_formulas(self) -> None:
        # 1. Formula recognition & LaTeX normalization
        self.assertEqual(ocr_layout_api.formula_to_latex("E = mc²"), "$E = mc^{2}$")
        self.assertEqual(ocr_layout_api.formula_to_latex("x₁ + x₂ ≤ √(a² + b²)", display=True), r"$$x_{1} + x_{2} \le \sqrt{a^{2} + b^{2}}$$")
        ltx_frac = ocr_layout_api.formula_to_latex("y = (a+b)/(c+d) ± α/β")
        self.assertIn(r"\frac{a+b}{c+d}", ltx_frac)
        self.assertIn(r"\pm", ltx_frac)
        self.assertIn(r"\alpha", ltx_frac)
        self.assertFalse(ocr_layout_api.is_math_formula_text("发布日期 2026/12/07 正常归档"))

        # 2. Multi-row / multi-column table + standalone formula reconstruction
        sample_boxes = [
            {"text": "模块名称", "x": 0.08, "y": 0.10, "w": 0.20, "h": 0.05},
            {"text": "延迟指标", "x": 0.42, "y": 0.10, "w": 0.18, "h": 0.05},
            {"text": "准确率", "x": 0.74, "y": 0.10, "w": 0.16, "h": 0.05},
            {"text": "离线语音", "x": 0.08, "y": 0.20, "w": 0.20, "h": 0.05},
            {"text": "38ms", "x": 0.42, "y": 0.20, "w": 0.14, "h": 0.05},
            {"text": "98.6%", "x": 0.74, "y": 0.20, "w": 0.14, "h": 0.05},
            {"text": "版面识表", "x": 0.08, "y": 0.30, "w": 0.20, "h": 0.05},
            {"text": "25ms", "x": 0.42, "y": 0.30, "w": 0.14, "h": 0.05},
            {"text": "x² + y² ≤ 1", "x": 0.74, "y": 0.30, "w": 0.18, "h": 0.05},
            {"text": "∑ xᵢ = √(n)/2", "x": 0.10, "y": 0.48, "w": 0.55, "h": 0.06},
        ]
        # Draw ruled grid image to exercise Pillow ruled-line detector too
        grid_im = Image.new("RGB", (400, 260), (255, 255, 255))
        gd = ImageDraw.Draw(grid_im)
        for vx in (24, 150, 275, 380):
            gd.line([(vx, 18), (vx, 160)], fill=(30, 30, 30), width=2)
        for hy in (18, 65, 112, 160):
            gd.line([(24, hy), (380, hy)], fill=(30, 30, 30), width=2)
        grid_png, grid_url = _png_data_url(grid_im)

        offline_ai._ocr_provider_override = lambda _b, _m: {
            "ok": True,
            "text": "模块名称 延迟指标 准确率",
            "lines": [{"text": "模块名称 延迟指标 准确率"}],
            "boxes": sample_boxes,
            "width": 400,
            "height": 260,
        }
        res = self.api.ocr_recognize_structured(data_url=grid_url)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["hasTable"])
        self.assertIn('<table class="rn-table">', res["tableHtml"])
        self.assertIn("<th>模块名称</th>", res["tableHtml"])
        self.assertIn("<td>离线语音</td>", res["tableHtml"])
        self.assertIn("| 模块名称 | 延迟指标 | 准确率 |", res["tableMarkdown"])
        self.assertIn("| --- | --- | --- |", res["tableMarkdown"])
        self.assertGreaterEqual(len(res["formulas"]), 2)
        self.assertTrue(any(r"\sum" in f["latex"] and r"\sqrt" in f["latex"] for f in res["formulas"]))

    def test_03_offline_kokoro_tts_wav_synthesis_and_speed_scaling(self) -> None:
        def _fake_kokoro_synth(chunk: str, sid: int, speed: float):
            sr = 24000
            dur = max(0.15, (len(chunk) * 0.05) / max(0.5, speed))
            n = int(round(sr * dur))
            samples = [math.sin(2.0 * math.pi * 220.0 * (i / sr)) * 0.3 for i in range(n)]
            return samples, sr

        tts_api._tts_override = _fake_kokoro_synth
        r_norm = self.api.tts_speak_text("润记支持本地自然语音朗读。English mixed speech works smoothly.", speed=1.0, sid=18)
        self.assertTrue(r_norm["ok"], r_norm)
        self.assertTrue(r_norm["audioDataUrl"].startswith("data:audio/wav;base64,"))
        wav_raw = base64.b64decode(r_norm["audioDataUrl"].split(",", 1)[1])
        self.assertEqual(wav_raw[:4], b"RIFF")
        self.assertEqual(wav_raw[8:12], b"WAVE")

        r_fast = self.api.tts_speak_text("润记支持本地自然语音朗读。English mixed speech works smoothly.", speed=1.5, sid=18)
        self.assertTrue(r_fast["ok"], r_fast)
        self.assertLess(r_fast["durationMs"], r_norm["durationMs"])

        # Verify real Kokoro OfflineTtsConfig wiring (lexicon + rule_fsts) & unload_offline_models
        tts_api._tts_override = None
        mdir = self.root / "tts_models"
        (mdir / "tts").mkdir(parents=True, exist_ok=True)
        for fn in offline_ai.TTS_FILES:
            (mdir / "tts" / fn).write_bytes(b"TTS_WEIGHT")

        captured_cfgs: list[object] = []

        class _FakeOfflineTts:
            sample_rate = 24000

            def __init__(self, cfg):
                captured_cfgs.append(cfg)

            def generate(self, text, sid=18, speed=1.0):
                return types.SimpleNamespace(samples=[0.1, -0.1] * 1200, sample_rate=24000)

        fake_sherpa_tts = types.SimpleNamespace(
            OfflineTtsKokoroModelConfig=lambda **kw: types.SimpleNamespace(**kw),
            OfflineTtsModelConfig=lambda **kw: types.SimpleNamespace(**kw),
            OfflineTtsConfig=lambda **kw: types.SimpleNamespace(**kw),
            OfflineTts=_FakeOfflineTts,
        )
        with (
            mock.patch.dict(os.environ, {"RUNNOTE_MODELS_DIR": str(mdir)}),
            mock.patch.dict(sys.modules, {"sherpa_onnx": fake_sherpa_tts}),
        ):
            res_eng = self.api.tts_speak_text("测试引擎配置加载", speed=1.25, sid=18)
            self.assertTrue(res_eng["ok"], res_eng)
            self.assertEqual(len(captured_cfgs), 1)
            cfg0 = captured_cfgs[0]
            self.assertIn("lexicon-us-en.txt", cfg0.model.kokoro.lexicon)
            self.assertIn("lexicon-zh.txt", cfg0.model.kokoro.lexicon)
            self.assertIn("phone-zh.fst", cfg0.rule_fsts)
            self.assertIn("date-zh.fst", cfg0.rule_fsts)
            self.assertIn("number-zh.fst", cfg0.rule_fsts)
            offline_ai.unload_offline_models()
            self.assertIsNone(tts_api._tts_cache["engine"])

    def test_04_multimodal_zero_text_photo_search_encryption_lock_and_related_notes(self) -> None:
        scenes = {
            "sky_ocean": ("海岛旅拍无字图", ("蓝天", "ocean")),
            "foliage": ("植物园标本无字图", ("绿植", "foliage")),
            "dark_code": ("终端排障无字图", ("代码", "terminal")),
            "whiteboard": ("架构脑暴无字图", ("白板", "diagram")),
            "red_stamp": ("签署归档无字图", ("红章", "stamp")),
        }
        note_ids: dict[str, str] = {}
        for key, (title, _queries) in scenes.items():
            _raw, url = _make_scene_png(key)
            saved_asset = self.api.save_asset(url, "image/png")
            aid = saved_asset["assetId"]
            created = self.api.create_note({
                "type": "text",
                "title": title,
                "content": {
                    "html": f'<figure class="text-image-wrap rn-image-block" data-asset-id="{aid}"><img data-asset-id="{aid}" alt="图片" /></figure>',
                    "markdown": f"![图片](asset://{aid})",
                    "embeds": [],
                },
            })["note"]
            note_ids[key] = created["id"]

        # Zero OCR text on every photo note, yet `image_semantic` (`搜图`) finds each scene in ZH & EN!
        for key, (_title, queries) in scenes.items():
            expected_nid = note_ids[key]
            for q in queries:
                hits = self.api.search_notes(q, "image_semantic")["results"]
                hit_ids = [h["id"] for h in hits]
                self.assertIn(expected_nid, hit_ids, f"Query {q!r} missed {key}: {hits}")
                matched = next(h for h in hits if h["id"] == expected_nid)
                self.assertEqual(matched["matchSource"], "image_semantic")

        # Verify visual_tags_cache.enc is encrypted with KIND_INDEX / file_id="visual_tags_cache" & zero plaintext on disk
        vcache_path = self.vm.data_dir / "visual_tags_cache.enc"
        self.assertTrue(vcache_path.is_file())
        raw_enc = vcache_path.read_bytes()
        for forbidden_plain in (b"ocean", b"foliage", b"whiteboard", b"terminal", "蓝天".encode("utf-8"), "红章".encode("utf-8")):
            self.assertNotIn(forbidden_plain, raw_enc)
        dec_payload = decrypt_json(raw_enc, self.vm._dek, expected_kind=KIND_INDEX, file_id="visual_tags_cache")
        self.assertIn("assets", dec_payload)
        self.assertGreaterEqual(len(dec_payload["assets"]), 5)

        # Per-note privacy lock masks visual tags immediately
        stamp_nid = note_ids["red_stamp"]
        self.assertTrue(self.api.set_note_lock(stamp_nid, "StampLock#9", biometric_allowed=False)["ok"])
        self.assertTrue(self.api.relock_note(stamp_nid)["ok"])
        self.assertEqual([h["id"] for h in self.api.search_notes("红章", "image_semantic")["results"]], [])
        self.assertEqual([h["id"] for h in self.api.search_notes("stamp", "all")["results"]], [])
        self.assertNotIn(stamp_nid, {h["id"] for h in self.api.search_notes("", "image_semantic")["results"]})

        # Unlocking note restores visual search; locking vault wipes visual RAM cache
        self.assertTrue(self.api.unlock_note(stamp_nid, passcode="StampLock#9")["ok"])
        self.assertIn(stamp_nid, [h["id"] for h in self.api.search_notes("红章", "image_semantic")["results"]])

        self.assertTrue(self.api.lock_vault()["ok"])
        self.assertEqual(self.vm._fts._visual_cache, {})
        self.assertEqual(self.vm._fts._docs, {})
        self.assertTrue(self.api.unlock_vault("DesktopV430!")["ok"])
        # Note starts relocked after vault unlock -> still zero visual leak!
        self.assertEqual([h["id"] for h in self.api.search_notes("红章", "image_semantic")["results"]], [])

        # Semantic Related Notes (`get_related_notes`) excludes linked & locked notes
        n_base = self.api.create_note({
            "type": "text",
            "title": "分布式存储共识协议设计",
            "tags": ["架构", "存储"],
            "content": {"html": "<p>讨论 Raft 日志复制、快照压缩与仲裁选举延迟优化。</p>", "embeds": []},
        })["note"]
        n_rel = self.api.create_note({
            "type": "text",
            "title": "Raft 选举超时与日志快照调优",
            "tags": ["存储"],
            "content": {"html": "<p>分析分布式存储节点仲裁选举与快照压缩吞吐表现。</p>", "embeds": []},
        })["note"]
        n_linked = self.api.create_note({
            "type": "text",
            "title": "已显式关联的存储节点手册",
            "tags": ["架构", "存储"],
            "content": {"html": "<p>Raft 日志复制与仲裁选举配置手册。</p>", "embeds": []},
        })["note"]
        n_locked_sim = self.api.create_note({
            "type": "text",
            "title": "私密 Raft 故障复盘",
            "tags": ["架构", "存储"],
            "content": {"html": "<p>Raft 日志复制与快照压缩线上事故细节。</p>", "embeds": []},
        })["note"]
        self.assertTrue(self.api.set_note_lock(n_locked_sim["id"], "RaftSecret#1")["ok"])
        self.assertTrue(self.api.relock_note(n_locked_sim["id"])["ok"])

        # Add explicit outgoing wikilink from n_base -> n_linked
        n_base["content"]["html"] = (
            f'<p>讨论 Raft 日志复制、快照压缩与仲裁选举延迟优化。'
            f'<a class="rn-wikilink" data-note-id="{n_linked["id"]}" data-note-title="{n_linked["title"]}">[[{n_linked["title"]}]]</a></p>'
        )
        n_base["content"]["markdown"] = f"讨论 Raft 日志复制、快照压缩与仲裁选举延迟优化。[[{n_linked['id']}|{n_linked['title']}]]"
        self.api.save_note(n_base)

        rel_res = self.api.get_related_notes(n_base["id"], limit=4)
        self.assertTrue(rel_res["ok"], rel_res)
        rel_ids = [r["id"] for r in rel_res["related"]]
        self.assertIn(n_rel["id"], rel_ids)
        self.assertNotIn(n_base["id"], rel_ids)
        self.assertNotIn(n_linked["id"], rel_ids)
        self.assertNotIn(n_locked_sim["id"], rel_ids)
        # Asking for related notes of a locked note returns empty list
        self.assertEqual(self.api.get_related_notes(n_locked_sim["id"])["related"], [])

    def test_05_sketch_shape_beautification_and_handwriting_recognition(self) -> None:
        # 1. Wobbly line
        wobbly_line = {
            "id": "st-line", "tool": "pen", "color": "#4B8B78", "width": 4,
            "points": [[20 + i * 8, 50 + math.sin(i) * 1.8, 1.0] for i in range(20)],
        }
        # 2. Wobbly circle
        wobbly_circle = {
            "id": "st-circ", "tool": "pen", "color": "ink", "width": 3,
            "points": [
                [200 + (60 + math.sin(i * 1.7) * 2.5) * math.cos(2 * math.pi * i / 40),
                 200 + (58 + math.cos(i * 1.3) * 2.5) * math.sin(2 * math.pi * i / 40), 1.0]
                for i in range(41)
            ],
        }
        # 3. Wobbly rectangle
        rect_pts = (
            [[320 + i * 10, 80 + (i % 2) * 1.5, 1.0] for i in range(13)]
            + [[440 + (i % 2) * 1.5, 80 + i * 8, 1.0] for i in range(11)]
            + [[440 - i * 10, 160 - (i % 2) * 1.5, 1.0] for i in range(13)]
            + [[320 - (i % 2) * 1.5, 160 - i * 8, 1.0] for i in range(11)]
        )
        wobbly_rect = {"id": "st-rect", "tool": "pen", "color": "#C88A52", "width": 5, "points": rect_pts}
        # 4. Wobbly triangle
        tri_verts = [(100.0, 320.0), (200.0, 320.0), (150.0, 230.0), (100.0, 320.0)]
        tri_pts = []
        for idx in range(3):
            x0, y0 = tri_verts[idx]
            x1, y1 = tri_verts[idx + 1]
            for s in range(12):
                t = s / 12.0
                tri_pts.append([x0 + (x1 - x0) * t + (s % 2) * 1.2, y0 + (y1 - y0) * t - (s % 2) * 1.2, 1.0])
        tri_pts.append([100.0, 320.0, 1.0])
        wobbly_tri = {"id": "st-tri", "tool": "pen", "color": "#4E7FA8", "width": 4, "points": tri_pts}
        # 5. Open multi-wave cursive handwriting stroke (must stay untouched!)
        handwriting = {
            "id": "st-hw", "tool": "pen", "color": "ink", "width": 3,
            "points": [[50 + i * 4, 420 + math.sin(i * 0.75) * 28, 0.9] for i in range(45)],
        }

        res = self.api.beautify_sketch_strokes([wobbly_line, wobbly_circle, wobbly_rect, wobbly_tri, handwriting])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["convertedCount"], 4)
        by_id = {s["id"]: s for s in res["strokes"]}
        self.assertEqual(by_id["st-line"]["shapeHint"], "line")
        self.assertEqual(by_id["st-line"]["color"], "#4B8B78")
        self.assertEqual(by_id["st-circ"]["shapeHint"], "ellipse")
        self.assertEqual(by_id["st-rect"]["shapeHint"], "rect")
        self.assertEqual(by_id["st-tri"]["shapeHint"], "triangle")
        self.assertNotIn("shapeHint", by_id["st-hw"])
        self.assertEqual(by_id["st-hw"]["points"][3][0], handwriting["points"][3][0])

        # Sketch handwriting OCR & privacy lock guard
        sk_note = self.api.create_note({
            "type": "sketch",
            "title": "手写草稿",
            "content": {"background": "dot", "viewport": {"x": 0, "y": 0, "zoom": 1}, "strokes": [handwriting], "shapes": []},
        })["note"]
        offline_ai._ocr_provider_override = lambda png_b, _m: {
            "ok": png_b[:8] == b"\x89PNG\r\n\x1a\n",
            "text": "手写识别测试通过",
            "lines": [{"text": "手写识别测试通过"}],
        }
        hw_res = self.api.recognize_sketch_handwriting(sk_note["id"])
        self.assertTrue(hw_res["ok"], hw_res)
        self.assertEqual(hw_res["text"], "手写识别测试通过")

        self.assertTrue(self.api.set_note_lock(sk_note["id"], "SketchLock#5")["ok"])
        self.assertTrue(self.api.relock_note(sk_note["id"])["ok"])
        self.assertEqual(self.api.recognize_sketch_handwriting(sk_note["id"])["code"], "NOTE_LOCKED")

    def test_06_inline_video_attachment_poster_markers_subtitles_fts_sync_and_pdf_export(self) -> None:
        mp4_bytes = _make_synthetic_mp4_bytes(2400)
        mp4_url = "data:video/mp4;base64," + base64.b64encode(mp4_bytes).decode("ascii")

        imp = self.api.import_video_attachment(data_url=mp4_url, file_name="架构演示.mp4")
        self.assertTrue(imp["ok"], imp)
        self.assertEqual(imp["mime"], "video/mp4")
        self.assertGreaterEqual(imp["durationMs"], 1800)
        self.assertEqual(len(imp["assetId"]), 64)
        self.assertEqual(len(imp["posterAssetId"]), 64)
        poster_raw, poster_mime = self.vm.get_asset_bytes(imp["posterAssetId"])
        self.assertEqual(poster_mime, "image/jpeg")
        self.assertEqual(poster_raw[:2], b"\xff\xd8")

        # Extract offline speaker-diarized video subtitles
        offline_ai._asr_provider_override = lambda _smp, _sr: (
            "演示核心加密模块架构",
            [{"start": 0.2, "end": 1.8, "text": "演示核心加密模块架构 VIDEO_SUB_TOKEN_99"}],
        )
        voice_plus_api._diarizer_override = lambda _smp, _sr: [{"start": 0.1, "end": 2.0, "speaker": 0}]
        subs = self.api.extract_video_subtitles(imp["assetId"], diarize=True)
        self.assertTrue(subs["ok"], subs)
        self.assertIn("VIDEO_SUB_TOKEN_99", subs["segments"][0]["text"])
        self.assertEqual(subs["segments"][0]["speaker"], "说话人 1")

        vid_entry = {
            **imp,
            "markers": [{"id": "mk-1", "timestampMs": 1200, "text": "关键帧打点 MARKER_TOKEN_77"}],
            "transcript": subs["segments"][0]["text"],
            "segments": subs["segments"],
        }
        v_note = self.api.create_note({
            "type": "text",
            "title": "含视频与表格公式的综合笔记",
            "tags": ["演示"],
            "content": {
                "html": (
                    '<table class="rn-table"><thead><tr><th>组件</th><th>耗时</th></tr></thead>'
                    '<tbody><tr><td>视频抽帧</td><td>12ms</td></tr></tbody></table>'
                    '<p class="rn-formula">$$E = mc^{2}$$</p>'
                    f'<div class="rn-video-block" contenteditable="false" data-video-id="{vid_entry["id"]}"></div>'
                ),
                "markdown": f"![视频](video://{vid_entry['id']})",
                "embeds": [],
                "videoAttachments": [vid_entry],
            },
        })["note"]
        vnid = v_note["id"]

        # Verify attachment_block_registry tracks BOTH assetId and posterAssetId for incremental sync & GC
        self.assertIn("videoAttachments", attachment_block_registry.kinds())
        tracked_aids = collect_note_asset_ids(self.vm.get_note(vnid))
        self.assertIn(imp["assetId"], tracked_aids)
        self.assertIn(imp["posterAssetId"], tracked_aids)

        # Verify FTS5 indexes spoken video subtitles & timestamped markers
        self.assertEqual(len(self.api.search_notes("VIDEO_SUB_TOKEN_99", "all")["results"]), 1)
        self.assertEqual(len(self.api.search_notes("VIDEO_SUB_TOKEN_99", "voice")["results"]), 1)
        self.assertEqual(len(self.api.search_notes("MARKER_TOKEN_77", "all")["results"]), 1)

        # Verify per-note lock hides video subtitles & markers from FTS5
        self.assertTrue(self.api.set_note_lock(vnid, "VideoLock#8")["ok"])
        self.assertTrue(self.api.relock_note(vnid)["ok"])
        self.assertEqual(self.api.search_notes("VIDEO_SUB_TOKEN_99", "all")["results"], [])
        self.assertEqual(self.api.search_notes("VIDEO_SUB_TOKEN_99", "voice")["results"], [])
        self.assertEqual(self.api.search_notes("MARKER_TOKEN_77", "all")["results"], [])
        self.assertTrue(self.api.unlock_note(vnid, passcode="VideoLock#8")["ok"])

        # Verify PDF / Long-Image Pillow renderer renders table, formula, and video poster cleanly
        long_pil = render_note_long_pil(self.vm.get_note(vnid), vault=self.vm)
        self.assertEqual(long_pil.width, 1240)
        self.assertGreater(long_pil.height, 700)
        pages = slice_long_image_to_a4_pages(long_pil)
        self.assertGreaterEqual(len(pages), 1)

    def test_07_architecture_vendored_sha256_lf_workflow_and_minimalist_copy(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.3")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.3")
        self.assertTrue(
            issubclass(
                RunNoteApi,
                (
                    VoicePlusApiMixin,
                    OcrLayoutApiMixin,
                    TtsApiMixin,
                    SemanticVisionApiMixin,
                    SketchSmartApiMixin,
                    VideoNotesApiMixin,
                ),
            )
        )

        # 1. Verify all 6 untouched iOS-vendored files bit-for-bit
        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            actual = hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest().upper()
            self.assertEqual(actual, expected_sha, f"Modified vendored file {rel_path}!")

        # 2. Verify Python 3.13 cross-platform wheel rule in requirements.txt & CI cache key v3
        req_txt = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        self.assertIn("onnxruntime>=1.20.0,<1.23.0", req_txt)
        self.assertNotIn("sentencepiece", req_txt)
        wf_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertEqual(wf_yml.count("key: offline-models-v3"), 2)
        self.assertNotIn("build-macos-x64", wf_yml)
        self.assertNotIn("offline-models-v1", wf_yml)

        # 3. Verify modular line & byte caps + pure LF line endings
        api_lines = len((REPO_ROOT / "runnote" / "api.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(api_lines, 300)
        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {df.name}")
            self.assertLess(len(raw.decode("utf-8").splitlines()), 500, df.name)
        for py_f in sorted((REPO_ROOT / "runnote").glob("*.py")):
            raw = py_f.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {py_f.name}")
            self.assertLess(len(raw), 68_000, py_f.name)
        for js_f in sorted((REPO_ROOT / "web" / "js").glob("*.js")):
            raw = js_f.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {js_f.name}")
            self.assertLess(len(raw), 66_500, js_f.name)

        # 4. Verify new frontend modules exist, use pure LF, and strictly obey minimalist UI copy
        ui_files = [
            "web/index.html",
            "web/js/tts_player.js",
            "web/js/semantic_related.js",
            "web/js/modals.js",
            "web/js/editors/sketch-smart-companion.js",
            "web/js/editors/text/video-embed.js",
            "web/js/editors/text/image-layout.js",
            "web/js/editors/text-editor.js",
            "web/js/editors/doc-attachment.js",
            "web/js/editors/voice-editor.js",
            "web/js/editors/voice/markers.js",
        ]
        forbidden_tech_words = (
            "SenseVoice", "Kokoro", "Pyannote", "GTCRN", "CLIP", "LaTeX", "FFmpeg", "ONNX", "PyAV", "TF-IDF",
        )
        combined_ui = []
        for rel in ui_files:
            fp = REPO_ROOT / rel
            self.assertTrue(fp.is_file(), rel)
            raw = fp.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR found in {rel}")
            self.assertTrue(raw.endswith(b"\n"), f"Missing trailing LF in {rel}")
            src = raw.decode("utf-8")
            combined_ui.append(src)
            for bad in forbidden_tech_words:
                self.assertNotIn(bad, src, f"Forbidden tech term {bad!r} found in {rel}")

        joined_ui = "\n".join(combined_ui)
        for concise_label in ("降噪", "识表", "朗读", "搜图", "相关推荐", "图形规整", "撤回规整", "手写转文字", "视频", "打点", "提取字幕"):
            self.assertIn(concise_label, joined_ui)


if __name__ == "__main__":
    unittest.main()
