"""OCR Hub, background auto-OCR worker, and Voice ASR/Translation mixin (`runnote/domains/ai_services_api.py`)."""

from __future__ import annotations

import contextlib, queue, threading, time
from typing import Any

from ..ocr_client import MAX_OCR_UPLOAD_BYTES
from ..vault import DEFAULT_OCR_PORT, VaultLockedError
from .diag import _decode_data_url, _err, diag_logger
from .offline_ai import (
    ensure_offline_models, offline_ocr_ping, offline_ocr_recognize_bytes,
    offline_transcribe_bytes, offline_translate_text, offline_voice_ping, warmup_offline_voice_async,
)
from .relay_gate import RelayGate


class AiServicesApiMixin:
    """OCR recognition/indexing, background auto-OCR worker, and Voice ASR + translation endpoints."""

    _vault: Any
    _lock: threading.RLock
    _auto_ocr_queue: queue.Queue[tuple[int, str, str] | None]
    _auto_ocr_inflight: set[tuple[int, str, str]]
    _auto_ocr_epoch: int
    _auto_ocr_worker: threading.Thread | None

    def _clear_auto_ocr_queue(self, *, stop_worker: bool = False) -> None:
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
                self._auto_ocr_queue.put(None)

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
                        self.ocr_recognize_asset(asset_id, note_id, True, fmt="text")
                finally:
                    with self._lock:
                        self._auto_ocr_inflight.discard((epoch, asset_id, note_id))
            finally:
                self._auto_ocr_queue.task_done()

    def ocr_get_config(self) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, **self._vault.get_ocr_public_config()})

    def ocr_save_config(
        self, host: str = "", port: int | str = 0, auto_index: bool = True, mode: str = "", scheme: str = ""
    ) -> dict[str, Any]:
        def _run():
            from .. import ocr_client
            ocr_client.clear_session_cache()
            p_in = port if port not in (None, "", 0, "0") else None
            saved = self._vault.save_ocr_config(host or "", p_in, bool(auto_index), mode or "", scheme or "")
            diag_logger.record("OCR", "OCR-CONFIG_SAVE", "ocr_save_config", ok=True, detail=f"mode={saved.get('mode')}")
            return {"ok": True, **saved}
        return self._safe_call(_run)

    def ocr_use_cn_relay(self, passcode: str = "") -> dict[str, Any]:
        ok_pass, msg_or_mode = RelayGate.verify_seven_tap_passcode(passcode)
        if not ok_pass:
            diag_logger.record("OCR", "OCR-PASSCODE_FAIL", "ocr_use_cn_relay", ok=False)
            return _err(msg_or_mode)

        def _run():
            from .. import ocr_client
            ocr_client.clear_session_cache()
            c = self._vault.get_ocr_public_config()
            saved = self._vault.save_ocr_config(c.get("host", ""), c.get("port"), bool(c.get("autoIndex", True)), msg_or_mode, c.get("scheme", ""))
            diag_logger.record("OCR", "OCR-MODE_CN", "ocr_use_cn_relay", ok=True)
            return {"ok": True, **saved}
        return self._safe_call(_run)

    @staticmethod
    def _format_ocr_host_arg(target_host: str, eff_scheme: str) -> str:
        if eff_scheme == "https" and target_host and not target_host.startswith(("http://", "https://")):
            fmt_h = f"[{target_host}]" if (":" in target_host and not target_host.startswith("[")) else target_host
            return f"https://{fmt_h}"
        return target_host

    def _resolve_ocr_target(self, host: str = "", port: int | str = 0, mode: str = "", scheme: str = "") -> tuple[str, int, str, str]:
        with self._lock:
            saved = (
                self._vault.get_ocr_public_config()
                if self._vault.is_unlocked
                else {"mode": "builtin", "scheme": "http", "host": "", "port": DEFAULT_OCR_PORT}
            )
        req_mode, req_scheme = str(mode or "").strip().lower(), str(scheme or "").strip().lower()
        raw_host, raw_port = str(host or "").strip(), (port if port not in (None, "", 0, "0") else None)
        saved_scheme = "https" if str(saved.get("scheme") or "").strip().lower() == "https" else "http"
        eff_mode = req_mode or ("custom" if raw_host else RelayGate.normalize_mode(saved.get("mode")))

        if eff_mode in ("builtin", "offline") and not raw_host:
            return "", DEFAULT_OCR_PORT, eff_mode, "http"
        if eff_mode == "builtin_cn" and not raw_host:
            from ..ocr_client import _unseal_builtin_ocr_endpoint
            b_host, b_port = _unseal_builtin_ocr_endpoint()
            return b_host, b_port, "builtin_cn", "http"

        from ..vault_codec import normalize_ocr_endpoint
        cand_host = raw_host or str(saved.get("host") or "").strip()
        def_sch = req_scheme if req_scheme in ("http", "https") else (saved_scheme if (not raw_host or raw_host == saved.get("host")) else "http")
        if not cand_host:
            return "", int(raw_port if raw_port is not None else saved["port"]), "custom", def_sch
        eff_port_in = raw_port if raw_port is not None else (None if "://" in cand_host else saved["port"])
        clean_host, clean_port, clean_sch = normalize_ocr_endpoint(cand_host, eff_port_in, def_sch)
        return str(clean_host), int(clean_port), "custom", clean_sch

    def ocr_ping(self, host: str = "", port: int | str = 0, mode: str = "", scheme: str = "") -> dict[str, Any]:
        t0 = time.monotonic()
        try:
            target_host, target_port, eff_mode, eff_scheme = self._resolve_ocr_target(host, port, mode, scheme)
        except ValueError as exc:
            return _err(str(exc), code="INVALID_ENDPOINT")
        except Exception:
            return _err("读取配置失败", code="OCR_CONFIG_ERROR")
        if eff_mode == "offline" and not target_host:
            res = offline_ocr_ping()
            diag_logger.record("OCR", "OCR-PING_OFFLINE", "ocr_ping", ok=bool(res.get("ok")), duration_ms=(time.monotonic() - t0) * 1000.0)
            return res
        if RelayGate.is_network_blocked(eff_mode):
            diag_logger.record("OCR", "OCR-BLOCKED", "ocr_ping", ok=False, detail=f"mode={eff_mode}")
            return _err("连接失败", code=RelayGate.disabled_error_code("ocr"))
        if not target_host:
            return _err("请输入服务地址", code="OCR_NOT_CONFIGURED")

        try:
            from .. import ocr_client
            res = ocr_client.ocr_ping(self._format_ocr_host_arg(target_host, eff_scheme), target_port)
            dur_ms = (time.monotonic() - t0) * 1000.0
            if isinstance(res, dict):
                if "error" in res:
                    res = {**res, "error": ocr_client.redact_builtin_ocr(str(res["error"]))}
                diag_logger.record("OCR", "OCR-PING", "ocr_ping", ok=bool(res.get("ok")), duration_ms=dur_ms)
                return res
            return _err("无法连接识别服务", code="OCR_ERROR")
        except Exception as exc:
            diag_logger.record("OCR", "OCR-PING_ERR", "ocr_ping", ok=False, detail=str(exc))
            return _err("无法连接识别服务", code="OCR_ERROR")

    def _ocr_recognize_bytes_and_index(
        self, raw_bytes: bytes, mime: str, *, note_id: str | None = None, asset_id: str | None = None,
        update_index: bool = False, append: bool = True, fmt: str = "text",
    ) -> dict[str, Any]:
        if not isinstance(raw_bytes, (bytes, bytearray, memoryview)) or len(raw_bytes) == 0:
            return _err("图片数据无效", code="INVALID_IMAGE")
        if len(raw_bytes) > MAX_OCR_UPLOAD_BYTES:
            return _err("文件体积过大", code="PAYLOAD_TOO_LARGE")

        try:
            target_host, target_port, eff_mode, eff_scheme = self._resolve_ocr_target()
        except ValueError as exc:
            return _err(str(exc), code="INVALID_ENDPOINT")
        except Exception:
            return _err("读取配置失败", code="OCR_CONFIG_ERROR")

        clean_fmt = (fmt or "text").strip().lower()
        eff_fmt = clean_fmt if clean_fmt in ("text", "markdown", "json") else "text"
        t0 = time.monotonic()

        if eff_mode == "offline" and not target_host:
            res = offline_ocr_recognize_bytes(bytes(raw_bytes), mime_type=mime)
        else:
            if RelayGate.is_network_blocked(eff_mode):
                return _err("连接失败", code=RelayGate.disabled_error_code("ocr"))
            if not target_host:
                return _err("未配置自定义中继", code="OCR_NOT_CONFIGURED")
            try:
                from .. import ocr_client
                is_pdf = "pdf" in (mime or "").lower() or bytes(raw_bytes[:5]) == b"%PDF-"
                if eff_fmt == "markdown" and not is_pdf and ocr_client.is_long_screenshot_bytes(raw_bytes):
                    eff_fmt = "text"
                res = ocr_client.ocr_recognize_bytes(
                    raw_bytes, mime=mime, host=self._format_ocr_host_arg(target_host, eff_scheme), port=target_port, fmt=eff_fmt,
                )
            except Exception as exc:
                diag_logger.record("OCR", "OCR-RECOGNIZE_ERR", "recognize", ok=False, detail=str(exc))
                return _err("识别请求失败", code="OCR_ERROR")

        dur_ms = (time.monotonic() - t0) * 1000.0
        if not isinstance(res, dict) or not res.get("ok"):
            from ..ocr_client import redact_builtin_ocr
            err_msg = redact_builtin_ocr(str((res or {}).get("error") or "识别失败"))
            diag_logger.record("OCR", "OCR-RECOGNIZE_FAIL", "recognize", ok=False, duration_ms=dur_ms, detail=err_msg)
            return _err(err_msg, code=(res or {}).get("code") or "OCR_ERROR")

        text, updated = str(res.get("text") or "").strip(), False
        if update_index and note_id and text:
            with self._lock:
                if self._vault.is_unlocked and self._vault.has_note(note_id):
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
            ocr_mode = str(ocr_pub.get("mode") or "")
            if not (ocr_pub.get("autoIndex") and ocr_pub.get("configured") and (ocr_mode == "offline" or not RelayGate.is_network_blocked(ocr_mode))):
                return {"ok": True, "queued": False}
            item = (self._auto_ocr_epoch, aid, nid)
            if item in self._auto_ocr_inflight:
                return {"ok": True, "queued": False, "deduped": True}
            self._auto_ocr_inflight.add(item)
            self._ensure_auto_ocr_worker()
            self._auto_ocr_queue.put(item)
        return {"ok": True, "queued": True}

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
        return self._ocr_recognize_bytes_and_index(raw_bytes, mime, note_id=note_id, asset_id=asset_id, update_index=bool(update_index), append=True, fmt=fmt)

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
        return self._ocr_recognize_bytes_and_index(raw_bytes, mime, note_id=note_id, update_index=bool(update_index), append=(note_type == "text"), fmt=fmt)

    def _resolve_voice_target(self, host_override: str = "", port_override: int | str = 0, mode_override: str = "", scheme_override: str = "") -> tuple[str, int, str]:
        from ..voice_client import DEFAULT_VOICE_PORT, _unseal_builtin_voice_endpoint, parse_voice_endpoint
        eff_mode, req_scheme = (mode_override or "").strip().lower(), (scheme_override or "").strip().lower()
        raw_port = port_override if port_override not in (None, "", 0, "0") else None
        raw_host_ov, saved_scheme, saved_host, saved_port = str(host_override or "").strip(), "http", "", None
        if not eff_mode or not raw_host_ov:
            with self._lock:
                if self._vault.is_unlocked:
                    vcfg = self._vault.get_voice_public_config()
                    saved_scheme = "https" if str(vcfg.get("scheme") or "").strip().lower() == "https" else "http"
                    saved_host, saved_port = str(vcfg.get("host") or "").strip(), int(vcfg.get("port") or DEFAULT_VOICE_PORT)
                    if not eff_mode:
                        eff_mode = RelayGate.normalize_mode(vcfg.get("mode"))
                elif not eff_mode:
                    raise VaultLockedError("请先解锁")

        if eff_mode in ("builtin", "offline") and not raw_host_ov:
            return "", DEFAULT_VOICE_PORT, eff_mode
        if eff_mode == "builtin_cn" and not raw_host_ov:
            b_host, b_port = _unseal_builtin_voice_endpoint()
            return b_host, b_port, "builtin_cn"

        host_val = raw_host_ov or (saved_host if eff_mode == "custom" else "")
        if not host_val:
            return "", int(raw_port if raw_port is not None else (saved_port or DEFAULT_VOICE_PORT)), "custom"
        def_sch = req_scheme if req_scheme in ("http", "https") else (saved_scheme if (not raw_host_ov or host_val == saved_host) else "http")
        ep_in = host_val
        if "://" not in ep_in and def_sch == "https":
            ep_in = f"https://{f'[{ep_in}]' if (':' in ep_in and not ep_in.startswith('[')) else ep_in}"
        eff_port_in = raw_port if raw_port is not None else (None if "://" in raw_host_ov else saved_port)
        ep = parse_voice_endpoint(ep_in, eff_port_in)
        if ep.scheme == "https":
            return f"https://{f'[{ep.host}]' if (':' in ep.host and not ep.host.startswith('[')) else ep.host}", ep.port, "custom"
        return ep.host, ep.port, "custom"

    def voice_get_config(self) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, **self._vault.get_voice_public_config()})

    def voice_save_config(self, host: str = "", port: int | str = 0, mode: str = "", scheme: str = "") -> dict[str, Any]:
        def _run():
            from ..voice_client import clear_voice_session_cache
            clear_voice_session_cache()
            p_in = port if port not in (None, "", 0, "0") else None
            saved = self._vault.save_voice_config(host=host, port=p_in, mode=mode, scheme=scheme)
            if saved.get("mode") == "offline":
                warmup_offline_voice_async()
            diag_logger.record("VOICE", "VOICE-CONFIG_SAVE", "voice_save_config", ok=True, detail=f"mode={saved.get('mode')}")
            return {"ok": True, **saved}
        return self._safe_call(_run)

    def voice_use_cn_relay(self, passcode: str = "") -> dict[str, Any]:
        ok_pass, msg_or_mode = RelayGate.verify_seven_tap_passcode(passcode)
        if not ok_pass:
            diag_logger.record("VOICE", "VOICE-PASSCODE_FAIL", "voice_use_cn_relay", ok=False)
            return _err(msg_or_mode)

        def _run():
            from ..voice_client import clear_voice_session_cache
            clear_voice_session_cache()
            c = self._vault.get_voice_public_config()
            saved = self._vault.save_voice_config(c.get("host", ""), c.get("port"), msg_or_mode, c.get("scheme", ""))
            diag_logger.record("VOICE", "VOICE-MODE_CN", "voice_use_cn_relay", ok=True)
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

    def voice_ping(self, host: str = "", port: int | str = 0, mode: str = "", scheme: str = "") -> dict[str, Any]:
        from ..voice_client import voice_ping as _vping
        t0 = time.monotonic()
        try:
            t_host, t_port, t_mode = self._resolve_voice_target(host, port, mode, scheme)
        except VaultLockedError:
            return _err("请先解锁", code="VAULT_LOCKED")
        except ValueError as exc:
            return _err(str(exc), code="BAD_REQUEST")
        if t_mode == "offline" and not t_host:
            res = offline_voice_ping()
            diag_logger.record("VOICE", "VOICE-PING_OFFLINE", "voice_ping", ok=bool(res.get("ok")), duration_ms=(time.monotonic() - t0) * 1000.0)
            return res
        if RelayGate.is_network_blocked(t_mode):
            diag_logger.record("VOICE", "VOICE-BLOCKED", "voice_ping", ok=False, detail=f"mode={t_mode}")
            return _err("连接失败", code=RelayGate.disabled_error_code("voice"))
        if t_mode == "custom" and not t_host:
            return _err("请输入服务地址", code="NOT_CONFIGURED")
        res = _vping(t_host, t_port, mode=t_mode)
        diag_logger.record("VOICE", "VOICE-PING", "voice_ping", ok=bool(res.get("ok")), duration_ms=(time.monotonic() - t0) * 1000.0)
        return res

    def _check_voice_unlocked_and_target(self, missing_msg: str) -> tuple[str, int, str] | dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            try:
                t_host, t_port, t_mode = self._resolve_voice_target()
            except Exception as exc:
                return _err(str(exc) or "读取配置失败", code="VOICE_ERROR")
            if t_mode != "offline":
                if RelayGate.is_network_blocked(t_mode):
                    return _err("连接失败", code=RelayGate.disabled_error_code("voice"))
                if t_mode == "custom" and not t_host:
                    return _err(missing_msg, code="NOT_CONFIGURED")
            return t_host, t_port, t_mode

    def _transcribe_raw_and_index(
        self, raw_bytes: bytes, t_host: str, t_port: int, t_mode: str, note_id: str | None, offset_ms: int, lang: str
    ) -> dict[str, Any]:
        from ..voice_client import voice_transcribe_bytes
        t0 = time.monotonic()
        res = (
            offline_transcribe_bytes(raw_bytes, lang=lang or "zh")
            if (t_mode == "offline" and not t_host)
            else voice_transcribe_bytes(raw_bytes, host=t_host, port=t_port, mode=t_mode, lang=lang or "zh")
        )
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
        return {"ok": True, "text": txt, "segments": shifted, "durationMs": int(res.get("durationMs") or 0), "elapsedMs": int(res.get("elapsedMs") or 0)}

    def voice_transcribe_asset(self, asset_id: str, note_id: str | None = None, offset_ms: int = 0, lang: str = "zh") -> dict[str, Any]:
        from ..vault_codec import read_encrypted_asset_file
        chk = self._check_voice_unlocked_and_target("未配置语音中继")
        if isinstance(chk, dict):
            return chk
        t_host, t_port, t_mode = chk
        with self._lock:
            try:
                raw_bytes, _ = read_encrypted_asset_file(self._vault.assets_dir, self._vault._require_unlocked(), str(asset_id or "").strip().lower())
            except Exception as exc:
                return _err(str(exc) or "读取音频资源失败", code="ASSET_ERROR")
        return self._transcribe_raw_and_index(raw_bytes, t_host, t_port, t_mode, note_id, offset_ms, lang)

    def voice_transcribe_segment(self, asset_or_data: str | bytes, note_id: str | None = None, offset_ms: int = 0, lang: str = "zh") -> dict[str, Any]:
        if isinstance(asset_or_data, str) and not asset_or_data.strip().lower().startswith("data:"):
            return self.voice_transcribe_asset(asset_or_data, note_id=note_id, offset_ms=offset_ms, lang=lang)
        chk = self._check_voice_unlocked_and_target("未配置语音中继")
        if isinstance(chk, dict):
            return chk
        t_host, t_port, t_mode = chk
        try:
            raw_bytes = bytes(asset_or_data) if isinstance(asset_or_data, (bytes, bytearray, memoryview)) else _decode_data_url(str(asset_or_data))[0]
        except Exception as exc:
            return _err(f"音频数据无效：{exc}", code="BAD_REQUEST")
        return self._transcribe_raw_and_index(raw_bytes, t_host, t_port, t_mode, note_id, offset_ms, lang)

    def voice_translate(self, text: str, target_lang: str = "en", source_lang: str = "auto") -> dict[str, Any]:
        from ..voice_client import voice_translate_text
        try:
            t_host, t_port, t_mode = self._resolve_voice_target()
        except VaultLockedError:
            return _err("请先解锁", code="VAULT_LOCKED")
        except ValueError as exc:
            return _err(str(exc), code="BAD_REQUEST")
        if t_mode != "offline":
            if RelayGate.is_network_blocked(t_mode):
                return _err("连接失败", code=RelayGate.disabled_error_code("voice"))
            if t_mode == "custom" and not t_host:
                return _err("未配置翻译中继", code="NOT_CONFIGURED")
        t0 = time.monotonic()
        res = (
            offline_translate_text(text or "", target_lang=target_lang or "en", source_lang=source_lang or "auto")
            if (t_mode == "offline" and not t_host)
            else voice_translate_text(text or "", target_lang=target_lang or "en", source_lang=source_lang or "auto", host=t_host, port=t_port, mode=t_mode)
        )
        diag_logger.record("VOICE", "VOICE-TRANSLATE", "voice_translate", ok=bool(res.get("ok")), duration_ms=(time.monotonic() - t0) * 1000.0)
        return res
