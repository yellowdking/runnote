"""Pure on-device OCR, background auto-OCR worker, and Voice ASR/Translation mixin (`runnote/domains/ai_services_api.py`)."""

from __future__ import annotations

import contextlib
import queue
import threading
import time
from typing import Any

from ..ocr_client import MAX_OCR_UPLOAD_BYTES, is_long_screenshot_bytes, is_pdf_bytes, ocr_ping, ocr_recognize_bytes
from ..voice_client import voice_ping, voice_transcribe_bytes, voice_translate_text
from .diag import _decode_data_url, _err, diag_logger
from .offline_ai import ensure_offline_models, offline_voice_ping, warmup_offline_voice_async


class AiServicesApiMixin:
    """On-device OCR recognition/indexing, background auto-OCR worker, and Voice ASR + translation endpoints."""

    _vault: Any
    _lock: threading.RLock
    _auto_ocr_queue: queue.Queue[tuple[int, str, str] | None]
    _auto_ocr_inflight: set[tuple[int, str, str]]
    _auto_ocr_epoch: int
    _auto_ocr_worker: threading.Thread | None

    def _clear_auto_ocr_queue(self, *, stop_worker: bool = False) -> None:
        worker: threading.Thread | None = None
        with self._lock:
            self._auto_ocr_epoch += 1
            self._auto_ocr_inflight.clear()
            while True:
                try:
                    self._auto_ocr_queue.get_nowait()
                    self._auto_ocr_queue.task_done()
                except queue.Empty:
                    break
            if stop_worker and self._auto_ocr_worker is not None and self._auto_ocr_worker.is_alive():
                worker = self._auto_ocr_worker
                self._auto_ocr_queue.put(None)
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=15.0)

    def _ensure_auto_ocr_worker(self) -> None:
        with self._lock:
            if self._auto_ocr_worker is None or not self._auto_ocr_worker.is_alive():
                t = threading.Thread(target=self._auto_ocr_loop, name="runnote-auto-ocr", daemon=True)
                self._auto_ocr_worker = t
                t.start()

    def _auto_ocr_loop(self) -> None:
        while True:
            item = self._auto_ocr_queue.get()
            try:
                if item is None:
                    return
                epoch, asset_id, note_id = item
                try:
                    with self._lock:
                        if epoch != self._auto_ocr_epoch or not self._vault.is_unlocked:
                            continue
                    with contextlib.suppress(Exception):
                        self._ocr_recognize_asset_for_epoch(asset_id, note_id, epoch)
                finally:
                    with self._lock:
                        self._auto_ocr_inflight.discard((epoch, asset_id, note_id))
            finally:
                self._auto_ocr_queue.task_done()

    def ocr_get_config(self) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, **self._vault.get_ocr_public_config()})

    def ocr_save_config(
        self,
        host: Any = "",
        port: int | str = 0,
        auto_index: bool | None = None,
        mode: str = "offline",
        scheme: str = "",
    ) -> dict[str, Any]:
        def _run():
            saved = self._vault.save_ocr_config(host, port, auto_index, mode, scheme)
            diag_logger.record("OCR", "OCR-CONFIG_SAVE", "ocr_save_config", ok=True, detail=f"autoIndex={saved.get('autoIndex')}")
            return {"ok": True, **saved}

        return self._safe_call(_run)

    def ocr_ping(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        t0 = time.monotonic()
        res = ocr_ping()
        diag_logger.record("OCR", "OCR-PING_OFFLINE", "ocr_ping", ok=bool(res.get("ok")), duration_ms=(time.monotonic() - t0) * 1000.0)
        return res

    def _ocr_recognize_bytes_and_index(
        self,
        raw_bytes: bytes,
        mime: str,
        *,
        note_id: str | None = None,
        asset_id: str | None = None,
        update_index: bool = False,
        append: bool = True,
        fmt: str = "text",
        expected_epoch: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(raw_bytes, (bytes, bytearray, memoryview)) or len(raw_bytes) == 0:
            return _err("图片数据无效", code="INVALID_IMAGE")
        if len(raw_bytes) > MAX_OCR_UPLOAD_BYTES:
            return _err("文件体积过大", code="PAYLOAD_TOO_LARGE")

        clean_fmt = (fmt or "text").strip().lower()
        eff_fmt = clean_fmt if clean_fmt in ("text", "markdown", "json") else "text"
        if eff_fmt == "markdown" and not is_pdf_bytes(raw_bytes) and is_long_screenshot_bytes(raw_bytes):
            eff_fmt = "text"

        t0 = time.monotonic()
        res = ocr_recognize_bytes(bytes(raw_bytes), mime=mime, fmt=eff_fmt)
        dur_ms = (time.monotonic() - t0) * 1000.0
        if not isinstance(res, dict) or not res.get("ok"):
            err_msg = str((res or {}).get("error") or "识别失败")
            diag_logger.record("OCR", "OCR-RECOGNIZE_FAIL", "recognize", ok=False, duration_ms=dur_ms, detail=err_msg)
            return _err(err_msg, code=(res or {}).get("code") or "OCR_ERROR")

        text, updated = str(res.get("text") or "").strip(), False
        if update_index and note_id and text:
            with self._lock:
                if (
                    (expected_epoch is None or expected_epoch == self._auto_ocr_epoch)
                    and self._vault.is_unlocked
                    and self._vault.has_note(note_id)
                ):
                    updated = bool(self._vault.update_note_ocr_text(note_id, text, append=append).get("updated", False))
                    if asset_id:
                        self._vault.record_note_ocr_asset(note_id, asset_id)

        diag_logger.record("OCR", "OCR-RECOGNIZE_OK", "recognize", ok=True, duration_ms=dur_ms, detail=f"fmt={eff_fmt}")
        return {"ok": True, "text": text, "format": eff_fmt, "elapsedMs": int(res.get("elapsedMs") or 0), "updated": updated}

    def ocr_enqueue_auto_index(self, asset_id: str, note_id: str) -> dict[str, Any]:
        aid, nid = str(asset_id or "").strip().lower(), str(note_id or "").strip()
        if not aid or not nid:
            return _err("参数无效", code="INVALID_ARGUMENT")
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            ocr_pub = self._vault.get_ocr_public_config()
            if not ocr_pub.get("autoIndex", True):
                return {"ok": True, "queued": False}
            item = (self._auto_ocr_epoch, aid, nid)
            if item in self._auto_ocr_inflight:
                return {"ok": True, "queued": False, "deduped": True}
            self._auto_ocr_inflight.add(item)
            self._ensure_auto_ocr_worker()
            self._auto_ocr_queue.put(item)
        return {"ok": True, "queued": True}

    def _ocr_recognize_asset_for_epoch(self, asset_id: str, note_id: str, epoch: int) -> dict[str, Any]:
        # Note: if `ocr_recognize_asset` was patched on the instance (e.g. in unit tests), call it directly
        if "ocr_recognize_asset" in getattr(self, "__dict__", {}):
            return self.ocr_recognize_asset(asset_id, note_id, True, fmt="text")
        with self._lock:
            if epoch != self._auto_ocr_epoch or not self._vault.is_unlocked:
                return _err("已取消", code="CANCELLED")
            try:
                raw_bytes, mime = self._vault.get_asset_bytes(asset_id)
            except Exception as exc:
                return _err(str(exc), code="NOT_FOUND")
        return self._ocr_recognize_bytes_and_index(
            raw_bytes, mime, note_id=note_id, asset_id=asset_id, update_index=True, append=True, fmt="text", expected_epoch=epoch
        )

    def ocr_recognize_asset(self, asset_id: str, note_id: str | None = None, update_index: bool = True, fmt: str = "text") -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            try:
                raw_bytes, mime = self._vault.get_asset_bytes(asset_id)
            except FileNotFoundError:
                return _err("找不到图片资源", code="NOT_FOUND")
            except ValueError as exc:
                return _err(str(exc), code="INVALID_ARGUMENT")
            except Exception as exc:
                return _err(f"读取图片失败：{exc}", code="INTERNAL_ERROR")
        return self._ocr_recognize_bytes_and_index(
            raw_bytes, mime, note_id=note_id, asset_id=asset_id, update_index=bool(update_index), append=True, fmt=fmt
        )

    def ocr_recognize_data_url(self, data_url: str, note_id: str | None = None, update_index: bool = False, fmt: str = "text") -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            note_type = self._vault.get_note_type(note_id, "text") if note_id else "text"
        if isinstance(data_url, str) and len(data_url) > (MAX_OCR_UPLOAD_BYTES * 4 // 3) + 65536:
            return _err("文件体积过大", code="PAYLOAD_TOO_LARGE")
        try:
            raw_bytes, mime = _decode_data_url(data_url)
        except Exception as exc:
            return _err(f"图片数据无效：{exc}", code="INVALID_ARGUMENT")
        return self._ocr_recognize_bytes_and_index(
            raw_bytes, mime, note_id=note_id, update_index=bool(update_index), append=(note_type == "text"), fmt=fmt
        )

    def voice_get_config(self) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, **self._vault.get_voice_public_config()})

    def voice_save_config(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        def _run():
            saved = self._vault.save_voice_config()
            warmup_offline_voice_async()
            diag_logger.record("VOICE", "VOICE-CONFIG_SAVE", "voice_save_config", ok=True, detail="mode=offline")
            return {"ok": True, **saved}

        return self._safe_call(_run)

    def voice_prepare_offline_models(self) -> dict[str, Any]:
        t0 = time.monotonic()
        try:
            ensure_offline_models()
            warmup_offline_voice_async()
            res = offline_voice_ping()
            diag_logger.record("VOICE", "VOICE-OFFLINE_PREP", "voice_prepare_offline_models", ok=bool(res.get("ok")), duration_ms=(time.monotonic() - t0) * 1000.0)
            return res
        except Exception as exc:
            diag_logger.record("VOICE", "VOICE-OFFLINE_PREP_ERR", "voice_prepare_offline_models", ok=False, detail=str(exc))
            return _err("下载离线包失败", code="DOWNLOAD_FAILED")

    def voice_ping(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        t0 = time.monotonic()
        res = voice_ping()
        diag_logger.record("VOICE", "VOICE-PING_OFFLINE", "voice_ping", ok=bool(res.get("ok")), duration_ms=(time.monotonic() - t0) * 1000.0)
        return res

    def _transcribe_raw_and_index(
        self,
        raw_bytes: bytes,
        note_id: str | None,
        offset_ms: int,
        lang: str,
    ) -> dict[str, Any]:
        t0 = time.monotonic()
        res = voice_transcribe_bytes(raw_bytes, lang=lang or "zh")
        dur_ms = (time.monotonic() - t0) * 1000.0
        if not res.get("ok"):
            diag_logger.record("VOICE", "VOICE-ASR_FAIL", "transcribe", ok=False, duration_ms=dur_ms)
            return _err(str(res.get("error") or "语音转文字失败"), code=str(res.get("code") or "VOICE_ERROR"))

        base_off = max(0, int(offset_ms or 0))
        shifted = [
            {
                "startMs": int(s["startMs"]) + base_off,
                "endMs": int(s["endMs"]) + base_off,
                "text": s["text"],
                **({"speaker": str(s["speaker"])} if s.get("speaker") else {}),
                **({"speakerId": int(s["speakerId"])} if s.get("speakerId") is not None else {}),
            }
            for s in (res.get("segments") or [])
        ]
        txt = str(res.get("text") or "").strip()
        if note_id and txt:
            with self._lock:
                if self._vault.is_unlocked and self._vault.has_note(str(note_id)):
                    self._vault.update_note_ocr_text(str(note_id), txt, append=True)
        diag_logger.record("VOICE", "VOICE-ASR_OK", "transcribe", ok=True, duration_ms=dur_ms)
        return {
            "ok": True,
            "text": txt,
            "segments": shifted,
            "durationMs": int(res.get("durationMs") or 0),
            "elapsedMs": int(res.get("elapsedMs") or 0),
        }

    def voice_transcribe_asset(self, asset_id: str, note_id: str | None = None, offset_ms: int = 0, lang: str = "zh") -> dict[str, Any]:
        from ..vault_codec import read_encrypted_asset_file

        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            try:
                raw_bytes, _ = read_encrypted_asset_file(self._vault.assets_dir, self._vault._require_unlocked(), str(asset_id or "").strip().lower())
            except Exception as exc:
                return _err(str(exc) or "读取音频资源失败", code="ASSET_ERROR")
        return self._transcribe_raw_and_index(raw_bytes, note_id, offset_ms, lang)

    def voice_transcribe_segment(self, asset_or_data: str | bytes, note_id: str | None = None, offset_ms: int = 0, lang: str = "zh") -> dict[str, Any]:
        if isinstance(asset_or_data, str) and not asset_or_data.strip().lower().startswith("data:"):
            return self.voice_transcribe_asset(asset_or_data, note_id=note_id, offset_ms=offset_ms, lang=lang)
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        try:
            raw_bytes = bytes(asset_or_data) if isinstance(asset_or_data, (bytes, bytearray, memoryview)) else _decode_data_url(str(asset_or_data))[0]
        except Exception as exc:
            return _err(f"音频数据无效：{exc}", code="BAD_REQUEST")
        return self._transcribe_raw_and_index(raw_bytes, note_id, offset_ms, lang)

    def voice_translate(self, text: str, target_lang: str = "en", source_lang: str = "auto") -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        t0 = time.monotonic()
        res = voice_translate_text(text or "", target_lang=target_lang or "en", source_lang=source_lang or "auto")
        diag_logger.record("VOICE", "VOICE-TRANSLATE", "voice_translate", ok=bool(res.get("ok")), duration_ms=(time.monotonic() - t0) * 1000.0)
        return res

    voice_translate_text = voice_translate
