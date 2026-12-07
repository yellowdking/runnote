"""Offline natural Kokoro multilingual TTS read-aloud (`runnote/domains/tts_api.py`)."""

from __future__ import annotations

import base64
import gc
import html as html_lib
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .diag import _err, diag_logger
from .voice_plus_api import encode_pcm16_wav

DEFAULT_KOKORO_SID = 18
MAX_TTS_INPUT_CHARS = 6000
_TAG_RE = re.compile(r"<[^>]+>")
_MD_CLEAN_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)|\[\[([^\]|]+\|)?([^\]]+)\]\]|[#*_`~>]+")
_TTS_SENT_SPLIT_RE = re.compile(r"(?<=[。！？!?；;\n])|(?<=[.,:])\s+")

_TTS_LOCK = threading.RLock()
_tts_cache: dict[str, Any] = {"dir": None, "engine": None}

_tts_override: Callable[[str, int, float], Any] | None = None


def unload_tts_engine() -> None:
    """Release cached Kokoro OfflineTts ONNX engine from RAM."""
    with _TTS_LOCK:
        had = _tts_cache["engine"] is not None
        _tts_cache.update({"dir": None, "engine": None})
    if had:
        gc.collect()


def clean_tts_input_text(raw_text: str) -> str:
    """Strip HTML tags, inline asset links, and Markdown syntax into natural spoken text."""
    s = html_lib.unescape(_TAG_RE.sub(" ", str(raw_text or "")))
    s = _MD_CLEAN_RE.sub(lambda m: m.group(2) if m.lastindex and m.group(2) else " ", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{2,}", "\n", s)
    return s.strip()[:MAX_TTS_INPUT_CHARS]


def split_tts_sentences(text: str, max_chars: int = 220) -> list[str]:
    """Split text into short sentence chunks for responsive TTS synthesis."""
    clean = clean_tts_input_text(text)
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]
    chunks: list[str] = []
    cur = ""
    for part in (p.strip() for p in _TTS_SENT_SPLIT_RE.split(clean) if p and p.strip()):
        for piece in (part[i : i + max_chars] for i in range(0, len(part), max_chars)):
            if not cur:
                cur = piece
            elif len(cur) + len(piece) + 1 <= max_chars:
                cur = f"{cur} {piece}" if (cur[-1].isascii() and piece[0].isascii()) else f"{cur}{piece}"
            else:
                chunks.append(cur)
                cur = piece
    if cur:
        chunks.append(cur)
    return chunks


def _get_tts_engine(models_dir: Path) -> Any:
    import sherpa_onnx  # type: ignore

    from .offline_ai import _touch_engine_activity

    tts_dir = models_dir / "tts"
    with _TTS_LOCK:
        if _tts_cache["engine"] is None or _tts_cache["dir"] != tts_dir:
            lexicons = f"{tts_dir / 'lexicon-us-en.txt'},{tts_dir / 'lexicon-zh.txt'}"
            rule_fsts = ",".join(
                str(tts_dir / fn) for fn in ("phone-zh.fst", "date-zh.fst", "number-zh.fst")
            )
            kokoro_cfg = sherpa_onnx.OfflineTtsKokoroModelConfig(
                model=str(tts_dir / "model.int8.onnx"),
                voices=str(tts_dir / "voices.bin"),
                tokens=str(tts_dir / "tokens.txt"),
                lexicon=lexicons,
            )
            model_cfg = sherpa_onnx.OfflineTtsModelConfig(
                kokoro=kokoro_cfg,
                num_threads=2,
                provider="cpu",
            )
            tts_cfg = sherpa_onnx.OfflineTtsConfig(
                model=model_cfg,
                rule_fsts=rule_fsts,
                max_num_sentences=1,
            )
            _tts_cache["engine"] = sherpa_onnx.OfflineTts(tts_cfg)
            _tts_cache["dir"] = tts_dir
        _touch_engine_activity()
        return _tts_cache["engine"]


def synthesize_tts_wav(
    text: str,
    *,
    speed: float = 1.0,
    sid: int = DEFAULT_KOKORO_SID,
    models_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Synthesize spoken WAV audio locally via Kokoro int8 (`zh+en`)."""
    chunks = split_tts_sentences(text)
    if not chunks:
        return _err("朗读内容为空", code="BAD_REQUEST")

    eff_speed = max(0.5, min(2.0, float(speed or 1.0)))
    eff_sid = max(0, int(DEFAULT_KOKORO_SID if sid is None else sid))
    t0 = time.monotonic()

    all_samples: list[float] = []
    sample_rate = 24000

    if _tts_override is not None:
        for idx, chunk in enumerate(chunks):
            raw = _tts_override(chunk, eff_sid, eff_speed)
            if isinstance(raw, tuple) and len(raw) == 2:
                s_part, sr = list(raw[0] or []), int(raw[1] or sample_rate)
            elif hasattr(raw, "samples"):
                s_part, sr = list(raw.samples or []), int(getattr(raw, "sample_rate", sample_rate) or sample_rate)
            else:
                s_part, sr = list(raw or []), sample_rate
            sample_rate = max(8000, sr)
            if idx > 0 and all_samples and s_part:
                all_samples.extend([0.0] * int(sample_rate * 0.06))
            all_samples.extend(float(x) for x in s_part)
    else:
        from .offline_ai import resolve_offline_models_dir, tts_models_ready

        mdir = Path(models_dir) if models_dir is not None else resolve_offline_models_dir()
        if not tts_models_ready(mdir):
            return _err("未安装离线包", code="OFFLINE_MODELS_MISSING")
        try:
            with _TTS_LOCK:
                engine = _get_tts_engine(mdir)
                sample_rate = max(8000, int(getattr(engine, "sample_rate", 24000) or 24000))
                for idx, chunk in enumerate(chunks):
                    gen = engine.generate(chunk, sid=eff_sid, speed=eff_speed)
                    s_part = list(getattr(gen, "samples", []) or [])
                    sr = int(getattr(gen, "sample_rate", sample_rate) or sample_rate)
                    sample_rate = max(8000, sr)
                    if idx > 0 and all_samples and s_part:
                        all_samples.extend([0.0] * int(sample_rate * 0.06))
                    all_samples.extend(float(x) for x in s_part)
        except Exception as exc:
            diag_logger.record("VOICE", "VOICE-TTS_ERR", "tts_speak_text", ok=False, detail=str(exc))
            return _err("朗读生成失败", code="TTS_ERROR")

    if not all_samples:
        return _err("朗读生成为空", code="TTS_ERROR")

    wav_bytes = encode_pcm16_wav(all_samples, sample_rate)
    dur_ms = max(1, int(round(len(all_samples) * 1000.0 / sample_rate)))
    b64 = base64.b64encode(wav_bytes).decode("ascii")
    diag_logger.record(
        "VOICE",
        "VOICE-TTS_OK",
        "tts_speak_text",
        ok=True,
        duration_ms=(time.monotonic() - t0) * 1000.0,
    )
    return {
        "ok": True,
        "audioDataUrl": f"data:audio/wav;base64,{b64}",
        "durationMs": dur_ms,
        "sampleRate": sample_rate,
    }


class TtsApiMixin:
    """Offline natural TTS read-aloud endpoint exposed to pywebview."""

    _vault: Any
    _lock: threading.RLock

    def tts_speak_text(self, text: str, speed: float = 1.0, sid: int = DEFAULT_KOKORO_SID) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        return synthesize_tts_wav(text, speed=speed, sid=sid)
