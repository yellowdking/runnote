"""Regression suite for RunNote v3.6.0 built-in full offline AI engine (OCR + Mandarin ASR + 4-lang NLLB MT)."""

from __future__ import annotations

import base64
import http.client
import io
import json
import math
import os
import socket
import struct
import sys
import tarfile
import tempfile
import types
import unittest
import urllib.request
import wave
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from runnote.api import RunNoteApi
from runnote.domains import offline_ai
from runnote.domains.offline_ai import (
    ASR_FILES,
    NLLB_FILES,
    NLLB_LANG_MAP,
    _join_ocr_words,
    decode_audio_to_16k_mono,
    detect_script_lang,
    ensure_offline_models,
    offline_models_ready,
    offline_ocr_ping,
    offline_ocr_recognize_bytes,
    offline_transcribe_bytes,
    offline_translate_text,
    offline_voice_ping,
    resolve_offline_models_dir,
    unload_offline_engines,
    unload_offline_models,
    warmup_offline_voice_async,
)
from runnote import voice_client
from runnote.ocr_client import make_tiny_png
from runnote.vault import VaultManager
from scripts import build_portable

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}


def _make_wav_bytes(sample_rate: int = 16000, duration_sec: float = 0.5, channels: int = 1, sampwidth: int = 2) -> bytes:
    n_frames = max(1, int(round(sample_rate * duration_sec)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            val = math.sin(2.0 * math.pi * 440.0 * (i / sample_rate)) * 0.4
            for _ in range(channels):
                if sampwidth == 1:
                    frames.append(max(0, min(255, int(round(val * 127 + 128)))))
                elif sampwidth == 2:
                    frames.extend(struct.pack("<h", int(round(val * 32767))))
                elif sampwidth == 4:
                    frames.extend(struct.pack("<i", int(round(val * 2147483647))))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def _populate_dummy_models(base_dir: Path) -> Path:
    for sub, files in (("asr", ASR_FILES), ("nllb", NLLB_FILES)):
        d = base_dir / sub
        d.mkdir(parents=True, exist_ok=True)
        for fn in files:
            (d / fn).write_bytes(b"DUMMY_MODEL_WEIGHTS")
    return base_dir


class V360OfflineAiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name).resolve()
        unload_offline_models()

    def tearDown(self) -> None:
        offline_ai._ocr_provider_override = None
        offline_ai._asr_provider_override = None
        offline_ai._mt_factory_override = None
        unload_offline_models()
        self._tmp.cleanup()

    def test_01_resolve_offline_models_dir_priority_and_provisioner(self) -> None:
        fake_root = self.root / "repo"
        fake_exe_dir = self.root / "bundle" / "Contents" / "MacOS"
        fake_exe_dir.mkdir(parents=True)
        fake_exe = fake_exe_dir / "RunNote"
        fake_exe.write_bytes(b"bin")
        env_override = self.root / "env_models"

        with (
            mock.patch.object(offline_ai, "ROOT", fake_root),
            mock.patch.object(sys, "executable", str(fake_exe)),
            mock.patch.dict(os.environ, {}, clear=False),
        ):
            os.environ.pop("RUNNOTE_MODELS_DIR", None)

            # 5) Fallback to OS local user cache dir when no bundled/vendor dirs exist
            with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "LocalAppData")}):
                self.assertEqual(resolve_offline_models_dir(), self.root / "LocalAppData" / "RunNote" / "offline_models")
            with mock.patch.object(sys, "platform", "darwin"):
                self.assertEqual(resolve_offline_models_dir().parts[-4:], ("Library", "Application Support", "RunNote", "offline_models"))
            with mock.patch.object(sys, "platform", "linux"), mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "xdg")}):
                self.assertEqual(resolve_offline_models_dir(), self.root / "xdg" / "runnote" / "offline_models")

            # 4) ROOT / "vendor" / "offline_models"
            vendor_dir = fake_root / "vendor" / "offline_models"
            vendor_dir.mkdir(parents=True)
            self.assertEqual(resolve_offline_models_dir().resolve(), vendor_dir.resolve())

            # 3) <exe_dir>/../Resources/models (macOS .app bundle) beats vendor
            mac_res_models = (fake_exe_dir.parent / "Resources" / "models")
            mac_res_models.mkdir(parents=True)
            self.assertEqual(resolve_offline_models_dir().resolve(), mac_res_models.resolve())

            # 2) <exe_dir>/models (Windows portable zip) beats ../Resources/models
            win_models = fake_exe_dir / "models"
            win_models.mkdir(parents=True)
            self.assertEqual(resolve_offline_models_dir().resolve(), win_models.resolve())

            # 1) RUNNOTE_MODELS_DIR env var beats everything
            os.environ["RUNNOTE_MODELS_DIR"] = str(env_override)
            self.assertEqual(resolve_offline_models_dir().resolve(), env_override.resolve())

        # Verify ensure_offline_models unpacks paraformer tar.bz2 + silero_vad + 4 NLLB files
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w:bz2") as tf:
            for name, payload in (
                ("sherpa-onnx-paraformer-zh-small-2024-03-09/model.int8.onnx", b"ONNX_INT8"),
                ("sherpa-onnx-paraformer-zh-small-2024-03-09/tokens.txt", b"<blk> 0\n"),
            ):
                ti = tarfile.TarInfo(name=name)
                ti.size = len(payload)
                tf.addfile(ti, io.BytesIO(payload))
        tar_bytes = tar_buf.getvalue()

        def _fake_urlopen(req, timeout=60):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url.endswith(".tar.bz2"):
                return io.BytesIO(tar_bytes)
            return io.BytesIO(f"WEIGHTS_FOR_{url.rsplit('/', 1)[-1]}".encode("utf-8"))

        prov_target = self.root / "provisioned_models"
        self.assertFalse(offline_models_ready(prov_target))
        self.assertEqual(offline_voice_ping(prov_target)["code"], "OFFLINE_MODELS_MISSING")
        with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            ensured = ensure_offline_models(prov_target)
        self.assertEqual(ensured, prov_target)
        self.assertTrue(offline_models_ready(prov_target))
        self.assertEqual((prov_target / "asr" / "model.int8.onnx").read_bytes(), b"ONNX_INT8")
        self.assertEqual(offline_voice_ping(prov_target)["statusText"], "已就绪")

    def test_02_offline_ocr_windows_and_macos_vision_backends(self) -> None:
        self.assertEqual(_join_ocr_words(["润", "记", "RunNote", "Engine", "离", "线"]), "润记RunNote Engine离线")
        self.assertEqual(offline_ocr_recognize_bytes(b"")["code"], "INVALID_IMAGE")

        png = make_tiny_png(16, 16)

        # Test Windows WinRT PowerShell & macOS Vision OS fallback when <models_dir>/ocr is absent
        with mock.patch.dict(os.environ, {"RUNNOTE_MODELS_DIR": str(self.root / "no_ocr_models")}):
            fake_ps_proc = types.SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"ok": True, "lines": [["离", "线", "识", "图", "OK"], ["Second", "line"]]}),
                stderr="",
            )
            with mock.patch.object(sys, "platform", "win32"), mock.patch("subprocess.run", return_value=fake_ps_proc) as m_sub:
                res_win = offline_ocr_recognize_bytes(png, "image/png")
                self.assertTrue(res_win["ok"])
                self.assertEqual(res_win["text"], "离线识图OK\nSecond line")
                self.assertEqual(len(res_win["lines"]), 2)
                passed_env = m_sub.call_args.kwargs["env"]
                self.assertTrue(passed_env["RUNNOTE_OCR_IMAGE_PATH"].endswith(".png"))

            # Test macOS Vision CLI helper JSON parsing + graceful unavailable fallback
            fake_helper = self.root / "runnote_vision_ocr"
            fake_helper.write_bytes(b"#!/bin/sh\n")
            with (
                mock.patch.object(sys, "platform", "darwin"),
                mock.patch("runnote.domains.offline_ai._find_macos_vision_helper", return_value=fake_helper),
                mock.patch("subprocess.run", return_value=types.SimpleNamespace(returncode=0, stdout='{"ok":true,"lines":["苹果原生识图"]}', stderr="")),
            ):
                self.assertEqual(offline_ocr_ping()["statusText"], "已就绪")
                res_mac = offline_ocr_recognize_bytes(png, "image/png")
                self.assertTrue(res_mac["ok"])
                self.assertEqual(res_mac["text"], "苹果原生识图")

            with mock.patch.object(sys, "platform", "darwin"), mock.patch("runnote.domains.offline_ai._find_macos_vision_helper", return_value=None):
                self.assertEqual(offline_ocr_ping()["code"], "OCR_UNAVAILABLE")
                self.assertEqual(offline_ocr_recognize_bytes(png)["code"], "OCR_UNAVAILABLE")

        # On real Windows host, verify live WinRT OcrEngine probe succeeds cleanly
        if sys.platform == "win32":
            offline_ai._win32_ocr_ready_cache = None
            live_ping = offline_ocr_ping()
            self.assertTrue(live_ping["ok"], live_ping)
            self.assertEqual(live_ping["statusText"], "已就绪")
            live_blank = offline_ocr_recognize_bytes(png, "image/png")
            self.assertTrue(live_blank["ok"], live_blank)

    def test_03_offline_asr_wav_decoding_and_sherpa_vad_paraformer_pipeline(self) -> None:
        # 16kHz mono & 44.1kHz stereo 16-bit/8-bit stdlib WAV decoding
        s16 = decode_audio_to_16k_mono(_make_wav_bytes(16000, 0.25, channels=1, sampwidth=2))
        self.assertEqual(len(s16), 4000)
        s44_stereo = decode_audio_to_16k_mono(_make_wav_bytes(44100, 0.5, channels=2, sampwidth=2))
        self.assertAlmostEqual(len(s44_stereo), 8000, delta=2)
        s8 = decode_audio_to_16k_mono(_make_wav_bytes(8000, 0.25, channels=1, sampwidth=1))
        self.assertAlmostEqual(len(s8), 4000, delta=2)

        models_dir = _populate_dummy_models(self.root / "models_asr")

        class _FakeSeg:
            def __init__(self, start: int, samples: list[float]) -> None:
                self.start = start
                self.samples = samples

        class _FakeVad:
            def __init__(self, _cfg, buffer_size_in_seconds=60) -> None:
                self._buf: list[float] = []
                self._queue: list[_FakeSeg] = []

            def accept_waveform(self, chunk) -> None:
                self._buf.extend(chunk)

            def flush(self) -> None:
                if self._buf:
                    mid = len(self._buf) // 2
                    self._queue.append(_FakeSeg(0, self._buf[:mid]))
                    self._queue.append(_FakeSeg(mid, self._buf[mid:]))

            def empty(self) -> bool:
                return len(self._queue) == 0

            @property
            def front(self) -> _FakeSeg:
                return self._queue[0]

            def pop(self) -> None:
                self._queue.pop(0)

        class _FakeRecognizer:
            calls = 0

            def create_stream(self):
                return types.SimpleNamespace(
                    accept_waveform=lambda _sr, _smp: None,
                    result=types.SimpleNamespace(text=""),
                )

            def decode_stream(self, stream) -> None:
                type(self).calls += 1
                stream.result.text = "离线语音第一句。" if type(self).calls == 1 else "第二句转写完成。"

        fake_sherpa = types.SimpleNamespace(
            OfflineRecognizer=types.SimpleNamespace(from_paraformer=mock.MagicMock(return_value=_FakeRecognizer())),
            VadModelConfig=lambda: types.SimpleNamespace(
                silero_vad=types.SimpleNamespace(model="", threshold=0.5, min_silence_duration=0.3, min_speech_duration=0.2, window_size=512),
                sample_rate=16000,
            ),
            VoiceActivityDetector=_FakeVad,
        )

        wav_1s = _make_wav_bytes(16000, 1.0, channels=1, sampwidth=2)
        with (
            mock.patch.dict(os.environ, {"RUNNOTE_MODELS_DIR": str(models_dir)}),
            mock.patch.dict(sys.modules, {"sherpa_onnx": fake_sherpa}),
        ):
            asr_res = offline_transcribe_bytes(wav_1s, lang="zh")
        self.assertTrue(asr_res["ok"], asr_res)
        self.assertEqual(asr_res["text"], "离线语音第一句。第二句转写完成。")
        self.assertEqual(len(asr_res["segments"]), 2)
        self.assertEqual(asr_res["segments"][0]["start"], 0.0)
        self.assertAlmostEqual(asr_res["durationSec"], 1.0, places=2)
        self.assertEqual(asr_res["durationMs"], 1000)

    def test_04_offline_four_lang_script_detection_and_nllb_translation(self) -> None:
        self.assertEqual(detect_script_lang("今天下午讨论产品架构与离线引擎方案。"), "zh")
        self.assertEqual(detect_script_lang("Offline translation works without internet access."), "en")
        self.assertEqual(detect_script_lang("本日の会議では新しいオフライン翻訳機能を検証します。"), "ja")
        self.assertEqual(detect_script_lang("오늘 회의에서는 오프라인 음성 인식과 번역을 테스트합니다."), "ko")

        seen_batches: list[tuple[list[list[str]], list[list[str]]]] = []
        vocab = {code: idx + 10 for idx, code in enumerate(NLLB_LANG_MAP.values())}
        vocab.update({"<s>": 0, "<pad>": 1, "</s>": 2, "<unk>": 3, "▁Hello": 101, "▁world": 102, "▁离线": 103, "▁こんにちは": 104, "▁안녕": 105})
        id_to_tok = {v: k for k, v in vocab.items()}

        class _MockTokenizer:
            def encode(self, text: str, add_special_tokens: bool = False):
                return types.SimpleNamespace(tokens=["▁Hello", "▁world"])

            def token_to_id(self, tok: str):
                return vocab.get(tok)

            def decode(self, ids: list[int], skip_special_tokens: bool = True) -> str:
                return "".join(id_to_tok.get(i, "") for i in ids).replace("▁", " ").strip()

        class _MockTranslator:
            def translate_batch(self, batch, target_prefix=None, beam_size=2, max_decoding_length=384):
                seen_batches.append((batch, target_prefix))
                out = []
                for pfx in (target_prefix or []):
                    tgt_code = pfx[0]
                    tok_out = {
                        "eng_Latn": ["eng_Latn", "▁Hello", "▁world", "</s>"],
                        "zho_Hans": ["zho_Hans", "▁离线", "</s>"],
                        "jpn_Jpan": ["jpn_Jpan", "▁こんにちは", "</s>"],
                        "kor_Hang": ["kor_Hang", "▁안녕", "</s>"],
                    }[tgt_code]
                    out.append(types.SimpleNamespace(hypotheses=[tok_out]))
                return out

        offline_ai._mt_factory_override = lambda _dir: (_MockTranslator(), _MockTokenizer())

        # Long multi-sentence Chinese text -> English
        long_zh = ("第一句用于验证长段落切分逻辑。" * 25) + "\n" + "第二段独立成行。"
        res_en = offline_translate_text(long_zh, "en", "auto")
        self.assertTrue(res_en["ok"], res_en)
        self.assertEqual(res_en["sourceLang"], "zh")
        self.assertEqual(res_en["targetLang"], "en")
        self.assertIn("Hello world", res_en["text"])
        self.assertIn("\n", res_en["text"])
        first_batch, first_prefix = seen_batches[0]
        self.assertGreaterEqual(len(first_batch), 2)
        self.assertEqual(first_batch[0][0], "zho_Hans")
        self.assertEqual(first_batch[0][-1], "</s>")
        self.assertEqual(first_prefix[0], ["eng_Latn"])

        # English -> zh / ja / ko
        for tgt_lang, expected_word in (("zh", "离线"), ("ja", "こんにちは"), ("ko", "안녕")):
            r = offline_translate_text("Test sentence.", tgt_lang, "auto")
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["sourceLang"], "en")
            self.assertEqual(r["targetLang"], tgt_lang)
            self.assertEqual(r["text"], expected_word)

    def test_05_end_to_end_runnote_api_offline_mode_zero_network_sockets(self) -> None:
        vm = VaultManager(self.root / "RunNoteConfig", kdf_params=FAST_KDF)
        vm.init_vault("password", "OfflinePass360")
        api = RunNoteApi(vm)
        try:
            # v4.4.0+: Fresh vault defaults directly to pure on-device "offline" out of the box
            self.assertEqual(api.ocr_get_config()["mode"], "offline")
            self.assertTrue(api.ocr_get_config()["configured"])
            self.assertEqual(api.ocr_get_config()["statusText"], "已就绪")
            self.assertEqual(api.voice_get_config()["mode"], "offline")
            self.assertTrue(api.voice_get_config()["configured"])
            self.assertEqual(api.voice_get_config()["statusText"], "已就绪")

            ocr_saved = api.ocr_save_config(mode="offline")
            self.assertTrue(ocr_saved["ok"])
            self.assertEqual(ocr_saved["mode"], "offline")
            self.assertTrue(ocr_saved["configured"])
            self.assertEqual(ocr_saved["statusText"], "已就绪")

            voice_saved = api.voice_save_config(mode="offline")
            self.assertTrue(voice_saved["ok"])
            self.assertEqual(voice_saved["mode"], "offline")
            self.assertTrue(voice_saved["configured"])
            self.assertEqual(voice_saved["statusText"], "已就绪")

            # Verify persistence across vault lock + unlock
            self.assertTrue(api.lock_vault()["ok"])
            self.assertTrue(api.unlock_vault("OfflinePass360")["ok"])
            self.assertEqual(api.ocr_get_config()["mode"], "offline")
            self.assertEqual(api.voice_get_config()["mode"], "offline")

            note, _ = vm.create_note({"type": "text", "title": "离线全链路纪要", "content": {"html": "<p>正文</p>", "embeds": []}})
            nid = note["id"]
            wav_bytes = _make_wav_bytes(16000, 0.4)
            wav_url = "data:audio/wav;base64," + base64.b64encode(wav_bytes).decode("ascii")
            aid, _ = vm.save_asset(wav_url, "audio/wav")
            png_url = "data:image/png;base64," + base64.b64encode(make_tiny_png(12, 12)).decode("ascii")

            offline_ai._ocr_provider_override = lambda _b, _m: {"ok": True, "text": "离线图片文字TOKEN", "lines": [{"text": "离线图片文字TOKEN"}], "elapsedMs": 4}
            offline_ai._asr_provider_override = lambda _s, _sr: ("离线普通话纪要TOKEN", [{"start": 0.1, "end": 0.4, "text": "离线普通话纪要TOKEN"}])
            offline_ai._mt_factory_override = lambda _d: (
                types.SimpleNamespace(translate_batch=lambda b, target_prefix=None, **_k: [types.SimpleNamespace(hypotheses=[["eng_Latn", "tok_ok", "</s>"]]) for _ in b]),
                types.SimpleNamespace(
                    encode=lambda _c, add_special_tokens=False: types.SimpleNamespace(tokens=["tok_in"]),
                    token_to_id=lambda t: 1 if t == "tok_ok" else None,
                    decode=lambda ids, skip_special_tokens=True: "Offline Meeting Summary",
                ),
            )

            def _forbid_network(*_args, **_kwargs):
                raise AssertionError("Outbound network socket call forbidden when mode == 'offline'!")

            with (
                mock.patch.object(socket, "create_connection", side_effect=_forbid_network),
                mock.patch.object(http.client.HTTPConnection, "request", side_effect=_forbid_network),
                mock.patch.object(http.client.HTTPSConnection, "request", side_effect=_forbid_network),
                mock.patch.object(urllib.request, "urlopen", side_effect=_forbid_network),
            ):
                p_ocr = api.ocr_ping()
                self.assertEqual(p_ocr["statusText"], "已就绪")
                p_voice = api.voice_ping()
                self.assertEqual(p_voice["statusText"], "已就绪")

                r_ocr = api.ocr_recognize_data_url(png_url, note_id=nid, update_index=True, fmt="text")
                self.assertTrue(r_ocr["ok"], r_ocr)
                self.assertEqual(r_ocr["text"], "离线图片文字TOKEN")

                r_asr = api.voice_transcribe_segment(aid, note_id=nid, offset_ms=1000, lang="zh")
                self.assertTrue(r_asr["ok"], r_asr)
                self.assertEqual(r_asr["text"], "离线普通话纪要TOKEN")
                self.assertEqual(r_asr["segments"][0]["startMs"], 1100)
                self.assertEqual(r_asr["segments"][0]["endMs"], 1400)

                r_asr_url = api.voice_transcribe_segment(wav_url, offset_ms=0, lang="zh")
                self.assertTrue(r_asr_url["ok"], r_asr_url)
                self.assertEqual(r_asr_url["text"], "离线普通话纪要TOKEN")

                r_tr = api.voice_translate("离线普通话纪要", "en", "auto")
                self.assertTrue(r_tr["ok"], r_tr)
                self.assertEqual(r_tr["text"], "Offline Meeting Summary")
                self.assertEqual(r_tr["sourceLang"], "zh")
                self.assertEqual(r_tr["targetLang"], "en")

                # Verify PDF Studio pdf_recognize_zones also runs 100% offline with zero network sockets
                import pypdfium2 as pdfium

                pdf_doc = pdfium.PdfDocument.new()
                pdf_doc.new_page(200, 200)
                pdf_buf = io.BytesIO()
                pdf_doc.save(pdf_buf)
                pdf_doc.close()
                pdf_url = "data:application/pdf;base64," + base64.b64encode(pdf_buf.getvalue()).decode("ascii")
                opened_pdf = api.pdf_open_data_url(pdf_url, "offline.pdf")
                self.assertTrue(opened_pdf["ok"], opened_pdf)
                z_res = api.pdf_recognize_zones(
                    opened_pdf["sessionId"],
                    {"main": {"x": 0.05, "y": 0.1, "w": 0.9, "h": 0.8}, "pages": "1"},
                    note_id=nid,
                )
                self.assertTrue(z_res["ok"], z_res)
                self.assertEqual(z_res["main"]["text"], "离线图片文字TOKEN")
                api.pdf_close_session(opened_pdf["sessionId"])

            with mock.patch("runnote.domains.ai_services_api.ensure_offline_models", return_value=self.root), mock.patch(
                "runnote.domains.ai_services_api.offline_voice_ping",
                return_value={"ok": True, "latencyMs": 1, "statusText": "已就绪"},
            ):
                prep = api.voice_prepare_offline_models()
                self.assertTrue(prep["ok"])
                self.assertEqual(prep["statusText"], "已就绪")

            self.assertEqual(len(api.search_notes("离线图片文字TOKEN")["results"]), 1)
            self.assertEqual(len(api.search_notes("离线普通话纪要TOKEN")["results"]), 1)
        finally:
            api.shutdown()

    def test_06_packaging_ui_minimalist_copy_and_line_limits(self) -> None:
        self.assertNotIn("PIL", build_portable.EXCLUDED_STDLIB_MODULES)
        self.assertNotIn("numpy", build_portable.EXCLUDED_STDLIB_MODULES)

        offline_py = REPO_ROOT / "runnote" / "domains" / "offline_ai.py"
        offline_lines = len(offline_py.read_bytes().splitlines())
        self.assertLess(offline_lines, 480, f"offline_ai.py must be < 480 lines, got {offline_lines}")

        ocr_js = (REPO_ROOT / "web" / "js" / "ocr_settings.js").read_text(encoding="utf-8")
        voice_js = (REPO_ROOT / "web" / "js" / "editors" / "voice-editor.js").read_text(encoding="utf-8")
        for js_src in (ocr_js, voice_js):
            for forbidden in ("Paraformer", "NLLB", "Silero", "CTranslate2", "ONNX", "WinRT"):
                self.assertNotIn(forbidden, js_src)
        self.assertIn("自动索引图片文字", ocr_js)
        self.assertNotIn("set-ocr-relay-box", ocr_js)
        self.assertNotIn("set-voice-relay-box", voice_js)
        self.assertNotIn("下载离线包", voice_js)
        self.assertNotIn("btn-set-voice-dl", voice_js)
        self.assertFalse(hasattr(voice_client, "VOICE_DEPLOY_CMD"))
        # Sync relay card uses shared renderRelayConfigCardHtml without segmented 官方默认/自定义中继 tabs
        relay_card_js = (REPO_ROOT / "web" / "js" / "core" / "relay-card.js").read_text(encoding="utf-8")
        self.assertIn("renderRelayConfigCardHtml", ocr_js)
        self.assertNotIn("btn-set-relay-builtin", ocr_js)
        self.assertNotIn("btn-set-relay-custom", ocr_js)
        self.assertNotIn("btn-set-relay-offline", ocr_js)
        for token in ("未配置中继", "官方默认中继", "连接测试", "配置中继", "修改名称", "自建中继"):
            self.assertIn(token, relay_card_js)

        # Verify release.yml uploads only self-contained RunNote-windows-x64.zip (no bare RunNote.exe asset)
        wf_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn("path: dist/RunNote-windows-x64.zip", wf_yml)
        self.assertNotIn("dist/RunNote.exe\n            dist/RunNote-windows-x64.zip", wf_yml)
        self.assertNotIn("test -f RunNote.exe", wf_yml)

    def test_07_direct_background_warmup_and_resident_engine_retention(self) -> None:
        models_dir = _populate_dummy_models(self.root / "models_warmup")
        asr_loaded_evt = mock.MagicMock()
        fake_rec = types.SimpleNamespace(id="resident_asr")
        fake_tr = types.SimpleNamespace(id="resident_mt")
        fake_tok = types.SimpleNamespace(id="resident_tok")

        fake_sherpa = types.SimpleNamespace(
            OfflineRecognizer=types.SimpleNamespace(
                from_sense_voice=lambda **_kw: (asr_loaded_evt(), fake_rec)[1],
            ),
        )
        offline_ai._mt_factory_override = lambda _d: (fake_tr, fake_tok)

        # 1. Suppressed under --self-test or RUNNOTE_SELF_TEST=1
        with mock.patch.dict(os.environ, {"RUNNOTE_SELF_TEST": "1"}):
            self.assertFalse(warmup_offline_voice_async(models_dir))
        with mock.patch.object(sys, "argv", ["RunNote", "--self-test"]):
            self.assertFalse(warmup_offline_voice_async(models_dir))

        # 2. Missing models returns False cleanly
        self.assertFalse(warmup_offline_voice_async(self.root / "nonexistent_models"))

        # 3. Spawns daemon thread 'runnote-offline-voice-warmup', loads ASR + MT, and keeps them resident
        with mock.patch.dict(sys.modules, {"sherpa_onnx": fake_sherpa}):
            started = warmup_offline_voice_async(models_dir)
            self.assertTrue(started)
            th = offline_ai._warmup_thread
            self.assertIsNotNone(th)
            self.assertEqual(th.name, "runnote-offline-voice-warmup")
            self.assertTrue(th.daemon)
            th.join(timeout=5.0)
            self.assertFalse(th.is_alive())

            # Engines are now directly resident in memory with no idle auto-unload timer
            self.assertIs(offline_ai._asr_cache["recognizer"], fake_rec)
            self.assertIs(offline_ai._mt_cache["translator"], fake_tr)
            self.assertIs(offline_ai._mt_cache["tokenizer"], fake_tok)
            self.assertIsNone(offline_ai._idle_timer)
            self.assertFalse( hasattr(offline_ai, "IDLE_UNLOAD_SECONDS") )

            # Calling warmup again when already resident is a no-op returning False
            self.assertFalse(warmup_offline_voice_async(models_dir))
            self.assertEqual(asr_loaded_evt.call_count, 1)

            # Explicit unload_offline_engines() clears resident caches cleanly
            unload_offline_engines()
            self.assertIsNone(offline_ai._asr_cache["recognizer"])
            self.assertIsNone(offline_ai._mt_cache["translator"])

        # 4. RunNoteApi startup and voice_save_config(mode='offline') trigger warmup_offline_voice_async()
        vm = VaultManager(self.root / "WarmupVault", kdf_params=FAST_KDF)
        vm.init_vault("local", "")
        with (
            mock.patch("runnote.domains.offline_ai.warmup_offline_voice_async", return_value=True) as m_init_wu,
            mock.patch("runnote.domains.ai_services_api.warmup_offline_voice_async", return_value=True) as m_save_wu,
        ):
            api = RunNoteApi(vm)
            try:
                m_init_wu.assert_called_once_with()
                api.voice_save_config(mode="offline")
                m_save_wu.assert_called_once_with()
            finally:
                api.shutdown()


if __name__ == "__main__":
    unittest.main()
