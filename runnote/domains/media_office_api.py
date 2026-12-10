"""Encrypted media assets, video-to-GIF, Office attachments, and PDF Studio mixin (`runnote/domains/media_office_api.py`)."""

from __future__ import annotations

import base64
import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unicodedata
from pathlib import Path
from typing import Any

from ..crypto import atomic_write_bytes
from ..ocr_client import MAX_OCR_UPLOAD_BYTES
from ..pdf_tools import NormalizedRect
from ..vault import VaultLockedError
from .diag import _decode_data_url, _err, diag_logger

SAFE_EXTERNAL_DOC_EXTS: frozenset[str] = frozenset({
    ".docx", ".doc", ".xlsx", ".xls", ".csv", ".tsv", ".pptx", ".ppt", ".pdf", ".txt", ".md", ".rtf",
})

_MEDIA_MIME_EXT: dict[str, tuple[str, str]] = {
    "image/gif": ("image/gif", ".gif"),
    "image/png": ("image/png", ".png"),
    "image/jpeg": ("image/jpeg", ".jpg"),
    "image/jpg": ("image/jpeg", ".jpg"),
    "image/webp": ("image/webp", ".webp"),
    "image/bmp": ("image/bmp", ".bmp"),
    "image/svg+xml": ("image/svg+xml", ".svg"),
    "image/avif": ("image/avif", ".avif"),
}


def _sniff_media_mime_and_ext(raw: bytes, stored_mime: str = "", file_name: str = "") -> tuple[str, str]:
    """Sniff image/GIF MIME type and file extension from magic bytes first, then declared metadata."""
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if raw.startswith(b"BM"):
        return "image/bmp", ".bmp"
    clean_mime = str(stored_mime or "").split(";")[0].strip().lower()
    if clean_mime in _MEDIA_MIME_EXT:
        return _MEDIA_MIME_EXT[clean_mime]
    ext = Path(str(file_name or "").strip()).suffix.lower()
    for m_val, e_val in _MEDIA_MIME_EXT.values():
        if ext == e_val:
            return m_val, e_val
    return "image/png", ".png"


class MediaOfficeApiMixin:
    """Image/GIF encrypted assets, Office document preview/edit/external launch, and PDF session management."""

    _vault: Any
    _lock: threading.RLock
    _pdf_sessions: Any
    _staged_doc_dirs: set[Path]

    def _cleanup_staged_doc_dirs(self) -> None:
        with self._lock:
            dirs = list(self._staged_doc_dirs)
            self._staged_doc_dirs.clear()
        zero_buf = b"\x00" * 65536
        for d in dirs:
            with contextlib.suppress(OSError):
                if d.is_dir():
                    for root_s, _sub, files in os.walk(d, topdown=False):
                        rp = Path(root_s)
                        for fn in files:
                            fp = rp / fn
                            with contextlib.suppress(OSError):
                                if fp.is_file() and not fp.is_symlink():
                                    sz = min(fp.stat().st_size, 64 * 1024 * 1024)
                                    if sz > 0:
                                        with open(fp, "r+b") as f:
                                            rem = sz
                                            while rem > 0:
                                                step = min(len(zero_buf), rem)
                                                f.write(zero_buf[:step])
                                                rem -= step
                                            f.flush()
                                fp.unlink(missing_ok=True)
            shutil.rmtree(d, ignore_errors=True)

    # ---- Encrypted Assets & Video->GIF ----

    def save_asset(
        self,
        data_url: str,
        mime: str = "image/png",
        note_id: str | None = None,
    ) -> dict[str, Any]:
        should_auto_ocr = False

        def _run():
            nonlocal should_auto_ocr
            asset_id, detected_mime = self._vault.save_asset(data_url, mime=mime or "image/png")
            if note_id and detected_mime.lower().startswith("image/"):
                ocr_pub = self._vault.get_ocr_public_config()
                should_auto_ocr = bool(ocr_pub.get("autoIndex", True))
            return {"ok": True, "assetId": asset_id, "mime": detected_mime}

        res = self._safe_call(_run)
        if res.get("ok") and should_auto_ocr and note_id:
            self.ocr_enqueue_auto_index(str(res["assetId"]), str(note_id))
        return res

    def insert_video_as_gif(self, gif_data_url: str, note_id: str | None = None) -> dict[str, Any]:
        res = self.save_asset(gif_data_url, mime="image/gif", note_id=note_id)
        diag_logger.record("DOC", "DOC-GIF_SAVE", "insert_video_as_gif", ok=bool(res.get("ok")))
        return res

    def get_asset(self, asset_id: str) -> dict[str, Any]:
        def _run():
            data_url, mime = self._vault.get_asset(asset_id)
            return {"ok": True, "assetId": asset_id, "dataUrl": data_url, "mime": mime}

        return self._safe_call(_run)

    def export_media_asset(
        self,
        asset_id: str = "",
        file_name: str = "",
        data_url: str = "",
    ) -> dict[str, Any]:
        aid = str(asset_id or "").strip().lower()
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            try:
                if aid:
                    raw, stored_mime = self._vault.get_asset_bytes(aid)
                elif data_url:
                    raw, stored_mime = _decode_data_url(str(data_url), fallback_mime="image/png")
                else:
                    return _err("缺少图片资源", code="ASSET_ERROR")
            except Exception as exc:
                return _err(str(exc) or "读取图片失败", code="ASSET_ERROR")

        mime, ext = _sniff_media_mime_and_ext(raw, stored_mime, file_name)
        clean_in = unicodedata.normalize("NFC", os.path.basename((file_name or "").strip()))
        clean_base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", clean_in).rstrip(". ")
        stem = Path(clean_base).stem if clean_base else f"runnote_{'gif' if ext == '.gif' else 'image'}_{aid[:8] or 'media'}"
        safe_name = f"{stem}{ext}"
        kind_label = "动图" if ext == ".gif" else "图片"
        chosen = self._pick_save_path(safe_name, (f"{kind_label} (*{ext})", "所有文件 (*.*)"))
        if not chosen:
            return _err("已取消", code="CANCELLED", cancelled=True)
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        try:
            atomic_write_bytes(Path(chosen), raw)
            diag_logger.record("DOC", "MEDIA-EXPORT", "export_media_asset", ok=True, detail=ext)
            return {"ok": True, "path": chosen, "mime": mime, "ext": ext, "sizeBytes": len(raw)}
        except OSError as exc:
            return _err(str(exc) or "保存失败", code="IO_ERROR")

    def replace_note_asset(
        self,
        note_id: str,
        old_asset_id: str,
        data_url: str,
        mime: str = "image/jpeg",
    ) -> dict[str, Any]:
        def _run():
            res = self._vault.replace_note_asset(
                note_id,
                old_asset_id,
                data_url,
                mime=mime or "image/jpeg",
                mark_ocr_indexed=True,
            )
            return {"ok": True, **res}

        out = self._safe_call(_run)
        if out.get("ok") and isinstance(out.get("summary"), dict):
            self._schedule_autopush_if_needed(note_id, out["summary"])
        return out

    # ---- PDF Multi-Zone Studio ----

    def pdf_pick_and_open(self) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        chosen = self._pick_open_path(
            ("PDF 与图片 (*.pdf;*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.gif)", "PDF 文档 (*.pdf)", "所有文件 (*.*)")
        )
        if not chosen:
            return _err("已取消", code="CANCELLED", cancelled=True)
        p = Path(chosen)
        if p.suffix.lower() != ".pdf":
            try:
                raw = p.read_bytes()
            except OSError as exc:
                return _err(f"读取失败：{exc}", code="IO_ERROR")
            if len(raw) > MAX_OCR_UPLOAD_BYTES:
                return _err("文件体积过大", code="PAYLOAD_TOO_LARGE")
            ext = p.suffix.lower().lstrip(".")
            mime_map = {
                "jpg": "image/jpeg",
                "jpeg": "image/jpeg",
                "png": "image/png",
                "webp": "image/webp",
                "gif": "image/gif",
                "bmp": "image/bmp",
            }
            mime = mime_map.get(ext, "image/png")
            return {
                "ok": True,
                "kind": "image",
                "fileName": unicodedata.normalize("NFC", p.name),
                "dataUrl": f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}",
            }
        try:
            info = self._pdf_sessions.open_file(p)
            return {"ok": True, "kind": "pdf", **info}
        except Exception as exc:
            return _err(f"打开 PDF 失败：{exc}", code="PDF_ERROR")

    def pdf_open_data_url(self, data_url: str, file_name: str = "文档.pdf") -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        try:
            raw_bytes, _ = _decode_data_url(data_url)
            info = self._pdf_sessions.open_bytes(raw_bytes, file_name=file_name or "文档.pdf")
            return {"ok": True, "kind": "pdf", **info}
        except Exception as exc:
            return _err(f"打开 PDF 失败：{exc}", code="PDF_ERROR")

    def pdf_render_page(self, session_id: str, page_number: int = 1, max_side: int = 1280) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        try:
            res = self._pdf_sessions.render_page(session_id, int(page_number), max_side=int(max_side))
            return {"ok": True, **res}
        except KeyError:
            return _err("PDF 会话已过期", code="NOT_FOUND")
        except Exception as exc:
            return _err(f"渲染失败：{exc}", code="PDF_ERROR")

    def pdf_recognize_zones(
        self,
        session_id: str,
        config: dict[str, Any] | None = None,
        note_id: str | None = None,
        job_id: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")

        cfg = config if isinstance(config, dict) else {}
        z_main = NormalizedRect.from_any(cfg.get("main"))
        z_header = NormalizedRect.from_any(cfg.get("header"))
        z_footer = NormalizedRect.from_any(cfg.get("footer"))
        mirror_even = bool(cfg.get("mirrorEven", False))
        page_spec = str(cfg.get("pageRange") or cfg.get("pages") or "").strip()

        try:
            res = self._pdf_sessions.recognize_zones(
                session_id,
                z_main=z_main,
                z_header=z_header,
                z_footer=z_footer,
                mirror_even=mirror_even,
                page_spec=page_spec,
                job_id=job_id,
            )
        except ValueError as exc:
            return _err(str(exc), code="INVALID_ARGUMENT")
        except KeyError:
            return _err("PDF 会话已过期", code="NOT_FOUND")
        except Exception as exc:
            return _err(f"识别失败：{exc}", code="OCR_ERROR")

        if not res.get("ok"):
            err_msg = str(res.get("error") or "识别失败")
            return _err(err_msg, code=res.get("code") or "OCR_ERROR", cancelled=bool(res.get("cancelled", False)))

        index_text = str((res.get("merged") or {}).get("text") or (res.get("main") or {}).get("text") or "").strip()
        updated = False
        if note_id and index_text:
            with self._lock:
                if self._vault.is_unlocked and self._vault.has_note(note_id):
                    idx_res = self._vault.update_note_ocr_text(note_id, index_text, append=True)
                    updated = bool(idx_res.get("updated", False))

        return {**res, "updated": updated}

    def pdf_get_job_progress(self, job_id: str) -> dict[str, Any]:
        return self._pdf_sessions.get_job(job_id)

    def pdf_cancel_job(self, job_id: str) -> dict[str, Any]:
        cancelled = self._pdf_sessions.cancel_job(job_id)
        return {"ok": True, "cancelled": cancelled}

    def pdf_close_session(self, session_id: str) -> dict[str, Any]:
        self._pdf_sessions.close_session(session_id)
        return {"ok": True}

    # ---- Inline Office / Document / Spreadsheet / Presentation Attachments ----

    def office_pick_file(self, note_id: str | None = None) -> dict[str, Any]:
        return self.office_import_attachment("", "", note_id=note_id)

    def office_create_blank(self, kind: str = "doc") -> dict[str, Any]:
        from ..office_codec import create_blank_office_bytes

        try:
            with self._lock:
                self._vault._require_unlocked()
            raw, fname, mime, doc_kind = create_blank_office_bytes(kind)
            with self._lock:
                aid, saved_mime = self._vault.save_asset_bytes(raw, mime=mime)
            diag_logger.record("DOC", "DOC-CREATE_BLANK", "office_create_blank", ok=True, detail=f"kind={doc_kind}")
            return {
                "ok": True,
                "assetId": aid,
                "fileName": fname,
                "mime": saved_mime,
                "docKind": doc_kind,
                "sizeBytes": len(raw),
            }
        except Exception as exc:
            return self._map_exception(exc)

    def office_parse_asset(self, asset_id: str, file_name: str = "", mime: str = "") -> dict[str, Any]:
        from ..office_codec import parse_office_bytes

        try:
            with self._lock:
                raw, stored_mime = self._vault.get_asset_bytes(str(asset_id or "").strip().lower())
            eff_mime = mime or stored_mime
            parsed = parse_office_bytes(raw, file_name=file_name, mime=eff_mime)
            if parsed.get("docKind") == "pdf":
                sess = self._pdf_sessions.open_bytes(raw, file_name=file_name or "文档.pdf")
                parsed["pdfSession"] = sess
            return {"ok": True, **parsed}
        except Exception as exc:
            diag_logger.record("DOC", "DOC-PARSE_ERR", "office_parse_asset", ok=False, detail=str(exc))
            return self._map_exception(exc)

    def office_save_edited(self, payload: dict[str, Any], file_name: str = "", mime: str = "") -> dict[str, Any]:
        from ..office_codec import build_office_bytes, classify_doc_kind

        try:
            with self._lock:
                self._vault._require_unlocked()
            norm_fname = unicodedata.normalize("NFC", file_name or "")
            raw, out_mime, out_name = build_office_bytes(payload or {}, file_name=norm_fname, mime=mime)
            with self._lock:
                aid, saved_mime = self._vault.save_asset_bytes(raw, mime=out_mime)
            doc_kind = classify_doc_kind(out_name, saved_mime)
            diag_logger.record("DOC", "DOC-SAVE", "office_save_edited", ok=True, detail=f"kind={doc_kind}")
            return {
                "ok": True,
                "assetId": aid,
                "fileName": out_name,
                "mime": saved_mime,
                "docKind": doc_kind,
                "sizeBytes": len(raw),
            }
        except Exception as exc:
            diag_logger.record("DOC", "DOC-SAVE_ERR", "office_save_edited", ok=False, detail=str(exc))
            return self._map_exception(exc)

    def office_export_asset(self, asset_id: str, file_name: str = "") -> dict[str, Any]:
        from ..office_codec import normalize_doc_mime_and_ext

        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            try:
                raw, stored_mime = self._vault.get_asset_bytes(str(asset_id or "").strip().lower())
            except Exception as exc:
                return _err(str(exc) or "读取文档失败", code="ASSET_ERROR")

        _, ext = normalize_doc_mime_and_ext(file_name, stored_mime)
        clean_in = unicodedata.normalize("NFC", os.path.basename((file_name or "").strip()))
        safe_name = clean_in or f"文档{ext}"
        if ext and not Path(safe_name).suffix:
            safe_name += ext
        ftypes = (
            (f"文档 (*{Path(safe_name).suffix.lower()})", "所有文件 (*.*)")
            if Path(safe_name).suffix
            else ("所有文件 (*.*)",)
        )
        chosen = self._pick_save_path(safe_name, ftypes)
        if not chosen:
            return _err("已取消", code="CANCELLED", cancelled=True)
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        try:
            atomic_write_bytes(Path(chosen), raw)
            return {"ok": True, "path": chosen}
        except OSError as exc:
            return _err(str(exc) or "导出失败", code="IO_ERROR")

    def office_open_external(self, asset_id: str, file_name: str = "") -> dict[str, Any]:
        from ..office_codec import normalize_doc_mime_and_ext

        try:
            with self._lock:
                raw, stored_mime = self._vault.get_asset_bytes(str(asset_id or "").strip().lower())
            _, ext = normalize_doc_mime_and_ext(file_name, stored_mime)
            clean_in = unicodedata.normalize("NFC", os.path.basename((file_name or "").strip()))
            raw_base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", clean_in).rstrip(". ")
            safe_name = raw_base or f"文档{ext}"
            if not Path(safe_name).suffix and ext:
                safe_name += ext
            if Path(safe_name).suffix.lower() not in SAFE_EXTERNAL_DOC_EXTS:
                raise ValueError("不支持外部打开该格式")

            stage_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_doc_{os.getpid()}_"))
            if sys.platform != "win32":
                with contextlib.suppress(OSError):
                    os.chmod(stage_dir, 0o700)
            with self._lock:
                if not self._vault.is_unlocked:
                    shutil.rmtree(stage_dir, ignore_errors=True)
                    raise VaultLockedError("尚未解锁")
                self._staged_doc_dirs.add(stage_dir)
            out_path = stage_dir / safe_name
            atomic_write_bytes(out_path, raw, mode=0o600)
            if sys.platform == "win32":
                os.startfile(str(out_path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(out_path)])
            else:
                subprocess.Popen(["xdg-open", str(out_path)])
            diag_logger.record("DOC", "DOC-OPEN_EXT", "office_open_external", ok=True, detail=Path(safe_name).suffix.lower())
            return {"ok": True, "path": str(out_path)}
        except Exception as exc:
            diag_logger.record("DOC", "DOC-OPEN_EXT_ERR", "office_open_external", ok=False, detail=str(exc))
            return self._map_exception(exc)
