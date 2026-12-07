"""Regression suite for RunNote voice notes, timestamped annotations, pure-local ASR & 4-lang translation."""

from __future__ import annotations

import base64
import io
import math
import struct
import tempfile
import types
import unittest
import wave
from pathlib import Path

from runnote.api import RunNoteApi
from runnote.domains import offline_ai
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
    MAX_VOICE_SEGMENT_BYTES,
    SUPPORTED_TRANSLATE_LANGS,
    VoiceClient,
    clear_voice_session_cache,
    voice_ping,
    voice_transcribe_bytes,
    voice_translate_text,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FAST_KDF = {"time_cost": 1, "memory_cost": 8192, "parallelism": 1, "hash_len": 32}


def _make_wav_bytes(sample_rate: int = 16000, duration_sec: float = 0.25) -> bytes:
    n_frames = max(1, int(round(sample_rate * duration_sec)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            val = math.sin(2.0 * math.pi * 440.0 * (i / sample_rate)) * 0.25
            frames.extend(struct.pack("<h", int(round(val * 32767))))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


class V320VoiceAndTranslateTests(unittest.TestCase):
    def tearDown(self) -> None:
        offline_ai._asr_provider_override = None
        offline_ai._mt_factory_override = None
        offline_ai.unload_offline_models()

    def test_zero_remote_voice_ip_leak_across_repo(self) -> None:
        legacy_voice_host = ".".join(["43", "155", "231", "14"])
        for folder in ("runnote", "web", "tests"):
            for path in (REPO_ROOT / folder).rglob("*"):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                if path.suffix.lower() not in {".py", ".js", ".css", ".html"}:
                    continue
                text = path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8", errors="ignore")
                self.assertNotIn(legacy_voice_host, text, f"Plaintext legacy IP leaked in {path}")

    def test_pure_local_voice_ping_transcribe_and_four_lang_translate(self) -> None:
        clear_voice_session_cache()
        self.assertEqual(SUPPORTED_TRANSLATE_LANGS, ("zh", "en", "ja", "ko"))
        self.assertEqual(MAX_VOICE_SEGMENT_BYTES, 32 * 1024 * 1024)

        offline_ai._asr_provider_override = lambda _s, _sr: (
            "会议讨论了四端语音笔记与时间点批注方案。",
            [{"start": 0.0, "end": 4.2, "text": "会议讨论了四端语音笔记与时间点批注方案。"}],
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
                decode=lambda ids, skip_special_tokens=True: "Translated Output",
            ),
        )

        wav_bytes = _make_wav_bytes()
        vcli = VoiceClient()
        self.assertEqual(vcli.ping()["statusText"], "已就绪")
        self.assertEqual(voice_ping()["statusText"], "已就绪")

        asr_res = vcli.transcribe_bytes(wav_bytes, lang="zh", diarize=False)
        self.assertTrue(asr_res["ok"], asr_res)
        self.assertIn("时间点批注", asr_res["text"])
        self.assertEqual(asr_res["segments"][0]["endMs"], 4200)

        for lang in ("zh", "en", "ja", "ko"):
            src_sample = "Hello meeting notes" if lang != "en" else "测试多语种互译"
            tr_res = vcli.translate_text(src_sample, target_lang=lang)
            self.assertTrue(tr_res["ok"], tr_res)
            self.assertEqual(tr_res["targetLang"], lang)
            self.assertTrue(tr_res["text"])

        self.assertEqual(voice_translate_text("", target_lang="en")["code"], "BAD_REQUEST")
        self.assertEqual(voice_translate_text("hi", target_lang="fr")["code"], "BAD_REQUEST")

        # RunNoteApi works out of the box on a brand-new vault with zero configuration
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            vm = VaultManager(Path(tmp) / "vault", kdf_params=FAST_KDF)
            vm.init_vault("local", "")
            api = RunNoteApi(vm)
            try:
                vcfg0 = api.voice_get_config()
                self.assertEqual(vcfg0["mode"], "offline")
                self.assertTrue(vcfg0["configured"])
                self.assertEqual(vcfg0["statusText"], "已就绪")
                self.assertFalse(hasattr(api, "voice_use_cn_relay"))

                b64_audio = base64.b64encode(wav_bytes).decode("ascii")
                aid, _ = vm.save_asset(f"data:audio/wav;base64,{b64_audio}", "audio/wav")
                self.assertTrue(api.voice_ping()["ok"])
                asr_api = api.voice_transcribe_asset(aid)
                self.assertTrue(asr_api["ok"], asr_api)
                self.assertIn("时间点批注", asr_api["text"])
                tr_api = api.voice_translate("你好世界", "en")
                self.assertTrue(tr_api["ok"], tr_api)
            finally:
                api.shutdown()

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

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            v = VaultManager(Path(tmp), kdf_params=FAST_KDF)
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

            voice_cfg = v.save_voice_config("127.0.0.1", 0, mode="offline")
            self.assertEqual(voice_cfg["mode"], "offline")
            self.assertTrue(voice_cfg["configured"])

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
