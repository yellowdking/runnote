"""Multi-speaker diarization & GTCRN speech denoising (`runnote/domains/voice_plus_api.py`)."""

from __future__ import annotations

import array
import contextlib
import gc
import io
import math
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable

from .diag import _err, diag_logger

_VP_LOCK = threading.RLock()
_vp_cache: dict[str, Any] = {
    "diar_dir": None,
    "diarizer": None,
    "denoise_path": None,
    "denoiser": None,
}

_diarizer_override: Callable[[list[float], int], list[Any]] | None = None
_denoiser_override: Callable[[list[float], int], Any] | None = None


def unload_voice_plus_engines() -> None:
    """Release cached speaker diarization and speech denoiser ONNX engines."""
    with _VP_LOCK:
        had = _vp_cache["diarizer"] is not None or _vp_cache["denoiser"] is not None
        _vp_cache.update({"diar_dir": None, "diarizer": None, "denoise_path": None, "denoiser": None})
    if had:
        gc.collect()


def extract_tar_bz2_selected(
    download_fn: Callable[..., Path], url: str, dest_dir: Path, rename_map: dict[str, str], skip_parts: set[str] | None = None
) -> None:
    import os, shutil, tarfile

    dest_dir.mkdir(parents=True, exist_ok=True)
    archive_tmp, forbidden = dest_dir / f".pkg_{os.getpid()}.tar.bz2", (skip_parts or set())
    try:
        download_fn(url, archive_tmp, timeout=360.0)
        with tarfile.open(archive_tmp, "r:bz2") as tf:
            for m in tf.getmembers():
                if not m.isfile():
                    continue
                parts = Path(m.name).parts
                if (forbidden and any(p in forbidden for p in parts)) or not parts or parts[-1] not in rename_map:
                    continue
                if (src_f := tf.extractfile(m)) is not None:
                    out_name = rename_map[parts[-1]]
                    tmp_out = dest_dir / f".{out_name}.{os.getpid()}.tmp"
                    with src_f, open(tmp_out, "wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f, length=256 * 1024)
                    os.replace(tmp_out, dest_dir / out_name)
    finally:
        with contextlib.suppress(OSError):
            archive_tmp.unlink(missing_ok=True)


def provision_v430_speech_models(base_dir: Path, download_fn: Callable[..., Path]) -> None:
    from .offline_ai import (
        GTCRN_DENOISER_URL, KOKORO_TTS_ARCHIVE_URL, PYANNOTE_SEG_ARCHIVE_URL,
        SPEAKER_EMBED_URL, TTS_FILES, tts_models_ready,
    )

    diar_dir, den_dir, tts_dir = base_dir / "diarization", base_dir / "denoiser", base_dir / "tts"
    for d in (diar_dir, den_dir, tts_dir):
        d.mkdir(parents=True, exist_ok=True)
    if not (diar_dir / "segmentation.int8.onnx").is_file():
        extract_tar_bz2_selected(download_fn, PYANNOTE_SEG_ARCHIVE_URL, diar_dir, {"model.int8.onnx": "segmentation.int8.onnx"})
    if not (diar_dir / "embedding.onnx").is_file():
        download_fn(SPEAKER_EMBED_URL, diar_dir / "embedding.onnx", timeout=240.0)
    if not (den_dir / "gtcrn_simple.onnx").is_file():
        download_fn(GTCRN_DENOISER_URL, den_dir / "gtcrn_simple.onnx", timeout=120.0)
    if not tts_models_ready(base_dir):
        extract_tar_bz2_selected(download_fn, KOKORO_TTS_ARCHIVE_URL, tts_dir, {fn: fn for fn in TTS_FILES}, skip_parts={"espeak-ng-data", "dict"})


def _decode_wav_stdlib(audio_bytes: bytes) -> list[float]:
    with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
        n_ch, sw, rate, raw = max(1, wf.getnchannels()), wf.getsampwidth(), wf.getframerate(), wf.readframes(wf.getnframes())
    if sw == 1:
        mono_all = [(b - 128) / 128.0 for b in raw]
    elif sw in (2, 4):
        arr = array.array("h" if sw == 2 else "i")
        arr.frombytes(raw[: (len(raw) // sw) * sw])
        if sys.byteorder != "little":
            arr.byteswap()
        scale = 32768.0 if sw == 2 else 2147483648.0
        mono_all = [v / scale for v in arr]
    elif sw == 3:
        mono_all = [int.from_bytes(raw[i : i + 3], "little", signed=True) / 8388608.0 for i in range(0, (len(raw) // 3) * 3, 3)]
    else:
        raise ValueError("不支持的 WAV 位深")
    mono = [sum(mono_all[i * n_ch : (i + 1) * n_ch]) / n_ch for i in range(len(mono_all) // n_ch)] if n_ch > 1 else mono_all
    if rate <= 0 or not mono or rate == 16000:
        return mono
    out_len, last = max(1, int(round(len(mono) * 16000.0 / rate))), len(mono) - 1
    return [mono[lo] * (1.0 - (pos - lo)) + mono[min(last, lo + 1)] * (pos - lo) for idx in range(out_len) for pos in (idx * (rate / 16000.0),) for lo in (min(last, int(pos)),)]


def decode_audio_to_16k_mono(audio_bytes: bytes) -> list[float]:
    if len(audio_bytes) >= 12 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        with contextlib.suppress(Exception):
            return _decode_wav_stdlib(audio_bytes)
    import av  # type: ignore

    samples: list[float] = []
    with av.open(io.BytesIO(audio_bytes)) as container:
        resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
        for frame in container.decode(audio=0):
            out_frames = resampler.resample(frame)
            for of in (out_frames if isinstance(out_frames, list) else ([out_frames] if out_frames else [])):
                samples.extend(of.to_ndarray()[0].tolist())
        for of in resampler.resample(None) or []:
            samples.extend(of.to_ndarray()[0].tolist())
    return samples


def encode_pcm16_wav(samples: list[float], sample_rate: int = 16000) -> bytes:
    """Encode mono float32 PCM samples `[-1.0, 1.0]` into standard 16-bit RIFF WAV bytes."""
    sr = max(8000, int(sample_rate or 16000))
    pcm = array.array(
        "h",
        (max(-32768, min(32767, int(round(float(s) * 32767.0)))) for s in samples),
    )
    if sys.byteorder != "little":
        pcm.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _get_diarizer_engine(models_dir: Path) -> Any:
    import sherpa_onnx  # type: ignore

    from .offline_ai import _touch_engine_activity

    d_dir = models_dir / "diarization"
    with _VP_LOCK:
        if _vp_cache["diarizer"] is None or _vp_cache["diar_dir"] != d_dir:
            cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
                segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                    pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                        model=str(d_dir / "segmentation.int8.onnx"),
                    ),
                    num_threads=2,
                    provider="cpu",
                ),
                embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                    model=str(d_dir / "embedding.onnx"),
                    num_threads=2,
                    provider="cpu",
                ),
                clustering=sherpa_onnx.FastClusteringConfig(
                    num_clusters=-1,
                    cluster_threshold=0.65,
                ),
                min_duration_on=0.2,
                min_duration_off=0.4,
            )
            _vp_cache["diarizer"] = sherpa_onnx.OfflineSpeakerDiarization(cfg)
            _vp_cache["diar_dir"] = d_dir
        _touch_engine_activity()
        return _vp_cache["diarizer"]


def _get_denoiser_engine(models_dir: Path) -> Any:
    import sherpa_onnx  # type: ignore

    from .offline_ai import _touch_engine_activity

    model_path = models_dir / "denoiser" / "gtcrn_simple.onnx"
    with _VP_LOCK:
        if _vp_cache["denoiser"] is None or _vp_cache["denoise_path"] != model_path:
            cfg = sherpa_onnx.OfflineSpeechDenoiserConfig(
                model=sherpa_onnx.OfflineSpeechDenoiserModelConfig(
                    gtcrn=sherpa_onnx.OfflineSpeechDenoiserGtcrnModelConfig(
                        model=str(model_path),
                    ),
                    num_threads=2,
                    provider="cpu",
                )
            )
            _vp_cache["denoiser"] = sherpa_onnx.OfflineSpeechDenoiser(cfg)
            _vp_cache["denoise_path"] = model_path
        _touch_engine_activity()
        return _vp_cache["denoiser"]


def _normalize_diarization_items(raw_items: list[Any]) -> list[dict[str, Any]]:
    parsed: list[tuple[float, float, Any]] = []
    for it in raw_items or []:
        if isinstance(it, dict):
            st = float(it.get("start", it.get("startSec", 0.0)))
            ed = float(it.get("end", it.get("endSec", 0.0)))
            raw_spk = it.get("speakerId", it.get("speaker", 0))
        else:
            st = float(getattr(it, "start", 0.0))
            ed = float(getattr(it, "end", 0.0))
            raw_spk = getattr(it, "speaker", 0)
        if ed > st:
            parsed.append((st, ed, raw_spk))
    parsed.sort(key=lambda x: (x[0], x[1]))

    speaker_map: dict[str, int] = {}
    out: list[dict[str, Any]] = []
    for st, ed, raw_spk in parsed:
        key = str(raw_spk)
        if key not in speaker_map:
            speaker_map[key] = len(speaker_map) + 1
        sid = speaker_map[key]
        out.append({
            "start": round(st, 3),
            "end": round(ed, 3),
            "speakerId": sid,
            "speaker": f"说话人 {sid}",
        })
    return out


def diarize_samples(
    samples: list[float],
    sample_rate: int = 16000,
    models_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Run offline speaker diarization on 16kHz mono float32 samples."""
    if not samples:
        return []
    sr = max(8000, int(sample_rate or 16000))
    if _diarizer_override is not None:
        return _normalize_diarization_items(list(_diarizer_override(samples, sr) or []))

    from .offline_ai import diarization_models_ready, resolve_offline_models_dir

    mdir = Path(models_dir) if models_dir is not None else resolve_offline_models_dir()
    if not diarization_models_ready(mdir):
        return []
    try:
        diarizer = _get_diarizer_engine(mdir)
        res = diarizer.process(samples)
        if hasattr(res, "sort_by_start_time"):
            res = res.sort_by_start_time()
        return _normalize_diarization_items(list(res or []))
    except Exception:
        return []


def assign_speakers_to_segments(
    samples: list[float],
    sample_rate: int,
    segments: list[dict[str, Any]],
    models_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Attach `speaker` (`说话人 1`, `说话人 2`, ...) and `speakerId` when speaker turns overlap."""
    if not segments or not samples:
        return segments
    turns = diarize_samples(samples, sample_rate=sample_rate, models_dir=models_dir)
    if not turns:
        return segments

    enriched: list[dict[str, Any]] = []
    for seg in segments:
        s_st = float(seg.get("start", float(seg.get("startMs", 0)) / 1000.0))
        s_ed = float(seg.get("end", float(seg.get("endMs", 0)) / 1000.0))
        overlap_by_sid: dict[int, float] = {}
        for t in turns:
            ov = min(s_ed, float(t["end"])) - max(s_st, float(t["start"]))
            if ov > 0.0:
                sid = int(t["speakerId"])
                overlap_by_sid[sid] = overlap_by_sid.get(sid, 0.0) + ov
        new_seg = dict(seg)
        if overlap_by_sid:
            best_sid = max(overlap_by_sid.items(), key=lambda kv: (kv[1], -kv[0]))[0]
            new_seg["speakerId"] = best_sid
            new_seg["speaker"] = f"说话人 {best_sid}"
        enriched.append(new_seg)
    return enriched


def _spectral_gate_denoise_fallback(samples: list[float], sample_rate: int = 16000) -> list[float]:
    """Pure-Python / NumPy stationary noise gate & DC-removal fallback when ONNX weights are absent."""
    n = len(samples)
    if n == 0:
        return []
    with contextlib.suppress(Exception):
        import numpy as np  # type: ignore

        arr = np.asarray(samples, dtype=np.float32)
        arr = arr - float(np.mean(arr))
        win = 512
        hop = 256
        if n >= win:
            pad_len = ((n - win + hop - 1) // hop) * hop + win
            padded = np.pad(arr, (0, pad_len - n))
            hann = np.hanning(win).astype(np.float32)
            n_frames = 1 + (len(padded) - win) // hop
            frames = np.lib.stride_tricks.as_strided(
                padded,
                shape=(n_frames, win),
                strides=(padded.strides[0] * hop, padded.strides[0]),
            ) * hann
            spec = np.fft.rfft(frames, axis=1)
            mag = np.abs(spec)
            noise_floor = np.percentile(mag, 20, axis=0, keepdims=True) * 1.35 + 1e-6
            gain = np.clip((mag - noise_floor) / np.maximum(mag, 1e-6), 0.08, 1.0) ** 1.25
            clean_frames = np.fft.irfft(spec * gain, n=win, axis=1) * hann
            out = np.zeros(pad_len, dtype=np.float32)
            norm = np.zeros(pad_len, dtype=np.float32)
            for idx in range(n_frames):
                off = idx * hop
                out[off : off + win] += clean_frames[idx]
                norm[off : off + win] += hann * hann
            out = out[:n] / np.maximum(norm[:n], 1e-4)
            return np.clip(out, -1.0, 1.0).tolist()

    mean_dc = sum(samples) / n
    centered = [float(x) - mean_dc for x in samples]
    frame_sz = max(64, int(sample_rate * 0.02))
    rms_list: list[float] = []
    for off in range(0, n, frame_sz):
        blk = centered[off : off + frame_sz]
        rms_list.append(math.sqrt(sum(v * v for v in blk) / max(1, len(blk))))
    sorted_rms = sorted(rms_list)
    floor_rms = sorted_rms[max(0, len(sorted_rms) // 5)] * 1.45 + 1e-5
    out_py = [0.0] * n
    prev = 0.0
    for f_idx, off in enumerate(range(0, n, frame_sz)):
        r = rms_list[f_idx]
        gain = 1.0 if r > floor_rms * 2.2 else (0.12 if r <= floor_rms else 0.12 + 0.88 * ((r - floor_rms) / (floor_rms * 1.2)))
        end = min(n, off + frame_sz)
        for i in range(off, end):
            smoothed = 0.75 * centered[i] + 0.25 * prev
            prev = centered[i]
            out_py[i] = max(-1.0, min(1.0, smoothed * gain))
    return out_py


def denoise_samples(
    samples: list[float],
    sample_rate: int = 16000,
    models_dir: Path | str | None = None,
) -> tuple[list[float], int]:
    """Run GTCRN speech enhancement (or injectable override / spectral fallback)."""
    sr = max(8000, int(sample_rate or 16000))
    if not samples:
        return [], sr
    if _denoiser_override is not None:
        raw = _denoiser_override(samples, sr)
        if isinstance(raw, tuple) and len(raw) == 2:
            return [float(x) for x in raw[0]], int(raw[1] or sr)
        if hasattr(raw, "samples"):
            return [float(x) for x in raw.samples], int(getattr(raw, "sample_rate", sr) or sr)
        return [float(x) for x in (raw or [])], sr

    from .offline_ai import denoiser_models_ready, resolve_offline_models_dir

    mdir = Path(models_dir) if models_dir is not None else resolve_offline_models_dir()
    if denoiser_models_ready(mdir):
        try:
            denoiser = _get_denoiser_engine(mdir)
            enhanced = denoiser.run(samples, sr) if hasattr(denoiser, "run") else denoiser(samples, sr)
            out_s = list(getattr(enhanced, "samples", enhanced) or [])
            out_sr = int(getattr(enhanced, "sample_rate", sr) or sr)
            if out_s:
                return [max(-1.0, min(1.0, float(x))) for x in out_s], out_sr
        except Exception:
            pass
    return _spectral_gate_denoise_fallback(samples, sr), sr


class VoicePlusApiMixin:
    """Pywebview API endpoints for speech denoising and multi-speaker diarization."""

    _vault: Any
    _lock: threading.RLock

    def denoise_voice_asset(self, asset_id: str) -> dict[str, Any]:
        """Decode encrypted voice asset, enhance speech via GTCRN, and store clean 16-bit WAV CAS asset."""
        aid = str(asset_id or "").strip().lower()
        if not aid:
            return _err("音频资源无效", code="INVALID_ARGUMENT")
        t0 = time.monotonic()
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            try:
                raw_bytes, _ = self._vault.get_asset_bytes(aid)
            except FileNotFoundError:
                return _err("找不到音频资源", code="NOT_FOUND")
            except Exception as exc:
                return _err(f"读取音频失败：{exc}", code="ASSET_ERROR")

        try:
            samples = decode_audio_to_16k_mono(raw_bytes)
        except Exception:
            return _err("音频解码失败", code="VOICE_ERROR")
        if not samples:
            return _err("音频内容为空", code="BAD_REQUEST")

        clean_samples, out_sr = denoise_samples(samples, 16000)
        wav_bytes = encode_pcm16_wav(clean_samples, out_sr)
        dur_ms = max(1, int(round(len(clean_samples) * 1000.0 / max(1, out_sr))))

        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            new_aid, saved_mime = self._vault.save_asset_bytes(wav_bytes, mime="audio/wav")

        diag_logger.record(
            "VOICE",
            "VOICE-DENOISE_OK",
            "denoise_voice_asset",
            ok=True,
            duration_ms=(time.monotonic() - t0) * 1000.0,
        )
        return {
            "ok": True,
            "assetId": new_aid,
            "mime": saved_mime or "audio/wav",
            "durationMs": dur_ms,
        }
