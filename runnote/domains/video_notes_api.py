"""Inline video attachments: keyframe poster, markers & offline subtitle extraction (`runnote/domains/video_notes_api.py`)."""

from __future__ import annotations

import contextlib
import io
import os
import struct
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Callable

from .diag import _decode_data_url, _err, diag_logger

MAX_VIDEO_ASSET_BYTES = 256 * 1024 * 1024
_video_probe_override: Callable[[bytes], tuple[int, bytes, int, int]] | None = None


def normalize_video_mime(file_name: str = "", mime: str = "") -> tuple[str, str]:
    """Normalize video MIME type and file extension across `.mp4`, `.mov`, and `.webm`."""
    ext = Path(str(file_name or "").strip()).suffix.lower()
    m_low = str(mime or "").split(";")[0].strip().lower()
    if ext == ".mov" or m_low in ("video/quicktime", "video/mov"):
        return "video/quicktime", ".mov"
    if ext == ".webm" or m_low == "video/webm":
        return "video/webm", ".webm"
    return "video/mp4", (".m4v" if ext == ".m4v" else ".mp4")


def _encode_pil_poster_jpeg(pil_img: Any) -> tuple[bytes, int, int]:
    from PIL import Image  # type: ignore

    rgb = pil_img.convert("RGB")
    orig_w, orig_h = rgb.size
    scale = min(1.0, 960.0 / max(1, orig_w, orig_h))
    if scale < 1.0:
        nw = max(16, int(round(orig_w * scale)))
        nh = max(16, int(round(orig_h * scale)))
        rgb = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=84)
    return buf.getvalue(), orig_w, orig_h


def _make_default_poster_jpeg(width: int = 640, height: int = 360) -> tuple[bytes, int, int]:
    from PIL import Image, ImageDraw  # type: ignore

    canvas = Image.new("RGB", (width, height), (36, 46, 42))
    draw = ImageDraw.Draw(canvas)
    cx, cy = width // 2, height // 2
    draw.ellipse((cx - 38, cy - 38, cx + 38, cy + 38), fill=(75, 139, 120))
    draw.polygon([(cx - 12, cy - 18), (cx - 12, cy + 18), (cx + 18, cy)], fill=(252, 251, 248))
    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=84)
    return buf.getvalue(), width, height


def _parse_mp4_mvhd_duration_ms(data: bytes) -> int:
    """Pure-Python ISO-BMFF (`mp4`/`mov`) `moov -> mvhd` duration parser."""

    def _scan_atoms(buf: bytes, start: int, end: int) -> int:
        pos = start
        while pos + 8 <= end:
            sz = struct.unpack(">I", buf[pos : pos + 4])[0]
            atom_type = buf[pos + 4 : pos + 8]
            hdr = 8
            if sz == 1:
                if pos + 16 > end:
                    break
                sz = struct.unpack(">Q", buf[pos + 8 : pos + 16])[0]
                hdr = 16
            elif sz == 0:
                sz = end - pos
            if sz < hdr or pos + sz > end:
                break
            if atom_type == b"moov":
                res = _scan_atoms(buf, pos + hdr, pos + sz)
                if res > 0:
                    return res
            elif atom_type == b"mvhd":
                body = buf[pos + hdr : pos + sz]
                if len(body) >= 20:
                    ver = body[0]
                    if ver == 0 and len(body) >= 20:
                        timescale, dur = struct.unpack(">II", body[12:20])
                        if timescale > 0:
                            return max(0, int(round(dur * 1000.0 / timescale)))
                    elif ver == 1 and len(body) >= 32:
                        timescale = struct.unpack(">I", body[20:24])[0]
                        dur = struct.unpack(">Q", body[24:32])[0]
                        if timescale > 0:
                            return max(0, int(round(dur * 1000.0 / timescale)))
            pos += sz
        return 0

    return _scan_atoms(data, 0, len(data))


def _extract_embedded_frame_fallback(data: bytes) -> tuple[bytes, int, int] | None:
    from PIL import Image  # type: ignore

    png_sig = b"\x89PNG\r\n\x1a\n"
    p_idx = data.find(png_sig)
    if p_idx >= 0:
        iend = data.find(b"IEND\xaeB`\x82", p_idx)
        if iend > p_idx:
            with contextlib.suppress(Exception):
                with Image.open(io.BytesIO(data[p_idx : iend + 8])) as im:
                    return _encode_pil_poster_jpeg(im)
    j_idx = data.find(b"\xff\xd8\xff")
    if j_idx >= 0:
        j_end = data.find(b"\xff\xd9", j_idx + 4)
        if j_end > j_idx:
            with contextlib.suppress(Exception):
                with Image.open(io.BytesIO(data[j_idx : j_end + 2])) as im:
                    return _encode_pil_poster_jpeg(im)
    return None


def probe_video_duration_and_poster(video_bytes: bytes) -> tuple[int, bytes, int, int]:
    """Probe `durationMs` and decode representative keyframe (`~10%` or first non-black frame) as JPEG."""
    if _video_probe_override is not None:
        return _video_probe_override(video_bytes)

    with contextlib.suppress(Exception):
        import av  # type: ignore

        with av.open(io.BytesIO(video_bytes)) as container:
            vstreams = [s for s in container.streams if s.type == "video"]
            duration_ms = 0
            if container.duration is not None and container.duration > 0:
                duration_ms = int(round(float(container.duration) / 1000.0))
            if vstreams:
                vs = vstreams[0]
                if duration_ms <= 0 and vs.duration is not None and vs.time_base is not None:
                    duration_ms = int(round(float(vs.duration * vs.time_base) * 1000.0))

                chosen_pil = None
                first_pil = None
                max_pts_ms = 0
                target_sec = (duration_ms / 1000.0) * 0.10 if duration_ms >= 800 else 0.0

                if target_sec >= 0.25:
                    with contextlib.suppress(Exception):
                        container.seek(int(target_sec * 1_000_000), backward=True, any_frame=False)

                decoded_count = 0
                for frame in container.decode(video=0):
                    decoded_count += 1
                    if frame.pts is not None and frame.time_base is not None:
                        f_sec = float(frame.pts * frame.time_base)
                        max_pts_ms = max(max_pts_ms, int(round(f_sec * 1000.0)))
                    else:
                        f_sec = 0.0
                    pil_f = frame.to_image().convert("RGB")
                    if first_pil is None:
                        first_pil = pil_f
                    thumb = pil_f.resize((16, 16))
                    raw_t = thumb.tobytes()
                    mean_l = sum(raw_t) / max(1, len(raw_t))
                    if mean_l > 12.0 and (f_sec >= target_sec * 0.6 or decoded_count >= 2 or duration_ms < 800):
                        chosen_pil = pil_f
                        if duration_ms > 0:
                            break
                    if decoded_count >= 45:
                        break

                if duration_ms <= 0 and max_pts_ms > 0:
                    duration_ms = max_pts_ms
                best_pil = chosen_pil or first_pil
                if best_pil is not None:
                    jpeg_b, w, h = _encode_pil_poster_jpeg(best_pil)
                    return max(0, duration_ms), jpeg_b, w, h

    dur_fallback = _parse_mp4_mvhd_duration_ms(video_bytes)
    emb = _extract_embedded_frame_fallback(video_bytes)
    if emb is not None:
        return dur_fallback, emb[0], emb[1], emb[2]
    jpeg_def, dw, dh = _make_default_poster_jpeg()
    return dur_fallback, jpeg_def, dw, dh


def _extract_audio_bytes_for_asr(video_bytes: bytes) -> bytes:
    """Return `video_bytes` directly when `PyAV` is installed, or slice embedded RIFF WAVE fallback."""
    with contextlib.suppress(ImportError):
        import av as _av  # noqa: F401  # type: ignore

        return video_bytes
    riff_pos = video_bytes.find(b"RIFF")
    while riff_pos >= 0 and riff_pos + 12 <= len(video_bytes):
        if video_bytes[riff_pos + 8 : riff_pos + 12] == b"WAVE":
            chunk_sz = struct.unpack("<I", video_bytes[riff_pos + 4 : riff_pos + 8])[0]
            end_pos = min(len(video_bytes), riff_pos + 8 + chunk_sz)
            return video_bytes[riff_pos:end_pos]
        riff_pos = video_bytes.find(b"RIFF", riff_pos + 4)
    return video_bytes


class VideoNotesApiMixin:
    """Pywebview API endpoints for inline encrypted video attachments & offline subtitle extraction."""

    _vault: Any
    _lock: threading.RLock

    def import_video_attachment(
        self,
        data_url: str = "",
        file_path: str = "",
        file_name: str = "",
    ) -> dict[str, Any]:
        """Import `.mp4`/`.mov`/`.webm` into encrypted CAS, extract keyframe poster & `durationMs`."""
        t0 = time.monotonic()
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")

        chosen_path = str(file_path or "").strip()
        raw_mime = ""
        if not data_url and not chosen_path:
            picked = self._pick_open_path(("视频文件 (*.mp4;*.mov;*.webm;*.m4v)", "所有文件 (*.*)"))
            if not picked:
                return _err("已取消", code="CANCELLED", cancelled=True)
            chosen_path = picked

        if chosen_path:
            p = Path(chosen_path)
            if not p.is_file():
                return _err("找不到视频文件", code="NOT_FOUND")
            try:
                raw_bytes = p.read_bytes()
            except OSError as exc:
                return _err(f"读取视频失败：{exc}", code="IO_ERROR")
            if not file_name:
                file_name = p.name
        else:
            try:
                raw_bytes, raw_mime = _decode_data_url(data_url)
            except Exception as exc:
                return _err(f"视频数据无效：{exc}", code="INVALID_ARGUMENT")

        if not raw_bytes:
            return _err("视频文件为空", code="INVALID_ARGUMENT")
        if len(raw_bytes) > MAX_VIDEO_ASSET_BYTES:
            return _err("视频体积过大", code="PAYLOAD_TOO_LARGE")

        norm_mime, ext = normalize_video_mime(file_name, raw_mime)
        clean_base = unicodedata.normalize("NFC", os.path.basename((file_name or "").strip()))
        if not clean_base:
            clean_base = f"视频{ext}"
        elif not Path(clean_base).suffix:
            clean_base += ext

        duration_ms, poster_jpeg, width, height = probe_video_duration_and_poster(raw_bytes)

        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            video_aid, saved_mime = self._vault.save_asset_bytes(raw_bytes, mime=norm_mime)
            poster_aid, _ = self._vault.save_asset_bytes(poster_jpeg, mime="image/jpeg")

        diag_logger.record(
            "DOC",
            "DOC-VIDEO_IMPORT",
            "import_video_attachment",
            ok=True,
            duration_ms=(time.monotonic() - t0) * 1000.0,
            detail=f"mime={saved_mime},durMs={duration_ms}",
        )
        return {
            "ok": True,
            "id": f"vid-{uuid.uuid4().hex[:10]}",
            "assetId": video_aid,
            "posterAssetId": poster_aid,
            "fileName": clean_base,
            "mime": saved_mime,
            "sizeBytes": len(raw_bytes),
            "durationMs": duration_ms,
            "width": width,
            "height": height,
            "markers": [],
            "transcript": "",
            "segments": [],
        }

    def extract_video_subtitles(self, asset_id: str, diarize: bool = True) -> dict[str, Any]:
        """Decode audio track from encrypted video asset and run offline SenseVoice ASR + Speaker Diarization."""
        from .offline_ai import offline_transcribe_bytes

        aid = str(asset_id or "").strip().lower()
        if not aid:
            return _err("视频资源无效", code="INVALID_ARGUMENT")
        t0 = time.monotonic()

        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            try:
                video_bytes, _ = self._vault.get_asset_bytes(aid)
            except FileNotFoundError:
                return _err("找不到视频资源", code="NOT_FOUND")
            except Exception as exc:
                return _err(f"读取视频失败：{exc}", code="ASSET_ERROR")

        audio_source = _extract_audio_bytes_for_asr(video_bytes)
        asr_res = offline_transcribe_bytes(audio_source, lang="zh", diarize=bool(diarize))
        if not asr_res.get("ok"):
            return _err(str(asr_res.get("error") or "提取字幕失败"), code=str(asr_res.get("code") or "VOICE_ERROR"))

        segments = list(asr_res.get("segments") or [])
        distinct_speakers = {s.get("speaker") for s in segments if s.get("speaker")}
        if len(distinct_speakers) >= 2:
            transcript_str = "\n".join(
                f"{s['speaker']}：{s['text']}" if s.get("speaker") else str(s.get("text") or "")
                for s in segments
                if str(s.get("text") or "").strip()
            ).strip()
        else:
            transcript_str = str(asr_res.get("text") or "").strip()

        diag_logger.record(
            "VOICE",
            "VOICE-VIDEO_SUBS",
            "extract_video_subtitles",
            ok=True,
            duration_ms=(time.monotonic() - t0) * 1000.0,
            detail=f"segs={len(segments)}",
        )
        return {
            "ok": True,
            "transcript": transcript_str,
            "segments": segments,
            "durationMs": int(asr_res.get("durationMs") or 0),
        }
