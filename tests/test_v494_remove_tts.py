"""Regression suite for RunNote Desktop v4.9.4: complete removal of TTS read-aloud feature and ~144MB bundled Kokoro TTS models."""

from __future__ import annotations

import base64
import hashlib
import io
import math
import struct
import sys
import tarfile
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
import runnote.api as api_mod
import runnote.domains as domains_mod
from runnote.api import RunNoteApi
from runnote.domains import offline_ai, voice_plus_api
from runnote.vault import VaultManager
from scripts import build_portable

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}

EXPECTED_IOS_VENDORED_SHA256 = {
    "web/styles/tokens.css": "73290488460499FEABB361829D066C7000217310FC4E12934F3835027A5C5A05",
    "web/styles/editors.css": "B751C3B7C7BA9ABF137A1D313AFB6F745612A24BA3BBEF87E26439A55167B9CC",
    "web/js/icons.js": "FD66F14C81A3A7666D3E6B008AF7D1AFD1F474EDE07F0ED4135C187718E18087",
    "web/js/editors/sketch-editor.js": "650175874C9D33BB70B3618948DCCF58034E39E7FE4F9E531C29E0B528802BAA",
    "web/js/editors/mindmap-editor.js": "BC4A09B65DB153A33649C3C6DDBA37F8D3D69214CB73A9284C731D84811ED44B",
    "web/js/editors/topology-editor.js": "F3F5C5C6112EAFC2EDF1577F09EFEF1AD95735EF0E579ABA5AD9F8C1FDD8E7E9",
}


def _make_speech_wav(sample_rate: int = 16000, duration_sec: float = 0.8) -> bytes:
    n = int(sample_rate * duration_sec)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        pcm = bytearray()
        for i in range(n):
            val = math.sin(2.0 * math.pi * 300.0 * (i / sample_rate)) * 0.4
            pcm.extend(struct.pack("<h", int(round(val * 32767))))
        wf.writeframes(bytes(pcm))
    return buf.getvalue()


class TestV494RemoveTts(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name).resolve()
        self.vm = VaultManager(self.root / "RunNoteConfig", kdf_params=FAST_KDF)
        self.vm.init_vault("local", "")
        self.api = RunNoteApi(self.vm)

    def tearDown(self) -> None:
        offline_ai._ocr_provider_override = None
        offline_ai._asr_provider_override = None
        offline_ai._mt_factory_override = None
        voice_plus_api._diarizer_override = None
        voice_plus_api._denoiser_override = None
        self.api.shutdown()
        self._tmp.cleanup()

    def test_01_tts_ui_js_css_and_backend_completely_removed(self) -> None:
        self.assertFalse((REPO_ROOT / "web" / "js" / "tts_player.js").exists())
        self.assertFalse((REPO_ROOT / "runnote" / "domains" / "tts_api.py").exists())

        index_html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        bridge_js = (REPO_ROOT / "web" / "js" / "bridge.js").read_text(encoding="utf-8")
        doc_att_js = (REPO_ROOT / "web" / "js" / "editors" / "doc-attachment.js").read_text(encoding="utf-8")
        app_css = (REPO_ROOT / "web" / "styles" / "app.css").read_text(encoding="utf-8")

        self.assertNotIn("btn-note-tts", index_html)
        self.assertNotIn("朗读", index_html)
        self.assertNotIn("tts_player", app_js)
        self.assertNotIn("initTtsPlayer", app_js)
        self.assertNotIn("tts_speak_text", bridge_js)
        self.assertNotIn("ttsSpeakText", bridge_js)
        self.assertNotIn("tts_player", doc_att_js)
        self.assertNotIn("startTtsForText", doc_att_js)
        self.assertNotIn('data-m-act="tts"', doc_att_js)
        self.assertNotIn(".rn-tts-bar", app_css)
        self.assertNotIn(".rn-tts-speed-pill", app_css)

        for obj in (api_mod, domains_mod, offline_ai, self.api):
            self.assertFalse(hasattr(obj, "TtsApiMixin"))
            self.assertFalse(hasattr(obj, "tts_speak_text"))
            self.assertFalse(hasattr(obj, "synthesize_tts_wav"))
            self.assertFalse(hasattr(obj, "tts_models_ready"))
            self.assertFalse(hasattr(obj, "KOKORO_TTS_ARCHIVE_URL"))
            self.assertFalse(hasattr(obj, "TTS_FILES"))

    def test_02_model_provisioner_and_ci_purge_cached_tts_models(self) -> None:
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
        requested_urls: list[str] = []

        def _fake_urlopen(req, timeout=60):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            requested_urls.append(url)
            if "sense-voice" in url:
                return io.BytesIO(sv_tar)
            if "pyannote-segmentation" in url:
                return io.BytesIO(pyannote_tar)
            return io.BytesIO(f"BIN_{url.rsplit('/', 1)[-1]}".encode())

        mdir = self.root / "cached_models"
        (mdir / "tts").mkdir(parents=True, exist_ok=True)
        (mdir / "tts" / "model.int8.onnx").write_bytes(b"OLD_144MB_KOKORO_MODEL")
        (mdir / "tts" / "voices.bin").write_bytes(b"OLD_VOICES")

        with (
            mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen),
            mock.patch("runnote.domains.ocr_orient_order.provision_ocr_models"),
        ):
            out_dir = build_portable.ensure_offline_models(mdir)

        self.assertEqual(out_dir, mdir)
        self.assertFalse((mdir / "tts").exists())
        self.assertFalse(any("kokoro" in u.lower() or "tts-models" in u.lower() for u in requested_urls))
        self.assertTrue(offline_ai.offline_models_ready(mdir))
        self.assertTrue(offline_ai.diarization_models_ready(mdir))
        self.assertTrue(offline_ai.denoiser_models_ready(mdir))

        wf_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertEqual(wf_yml.count("key: offline-models-v4"), 1)
        self.assertNotIn("offline-models-v3", wf_yml)
        self.assertNotIn("offline-models-v2", wf_yml)
        self.assertNotIn("tts_models_ready", wf_yml)
        self.assertEqual(wf_yml.count("not (m / 'tts').exists()"), 1)

    def test_03_voice_asr_translation_and_ocr_remain_functional(self) -> None:
        # 1. Voice ASR + speaker diarization + GTCRN denoising + encode_pcm16_wav
        wav_bytes = _make_speech_wav()
        aid, _ = self.vm.save_asset_bytes(wav_bytes, mime="audio/wav")
        offline_ai._asr_provider_override = lambda _s, _sr: (
            "离线语音转写依然完好",
            [{"start": 0.1, "end": 0.7, "text": "离线语音转写依然完好"}],
        )
        voice_plus_api._diarizer_override = lambda _s, _sr: [
            types.SimpleNamespace(start=0.05, end=0.75, speaker=1),
        ]
        tr = self.api.voice_transcribe_asset(aid, lang="zh")
        self.assertTrue(tr["ok"], tr)
        self.assertEqual(tr["text"], "离线语音转写依然完好")
        self.assertEqual(tr["segments"][0]["speaker"], "说话人 1")

        den = self.api.denoise_voice_asset(aid)
        self.assertTrue(den["ok"], den)
        den_bytes, den_mime = self.vm.get_asset_bytes(den["assetId"])
        self.assertEqual(den_mime, "audio/wav")
        self.assertEqual(den_bytes[:4], b"RIFF")
        self.assertEqual(voice_plus_api.encode_pcm16_wav([0.0, 0.25, -0.25], 16000)[:4], b"RIFF")

        # 2. Offline Translation
        class _FakeTok:
            def encode(self, text, add_special_tokens=False):
                return types.SimpleNamespace(tokens=[text])

            def token_to_id(self, tok):
                return 101 if tok == "Translated" else None

            def decode(self, ids, skip_special_tokens=True):
                return "Translated cleanly" if ids else ""

        class _FakeTranslator:
            def translate_batch(self, batch, target_prefix, beam_size=2, max_decoding_length=384):
                return [types.SimpleNamespace(hypotheses=[["eng_Latn", "Translated", "</s>"]]) for _ in batch]

        offline_ai._mt_factory_override = lambda _d: (_FakeTranslator(), _FakeTok())
        mt_res = self.api.voice_translate_text("测试离线翻译", "en")
        self.assertTrue(mt_res["ok"], mt_res)
        self.assertEqual(mt_res["text"], "Translated cleanly")

        # 3. Offline OCR
        im = Image.new("RGB", (80, 40), (255, 255, 255))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        offline_ai._ocr_provider_override = lambda _b, _m: {
            "ok": True,
            "text": "离线识图正常",
            "lines": [{"text": "离线识图正常"}],
            "boxes": [{"text": "离线识图正常", "x": 0.1, "y": 0.2, "w": 0.8, "h": 0.4}],
            "width": 80,
            "height": 40,
        }
        ocr_res = self.api.ocr_recognize_data_url(data_url)
        self.assertTrue(ocr_res["ok"], ocr_res)
        self.assertEqual(ocr_res["text"], "离线识图正常")
        ocr_struct = self.api.ocr_recognize_structured(data_url=data_url)
        self.assertTrue(ocr_struct["ok"], ocr_struct)

    def test_04_version_494_vendored_sha256_and_architectural_invariants(self) -> None:
        self.assertEqual(runnote.__version__, "4.9.10")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.9.10")
        self.assertEqual(build_portable.read_app_version(), "4.9.10")

        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            actual = hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest().upper()
            self.assertEqual(actual, expected_sha, f"Vendored file {rel_path} modified!")

        offline_lines = len((REPO_ROOT / "runnote" / "domains" / "offline_ai.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(offline_lines, 480)
        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes()
            self.assertNotIn(b"\r", raw, df.name)
            self.assertLess(len(raw.decode("utf-8").splitlines()), 500, df.name)
        for py_f in sorted((REPO_ROOT / "runnote").glob("*.py")):
            raw = py_f.read_bytes()
            self.assertNotIn(b"\r", raw, py_f.name)
            self.assertLess(len(raw), 68_000, py_f.name)
        for js_f in sorted((REPO_ROOT / "web" / "js").rglob("*.js")):
            raw = js_f.read_bytes()
            self.assertNotIn(b"\r", raw, js_f.name)
        for js_top in sorted((REPO_ROOT / "web" / "js").glob("*.js")):
            self.assertLess(js_top.stat().st_size, 66_500, js_top.name)


if __name__ == "__main__":
    unittest.main()
