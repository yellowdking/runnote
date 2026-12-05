"""JS-to-Python API bridge exposed via `window.pywebview.api`."""

from __future__ import annotations

import base64
import contextlib
import html as html_lib
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .crypto import VaultAuthError, VaultCorruptionError, atomic_write_bytes
from .mac_window import apply_macos_window_theme
from .ocr_client import MAX_OCR_UPLOAD_BYTES
from .pdf_tools import NormalizedRect, PdfSessionManager
from .templates import get_template_list
from .vault import DEFAULT_OCR_PORT, VaultLockedError, VaultManager
from .win_dwm import apply_window_theme, get_webview_hwnd

DEFAULT_SYNC_LABEL = "润记 macOS" if sys.platform == "darwin" else "润记 Windows"

SYNC_STATE_MAP = {
    "waiting": "pending",
    "pending": "pending",
    "awaiting_sas": "sas_required",
    "sas_required": "sas_required",
    "sending": "sending",
    "receiving": "receiving",
    "paired": "completed",
    "sent": "completed",
    "received": "completed",
    "completed": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
}

AUTOPUSH_DEBOUNCE_SEC = 6.0


def _err(message: str, code: str | None = None, **extra: Any) -> dict[str, Any]:
    res: dict[str, Any] = {"ok": False, "error": message}
    if code:
        res["code"] = code
    res.update(extra)
    return res


def _normalize_sync_state(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    raw_state = out.get("state")
    if isinstance(raw_state, str) and raw_state in SYNC_STATE_MAP:
        out["state"] = SYNC_STATE_MAP[raw_state]
    if "device" in out and isinstance(out["device"], dict) and not out.get("peerLabel"):
        lbl = out["device"].get("label")
        if lbl:
            out["peerLabel"] = lbl
    return out


def _decode_data_url(data_url: str) -> tuple[bytes, str]:
    raw = (data_url or "").strip()
    if not raw:
        raise ValueError("图片数据为空")
    mime = "image/png"
    b64_part = raw
    if raw.startswith("data:"):
        header, sep, body = raw.partition(",")
        if not sep:
            raise ValueError("图片数据格式无效")
        b64_part = body
        if ";base64" in header:
            mime = header[5:].split(";")[0] or mime
    return base64.b64decode(b64_part), mime


class RunNoteApi:
    """Thread-safe bridge between WebView2 UI and the encrypted local vault & v1.2 engines."""

    def __init__(
        self,
        vault: VaultManager,
        *,
        on_tray_settings: Callable[[bool, str], dict[str, Any] | None] | None = None,
    ):
        self._vault = vault
        self._lock = threading.RLock()
        self._window: Any = None
        self._current_theme: str = "light"
        self._on_tray_settings = on_tray_settings
        self._sync_engine: Any = None
        self._autopush_timers: dict[str, threading.Timer] = {}
        self._auto_ocr_queue: queue.Queue[tuple[int, str, str] | None] = queue.Queue()
        self._auto_ocr_inflight: set[tuple[int, str, str]] = set()
        self._auto_ocr_epoch: int = 0
        self._auto_ocr_worker: threading.Thread | None = None
        self._window_size_restored: bool = False
        self._pdf_sessions = PdfSessionManager()

    def attach_window(self, window: Any) -> None:
        self._window = window

    def set_tray_callback(self, cb: Callable[[bool, str], dict[str, Any] | None] | None) -> None:
        self._on_tray_settings = cb

    def _get_sync_engine(self):
        with self._lock:
            if self._sync_engine is None:
                from .sync_engine import SyncEngine

                self._sync_engine = SyncEngine(self._vault)
            return self._sync_engine

    def _cancel_autopush_timer(self, note_id: str) -> None:
        with self._lock:
            prev = self._autopush_timers.pop(note_id, None)
            if prev is not None:
                with contextlib.suppress(Exception):
                    prev.cancel()

    def _cancel_all_autopush_timers(self) -> None:
        with self._lock:
            for timer in self._autopush_timers.values():
                try:
                    timer.cancel()
                except Exception:
                    pass
            self._autopush_timers.clear()

    def _schedule_autopush_if_needed(self, note_id: str, summary: dict[str, Any]) -> None:
        if not summary.get("autoPush") or summary.get("syncBadge") != "dirty":
            return

        def _fire():
            with self._lock:
                self._autopush_timers.pop(note_id, None)
                if not self._vault.is_unlocked:
                    return
            try:
                self.sync_push_note(note_id)
            except Exception:
                pass

        with self._lock:
            prev = self._autopush_timers.pop(note_id, None)
            if prev is not None:
                prev.cancel()
            t = threading.Timer(AUTOPUSH_DEBOUNCE_SEC, _fire)
            t.daemon = True
            self._autopush_timers[note_id] = t
            t.start()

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

    def shutdown(self) -> None:
        self._cancel_all_autopush_timers()
        self._clear_auto_ocr_queue(stop_worker=True)
        self._pdf_sessions.close_all()
        if self._sync_engine is not None:
            try:
                self._sync_engine.close()
            except Exception:
                pass

    def _safe_call(self, fn):
        try:
            with self._lock:
                return fn()
        except VaultAuthError as exc:
            return _err(str(exc), code="WRONG_PASSWORD")
        except VaultLockedError as exc:
            return _err(str(exc), code="VAULT_LOCKED")
        except PermissionError as exc:
            return _err(str(exc), code="NO_PASSWORD_SET")
        except VaultCorruptionError as exc:
            return _err(str(exc), code="CORRUPT_DATA")
        except FileNotFoundError as exc:
            return _err(str(exc), code="NOT_FOUND")
        except ValueError as exc:
            return _err(str(exc), code="INVALID_ARGUMENT")
        except Exception as exc:
            return _err(f"操作失败：{exc}", code="INTERNAL_ERROR")

    def _apply_tray_from_config(self, cfg: dict[str, Any]) -> None:
        if self._on_tray_settings and isinstance(cfg, dict):
            try:
                self._on_tray_settings(
                    bool(cfg.get("minimizeToTray", False)),
                    str(cfg.get("quickCaptureHotkey") or "Ctrl+Alt+N"),
                )
            except Exception:
                pass

    def persist_window_size(self, width: int, height: int) -> None:
        """Persist sane desktop window bounds into encrypted config.enc when unlocked."""
        try:
            w = max(960, min(2560, int(width)))
            h = max(640, min(1600, int(height)))
        except (TypeError, ValueError):
            return
        with self._lock:
            if not self._vault.is_unlocked:
                return
            try:
                cur = self._vault.get_config()
                if cur.get("windowWidth") == w and cur.get("windowHeight") == h:
                    return
                self._vault.save_config({"windowWidth": w, "windowHeight": h})
            except Exception:
                pass

    # ---- Vault & Auth ----

    def get_vault_status(self) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, "platform": sys.platform, **self._vault.status()})

    def init_vault(self, mode: str = "local", password: str = "") -> dict[str, Any]:
        def _run():
            data = self._vault.init_vault(mode=mode or "local", password=password or "")
            self._apply_tray_from_config(data.get("config", {}))
            return {"ok": True, **data}

        return self._safe_call(_run)

    def _restore_window_size_once(self, cfg: dict[str, Any] | None) -> None:
        with self._lock:
            if self._window_size_restored or self._window is None or not isinstance(cfg, dict):
                return
            self._window_size_restored = True
            win = self._window
        try:
            sw = int(cfg.get("windowWidth") or 1280)
            sh = int(cfg.get("windowHeight") or 820)
            if 960 <= sw <= 2560 and 640 <= sh <= 1600 and (sw != 1280 or sh != 820):
                win.resize(sw, sh)
        except Exception:
            pass

    def unlock_vault(self, password: str = "") -> dict[str, Any]:
        def _run():
            data = self._vault.unlock(password=password or "")
            cfg = data.get("config", {})
            theme = cfg.get("theme", "light")
            self._apply_theme_internal(theme)
            self._apply_tray_from_config(cfg)
            return {"ok": True, **data}

        res = self._safe_call(_run)
        if res.get("ok"):
            self._restore_window_size_once(res.get("config"))
            if self._vault.sync_state_path.is_file():
                threading.Thread(target=self._prune_sync_devices_bg, daemon=True).start()
        return res

    def _prune_sync_devices_bg(self) -> None:
        with contextlib.suppress(Exception):
            if self._vault.is_unlocked:
                self._get_sync_engine().prune_inactive_devices(force=True)

    def lock_vault(self) -> dict[str, Any]:
        def _run():
            self._cancel_all_autopush_timers()
            self._clear_auto_ocr_queue()
            self._pdf_sessions.close_all()
            if self._sync_engine is not None:
                try:
                    self._sync_engine.lock()
                except Exception:
                    pass
            return {"ok": True, "status": self._vault.lock()}

        return self._safe_call(_run)

    def set_or_change_password(self, current_password: str = "", new_password: str = "") -> dict[str, Any]:
        return self._safe_call(
            lambda: {
                "ok": True,
                "status": self._vault.set_or_change_password(current_password or "", new_password or ""),
            }
        )

    def remove_password(self, current_password: str = "") -> dict[str, Any]:
        return self._safe_call(
            lambda: {
                "ok": True,
                **self._vault.remove_password(current_password or ""),
            }
        )

    # ---- Config ----

    def get_config(self) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, "config": self._vault.get_public_config()})

    def save_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        def _run():
            saved = self._vault.save_config(cfg)
            if isinstance(cfg, dict):
                if "theme" in cfg:
                    self._apply_theme_internal(cfg["theme"])
                if "minimizeToTray" in cfg or "quickCaptureHotkey" in cfg:
                    self._apply_tray_from_config(saved)
            return {"ok": True, "config": saved}

        return self._safe_call(_run)

    # ---- Notes, Reordering, Markdown Import & Search ----

    def list_notes(self, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, "notes": self._vault.list_notes(filters)})

    def get_note(self, note_id: str) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, "note": self._vault.get_note(note_id)})

    def create_note(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        def _run():
            note, summary = self._vault.create_note(payload or {})
            return {"ok": True, "note": note, "summary": summary}

        return self._safe_call(_run)

    def import_markdown_note(
        self,
        title: str = "",
        markdown_text: str = "",
        notebook_id: str | None = None,
    ) -> dict[str, Any]:
        def _run():
            note, summary = self._vault.import_markdown_note(
                title=title or "",
                markdown_text=markdown_text or "",
                notebook_id=notebook_id,
            )
            return {"ok": True, "note": note, "summary": summary}

        return self._safe_call(_run)

    def reorder_note(
        self,
        note_id: str,
        before_id: str | None = None,
        after_id: str | None = None,
    ) -> dict[str, Any]:
        def _run():
            new_order, notes = self._vault.reorder_note(
                note_id,
                before_id=before_id or None,
                after_id=after_id or None,
            )
            return {"ok": True, "noteId": note_id, "sortOrder": new_order, "notes": notes}

        return self._safe_call(_run)

    def save_note(self, note: dict[str, Any]) -> dict[str, Any]:
        def _run():
            updated_at, summary, sync_meta = self._vault.save_note_full(note)
            self._schedule_autopush_if_needed(summary["id"], summary)
            return {"ok": True, "updatedAt": updated_at, "summary": summary, "syncMeta": sync_meta}

        return self._safe_call(_run)

    def delete_note(self, note_id: str, permanent: bool = False) -> dict[str, Any]:
        def _run():
            self._cancel_autopush_timer(note_id)
            self._vault.delete_note(note_id, permanent=bool(permanent))
            if permanent:
                try:
                    self._vault.prune_orphan_assets()
                except Exception:
                    pass
            return {"ok": True}

        return self._safe_call(_run)

    def empty_trash(self) -> dict[str, Any]:
        def _run():
            for nid in self._vault.list_trashed_note_ids():
                self._cancel_autopush_timer(nid)
            removed = self._vault.empty_trash()
            return {"ok": True, "removedCount": removed}

        return self._safe_call(_run)

    def restore_note(self, note_id: str) -> dict[str, Any]:
        def _run():
            summary = self._vault.restore_note(note_id)
            self._schedule_autopush_if_needed(note_id, summary)
            return {"ok": True, "summary": summary}

        return self._safe_call(_run)

    def duplicate_note(self, note_id: str) -> dict[str, Any]:
        def _run():
            note, summary = self._vault.duplicate_note(note_id)
            return {"ok": True, "note": note, "summary": summary}

        return self._safe_call(_run)

    def search_notes(self, query: str = "") -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, "results": self._vault.search_notes(query or "")})

    # ---- Version History ----

    def list_note_history(self, note_id: str) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, "versions": self._vault.list_note_history(note_id)})

    def get_note_version(self, note_id: str, version_id: str) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, "version": self._vault.get_note_version(note_id, version_id)})

    def create_note_snapshot(self, note_id: str, label: str = "") -> dict[str, Any]:
        return self._safe_call(
            lambda: {"ok": True, "version": self._vault.create_note_snapshot(note_id, label=label or "")}
        )

    def restore_note_version(self, note_id: str, version_id: str) -> dict[str, Any]:
        def _run():
            note, summary = self._vault.restore_note_version(note_id, version_id)
            self._schedule_autopush_if_needed(note_id, summary)
            return {"ok": True, "note": note, "summary": summary}

        return self._safe_call(_run)

    # ---- OCR Service (Built-in Official Relay + Custom Relay, lock-free network I/O) ----

    def ocr_get_config(self) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, **self._vault.get_ocr_public_config()})

    def ocr_save_config(
        self,
        host: str = "",
        port: int | str = DEFAULT_OCR_PORT,
        auto_index: bool = True,
        mode: str = "",
    ) -> dict[str, Any]:
        def _run():
            from . import ocr_client

            ocr_client.clear_session_cache()
            return {
                "ok": True,
                **self._vault.save_ocr_config(
                    host=host or "",
                    port=port if port not in (None, "", 0, "0") else DEFAULT_OCR_PORT,
                    auto_index=bool(auto_index),
                    mode=mode or "",
                ),
            }

        return self._safe_call(_run)

    def _resolve_ocr_target(self, host: str = "", port: int | str = 0, mode: str = "") -> tuple[str, int, str]:
        with self._lock:
            saved = (
                self._vault.get_ocr_public_config()
                if self._vault.is_unlocked
                else {"mode": "builtin", "host": "", "port": DEFAULT_OCR_PORT}
            )
        req_mode = str(mode or "").strip().lower()
        raw_host = str(host or "").strip()
        raw_port = port if port not in (None, "", 0, "0") else None

        if req_mode == "builtin":
            from .ocr_client import _unseal_builtin_ocr_endpoint

            b_host, b_port = _unseal_builtin_ocr_endpoint()
            return b_host, b_port, "builtin"

        from .vault import normalize_ocr_host_port

        if req_mode == "custom":
            cand_host = raw_host or str(saved.get("host") or "").strip()
            if not cand_host:
                return "", int(raw_port if raw_port is not None else saved["port"]), "custom"
            clean_host, clean_port = normalize_ocr_host_port(
                cand_host, raw_port if raw_port is not None else saved["port"]
            )
            return str(clean_host), int(clean_port), "custom"

        if raw_host:
            clean_host, clean_port = normalize_ocr_host_port(
                raw_host, raw_port if raw_port is not None else saved["port"]
            )
            return str(clean_host), int(clean_port), "custom"

        saved_mode = str(saved.get("mode") or "builtin")
        if saved_mode == "builtin":
            from .ocr_client import _unseal_builtin_ocr_endpoint

            b_host, b_port = _unseal_builtin_ocr_endpoint()
            return b_host, b_port, "builtin"

        saved_host = str(saved.get("host") or "").strip()
        if not saved_host:
            return "", int(raw_port if raw_port is not None else saved["port"]), "custom"
        clean_host, clean_port = normalize_ocr_host_port(
            saved_host, raw_port if raw_port is not None else saved["port"]
        )
        return str(clean_host), int(clean_port), "custom"

    def ocr_ping(self, host: str = "", port: int | str = 0, mode: str = "") -> dict[str, Any]:
        try:
            target_host, target_port, _ = self._resolve_ocr_target(host, port, mode)
        except ValueError as exc:
            return _err(str(exc), code="INVALID_ENDPOINT")
        except Exception:
            return _err("读取配置失败", code="OCR_CONFIG_ERROR")
        if not target_host:
            return _err("请输入服务地址", code="OCR_NOT_CONFIGURED")

        # Network I/O strictly outside self._lock
        try:
            from . import ocr_client

            res = ocr_client.ocr_ping(target_host, target_port)
            if isinstance(res, dict):
                if "error" in res:
                    res = {**res, "error": ocr_client.redact_builtin_ocr(str(res["error"]))}
                return res
            return _err("无法连接识别服务", code="OCR_ERROR")
        except Exception:
            return _err("无法连接识别服务", code="OCR_ERROR")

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
    ) -> dict[str, Any]:
        if not isinstance(raw_bytes, (bytes, bytearray, memoryview)) or len(raw_bytes) == 0:
            return _err("图片数据无效", code="INVALID_IMAGE")
        if len(raw_bytes) > MAX_OCR_UPLOAD_BYTES:
            return _err("文件体积过大", code="PAYLOAD_TOO_LARGE")

        try:
            target_host, target_port, _ = self._resolve_ocr_target()
        except ValueError as exc:
            return _err(str(exc), code="INVALID_ENDPOINT")
        except Exception:
            return _err("读取配置失败", code="OCR_CONFIG_ERROR")
        if not target_host:
            return _err("未配置自定义中继", code="OCR_NOT_CONFIGURED")

        clean_fmt = (fmt or "text").strip().lower()
        if clean_fmt not in ("text", "markdown", "json"):
            clean_fmt = "text"

        # Network I/O strictly outside self._lock
        try:
            from . import ocr_client

            eff_fmt = clean_fmt
            is_pdf = "pdf" in (mime or "").lower() or bytes(raw_bytes[:5]) == b"%PDF-"
            if eff_fmt == "markdown" and not is_pdf and ocr_client.is_long_screenshot_bytes(raw_bytes):
                eff_fmt = "text"

            res = ocr_client.ocr_recognize_bytes(
                raw_bytes,
                mime=mime,
                host=target_host,
                port=target_port,
                fmt=eff_fmt,
            )
        except Exception:
            return _err("识别请求失败", code="OCR_ERROR")

        if not isinstance(res, dict) or not res.get("ok"):
            from .ocr_client import redact_builtin_ocr

            err_msg = redact_builtin_ocr(str((res or {}).get("error") or "识别失败"))
            return _err(err_msg, code=(res or {}).get("code") or "OCR_ERROR")

        text = str(res.get("text") or "").strip()
        updated = False
        if update_index and note_id and text:
            with self._lock:
                if self._vault.is_unlocked and self._vault.has_note(note_id):
                    idx_res = self._vault.update_note_ocr_text(note_id, text, append=append)
                    updated = bool(idx_res.get("updated", False))
                    if asset_id:
                        self._vault.record_note_ocr_asset(note_id, asset_id)

        return {
            "ok": True,
            "text": text,
            "format": eff_fmt,
            "elapsedMs": int(res.get("elapsedMs") or 0),
            "updated": updated,
        }

    def ocr_enqueue_auto_index(self, asset_id: str, note_id: str) -> dict[str, Any]:
        aid = str(asset_id or "").strip().lower()
        nid = str(note_id or "").strip()
        if not aid or not nid:
            return _err("参数无效", code="INVALID_ARGUMENT")
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            ocr_pub = self._vault.get_ocr_public_config()
            if not (ocr_pub.get("autoIndex") and ocr_pub.get("configured")):
                return {"ok": True, "queued": False}
            item = (self._auto_ocr_epoch, aid, nid)
            if item in self._auto_ocr_inflight:
                return {"ok": True, "queued": False, "deduped": True}
            self._auto_ocr_inflight.add(item)
            self._ensure_auto_ocr_worker()
            self._auto_ocr_queue.put(item)
        return {"ok": True, "queued": True}

    def ocr_recognize_asset(
        self,
        asset_id: str,
        note_id: str | None = None,
        update_index: bool = True,
        fmt: str = "text",
    ) -> dict[str, Any]:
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
            raw_bytes,
            mime,
            note_id=note_id,
            asset_id=asset_id,
            update_index=bool(update_index),
            append=True,
            fmt=fmt,
        )

    def ocr_recognize_data_url(
        self,
        data_url: str,
        note_id: str | None = None,
        update_index: bool = False,
        fmt: str = "text",
    ) -> dict[str, Any]:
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
            raw_bytes,
            mime,
            note_id=note_id,
            update_index=bool(update_index),
            append=(note_type == "text"),
            fmt=fmt,
        )

    # ---- PDF Multi-Zone Studio (lock-free rendering & batch OCR) ----

    def pdf_pick_and_open(self) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        chosen = self._pick_open_path(("PDF 与图片 (*.pdf;*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.gif)", "PDF 文档 (*.pdf)", "所有文件 (*.*)"))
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
            mime_map = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif", "bmp": "image/bmp"}
            mime = mime_map.get(ext, "image/png")
            return {
                "ok": True,
                "kind": "image",
                "fileName": p.name,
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
        try:
            target_host, target_port, _ = self._resolve_ocr_target()
        except ValueError as exc:
            return _err(str(exc), code="INVALID_ENDPOINT")
        except Exception:
            return _err("读取配置失败", code="OCR_CONFIG_ERROR")
        if not target_host:
            return _err("未配置自定义中继", code="OCR_NOT_CONFIGURED")

        cfg = config if isinstance(config, dict) else {}
        z_main = NormalizedRect.from_any(cfg.get("main"))
        z_header = NormalizedRect.from_any(cfg.get("header"))
        z_footer = NormalizedRect.from_any(cfg.get("footer"))
        mirror_even = bool(cfg.get("mirrorEven", False))
        page_spec = str(cfg.get("pageRange") or cfg.get("pages") or "").strip()

        try:
            res = self._pdf_sessions.recognize_zones(
                session_id,
                host=target_host,
                port=target_port,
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
            from .ocr_client import redact_builtin_ocr

            return _err(f"识别失败：{redact_builtin_ocr(str(exc))}", code="OCR_ERROR")

        if not res.get("ok"):
            from .ocr_client import redact_builtin_ocr

            err_msg = redact_builtin_ocr(str(res.get("error") or "识别失败"))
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

    # ---- LAN Discovery (lock-free network I/O) ----

    def scan_lan_topology(self, cidr: str | None = None) -> dict[str, Any]:
        try:
            from .lan_scan import scan_lan_topology as _scan_lan

            clean_cidr = (cidr or "").strip() or None
            return _scan_lan(cidr=clean_cidr)
        except Exception as exc:
            return _err(f"扫描失败：{exc}", code="SCAN_ERROR")

    # ---- Multi-Device Encrypted Sync (synctool, lock-free I/O) ----

    def _run_sync(self, fn):
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        try:
            engine = self._get_sync_engine()
            res = fn(engine)
            if isinstance(res, dict):
                return _normalize_sync_state(res)
            return {"ok": True, "result": res}
        except Exception as exc:
            from .sync_engine import redact_secrets

            return _err(f"同步失败：{redact_secrets(str(exc))}", code="SYNC_ERROR")

    def sync_get_status(self) -> dict[str, Any]:
        return self._run_sync(lambda e: e.get_status())

    def sync_set_device_label(self, label: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.set_device_label(label or ""))

    def sync_configure_relay(self, uri: str = "", label: str = "") -> dict[str, Any]:
        def _do(e):
            eff_label = (label or "").strip() or DEFAULT_SYNC_LABEL
            res = e.configure_relay(uri or "", device_label=eff_label)
            if res.get("ok") and "status" not in res:
                res["status"] = e.get_status()
            return res

        return self._run_sync(_do)

    def sync_use_default_relay(self, label: str = "") -> dict[str, Any]:
        def _do(e):
            res = e.use_default_relay(device_label=label or "")
            if res.get("ok") and "status" not in res:
                res["status"] = e.get_status()
            return res

        return self._run_sync(_do)

    def sync_use_cn_relay(self, passcode: str = "", label: str = "") -> dict[str, Any]:
        def _do(e):
            res = e.use_cn_relay(passcode=passcode or "", device_label=label or "")
            if res.get("ok") and "status" not in res:
                res["status"] = e.get_status()
            return res

        return self._run_sync(_do)

    def sync_ping(self) -> dict[str, Any]:
        return self._run_sync(lambda e: e.ping())

    def sync_pair_offer(self, mode: str = "qr") -> dict[str, Any]:
        return self._run_sync(lambda e: e.pair_offer(mode=mode or "qr"))

    def sync_pair_accept(self, uri_or_code: str = "", label: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.pair_accept(uri_or_code or "", label=(label or "").strip() or None))

    def sync_pair_poll(self, session_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.pair_poll(session_id or ""))

    def sync_confirm_sas(self, session_id: str = "", sas: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.pair_confirm_sas(session_id or "", sas or ""))

    def sync_pair_cancel(self, session_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.pair_cancel(session_id or ""))

    def sync_list_devices(self) -> dict[str, Any]:
        return self._run_sync(lambda e: e.list_devices())

    def sync_revoke_device(self, device_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.revoke_device(device_id or ""))

    def sync_send_note(self, device_id: str = "", note_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.send_note(device_id or "", note_id or ""))

    def sync_share_note(self, note_id: str = "", device_id: str = "", mode: str = "qr") -> dict[str, Any]:
        return self._run_sync(lambda e: e.share_note(note_id or "", device_id=device_id or "", mode=mode or "qr"))

    def sync_push_note(self, note_id: str = "", device_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.push_note(note_id or "", device_id=device_id or ""))

    def sync_set_note_autopush(self, note_id: str = "", enabled: bool = True) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, **self._vault.set_note_autopush(note_id or "", bool(enabled))})

    def sync_send_oneshot(self, note_id: str = "", mode: str = "qr") -> dict[str, Any]:
        return self._run_sync(lambda e: e.send_oneshot(note_id or "", mode=mode or "qr"))

    def sync_recv_oneshot(self, uri_or_code: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.recv_oneshot(uri_or_code or ""))

    def sync_list_inbox(self) -> dict[str, Any]:
        return self._run_sync(lambda e: e.list_inbox())

    def sync_check_inbox(self) -> dict[str, Any]:
        return self._run_sync(lambda e: e.check_inbox())

    def sync_pull_inbox(self, item_id: str | None = None) -> dict[str, Any]:
        def _do(e):
            res = e.pull_inbox(item_id=item_id or None)
            if res.get("ok") and "count" not in res:
                res["count"] = len(res.get("imported") or [])
            return res

        return self._run_sync(_do)

    # ---- Tray & Global Quick Capture ----

    def quick_capture(self, text: str = "", tags: list[str] | None = None) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="LOCKED")
            raw = (text or "").strip()
            if not raw:
                return _err("请输入内容", code="INVALID_ARGUMENT")
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            title = (lines[0][:36] if lines else "速记") or "速记"
            body_html = "".join(f"<p>{html_lib.escape(ln)}</p>" for ln in raw.splitlines() if ln.strip()) or "<p></p>"
            cfg = self._vault.get_config()
            nbs = cfg.get("notebooks") or []
            default_nb = nbs[0]["id"] if nbs else None
            clean_tags = [str(t).lstrip("#").strip() for t in (tags or []) if str(t).lstrip("#").strip()]
            if "速记" not in clean_tags:
                clean_tags.append("速记")
            note, summary = self._vault.create_note(
                {
                    "type": "text",
                    "title": title,
                    "notebookId": default_nb,
                    "tags": clean_tags,
                    "content": {"html": body_html, "markdown": raw, "embeds": []},
                }
            )
            return {"ok": True, "note": note, "summary": summary}

    def update_tray_settings(self, minimize_to_tray: bool = False, hotkey: str = "Ctrl+Alt+N") -> dict[str, Any]:
        def _run():
            clean_min = bool(minimize_to_tray)
            clean_hk = (hotkey or "Ctrl+Alt+N").strip() or "Ctrl+Alt+N"
            if self._on_tray_settings:
                res = self._on_tray_settings(clean_min, clean_hk)
                if isinstance(res, dict) and not res.get("ok", True):
                    return _err(res.get("error") or "快捷键设置失败", code="HOTKEY_ERROR")
            saved = self._vault.save_config(
                {
                    "minimizeToTray": clean_min,
                    "quickCaptureHotkey": clean_hk,
                }
            )
            return {
                "ok": True,
                "minimizeToTray": bool(saved.get("minimizeToTray", clean_min)),
                "quickCaptureHotkey": str(saved.get("quickCaptureHotkey", clean_hk)),
            }

        return self._safe_call(_run)

    # ---- Templates ----

    def get_templates(self) -> dict[str, Any]:
        return {"ok": True, "templates": get_template_list()}

    def create_from_template(self, template_id: str, notebook_id: str | None = None) -> dict[str, Any]:
        def _run():
            note, summary = self._vault.create_from_template(template_id, notebook_id=notebook_id)
            return {"ok": True, "note": note, "summary": summary}

        return self._safe_call(_run)

    # ---- Encrypted Assets ----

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
                should_auto_ocr = bool(ocr_pub.get("autoIndex") and ocr_pub.get("configured"))
            return {"ok": True, "assetId": asset_id, "mime": detected_mime}

        res = self._safe_call(_run)
        if res.get("ok") and should_auto_ocr and note_id:
            self.ocr_enqueue_auto_index(str(res["assetId"]), str(note_id))
        return res

    def get_asset(self, asset_id: str) -> dict[str, Any]:
        def _run():
            data_url, mime = self._vault.get_asset(asset_id)
            return {"ok": True, "assetId": asset_id, "dataUrl": data_url, "mime": mime}

        return self._safe_call(_run)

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

    # ---- Export, Backup & OS ----

    def _pick_save_path(self, default_name: str, file_types: tuple[str, ...]) -> str | None:
        if self._window is None:
            return None
        import webview

        dialog_type = getattr(webview.FileDialog, "SAVE", getattr(webview, "SAVE_DIALOG", 30))
        res = self._window.create_file_dialog(
            dialog_type,
            save_filename=default_name,
            file_types=file_types,
        )
        if not res:
            return None
        if isinstance(res, (list, tuple)):
            return str(res[0]) if res else None
        return str(res)

    def _pick_open_path(self, file_types: tuple[str, ...]) -> str | None:
        if self._window is None:
            return None
        import webview

        dialog_type = getattr(webview.FileDialog, "OPEN", getattr(webview, "OPEN_DIALOG", 10))
        res = self._window.create_file_dialog(
            dialog_type,
            allow_multiple=False,
            file_types=file_types,
        )
        if not res:
            return None
        if isinstance(res, (list, tuple)):
            return str(res[0]) if res else None
        return str(res)

    def export_file(
        self,
        default_name: str,
        content_or_data_url: str,
        is_base64: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")

        ext = Path(default_name).suffix.lower()
        if ext == ".png":
            ftypes = ("PNG 图片 (*.png)", "所有文件 (*.*)")
        elif ext == ".svg":
            ftypes = ("SVG 矢量图 (*.svg)", "所有文件 (*.*)")
        elif ext == ".md":
            ftypes = ("Markdown 文档 (*.md)", "所有文件 (*.*)")
        elif ext in (".m4a", ".mp3", ".wav", ".webm", ".ogg"):
            ftypes = (f"音频文件 (*{ext})", "所有文件 (*.*)")
        else:
            ftypes = ("所有文件 (*.*)",)

        chosen = self._pick_save_path(default_name, ftypes)
        if not chosen:
            return _err("已取消导出", code="CANCELLED", cancelled=True)

        def _run():
            if not self._vault.is_unlocked:
                raise VaultLockedError("尚未解锁")
            target = Path(chosen)
            if is_base64 or content_or_data_url.startswith("data:"):
                b64_part = content_or_data_url
                if b64_part.startswith("data:"):
                    _, _, b64_part = b64_part.partition(",")
                raw_bytes = base64.b64decode(b64_part)
            else:
                raw_bytes = content_or_data_url.encode("utf-8")
            atomic_write_bytes(target, raw_bytes)
            return {"ok": True, "path": str(target)}

        return self._safe_call(_run)

    def export_backup(self) -> dict[str, Any]:
        with self._lock:
            if not self._vault.exists:
                return _err("尚未初始化数据目录", code="NOT_FOUND")
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        chosen = self._pick_save_path(
            f"RunNote_Backup_{ts}.rnbak",
            ("润记备份 (*.rnbak)", "所有文件 (*.*)"),
        )
        if not chosen:
            return _err("已取消备份", code="CANCELLED", cancelled=True)

        def _run():
            if not self._vault.is_unlocked:
                raise VaultLockedError("尚未解锁")
            count = self._vault.export_backup(chosen)
            return {"ok": True, "path": chosen, "fileCount": count}

        return self._safe_call(_run)

    def restore_backup(self) -> dict[str, Any]:
        chosen = self._pick_open_path(("润记备份 (*.rnbak)", "所有文件 (*.*)"))
        if not chosen:
            return _err("已取消恢复", code="CANCELLED", cancelled=True)

        def _run():
            # Validate & restore first; only tear down sync/timers once restore succeeds
            res = self._vault.restore_backup(chosen)
            self._cancel_all_autopush_timers()
            self._clear_auto_ocr_queue()
            self._pdf_sessions.close_all()
            if self._sync_engine is not None:
                try:
                    self._sync_engine.lock()
                except Exception:
                    pass
            if not res.get("needsUnlock") and self._vault.is_unlocked:
                try:
                    cfg = self._vault.get_config()
                    self._apply_theme_internal(cfg.get("theme", "light"))
                    self._apply_tray_from_config(cfg)
                except Exception:
                    pass
            return {"ok": True, **res}

        return self._safe_call(_run)

    def open_data_dir(self) -> dict[str, Any]:
        def _run():
            path = self._vault.data_dir
            path.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(str(path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
            return {"ok": True, "path": str(path)}

        return self._safe_call(_run)

    def _apply_theme_internal(self, theme: str) -> None:
        self._current_theme = "dark" if theme == "dark" else "light"
        if sys.platform == "darwin":
            apply_macos_window_theme(self._window, self._current_theme)
            return
        hwnd = get_webview_hwnd(self._window)
        if hwnd:
            apply_window_theme(hwnd, self._current_theme)

    def set_window_theme(self, theme: str = "light") -> dict[str, Any]:
        def _run():
            self._apply_theme_internal(theme)
            return {"ok": True, "theme": self._current_theme}

        return self._safe_call(_run)

    # ---- Voice ASR & Multilingual Translation (`voice-hub`, lock-free network I/O) ----

    def _resolve_voice_target(self, host_override: str = "", port_override: int | str = 0, mode_override: str = "") -> tuple[str, int, str]:
        from .voice_client import DEFAULT_VOICE_PORT, _unseal_builtin_voice_endpoint, parse_voice_endpoint

        eff_mode = (mode_override or "").strip().lower()
        if not eff_mode:
            with self._lock:
                if not self._vault.is_unlocked:
                    raise VaultLockedError("请先解锁")
                vcfg = self._vault.get_voice_public_config()
            eff_mode = str(vcfg.get("mode") or "builtin")
            host_val = str(host_override or vcfg.get("host") or "").strip()
            port_val = port_override or vcfg.get("port") or DEFAULT_VOICE_PORT
        else:
            host_val = str(host_override or "").strip()
            port_val = port_override or DEFAULT_VOICE_PORT

        if eff_mode == "builtin":
            b_host, b_port = _unseal_builtin_voice_endpoint()
            return b_host, b_port, "builtin"
        if not host_val:
            return "", int(port_val or DEFAULT_VOICE_PORT), "custom"
        ep = parse_voice_endpoint(host_val, port_val)
        return ep.host, ep.port, "custom"

    def voice_get_config(self) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, **self._vault.get_voice_public_config()})

    def voice_save_config(self, host: str = "", port: int | str = 18630, mode: str = "") -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, **self._vault.save_voice_config(host=host, port=port, mode=mode)})

    def voice_ping(self, host: str = "", port: int | str = 0, mode: str = "") -> dict[str, Any]:
        from .voice_client import voice_ping as _vping

        try:
            t_host, t_port, t_mode = self._resolve_voice_target(host, port, mode)
        except VaultLockedError:
            return _err("请先解锁", code="VAULT_LOCKED")
        except ValueError as exc:
            return _err(str(exc), code="BAD_REQUEST")
        if t_mode == "custom" and not t_host:
            return _err("请输入服务地址", code="NOT_CONFIGURED")
        return _vping(t_host, t_port, mode=t_mode)

    def voice_transcribe_asset(
        self,
        asset_id: str,
        note_id: str | None = None,
        offset_ms: int = 0,
        lang: str = "zh",
    ) -> dict[str, Any]:
        from .vault_codec import read_encrypted_asset_file
        from .voice_client import voice_transcribe_bytes

        aid = str(asset_id or "").strip().lower()
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            try:
                dek = self._vault._require_unlocked()
                raw_bytes, _mime = read_encrypted_asset_file(self._vault.assets_dir, dek, aid)
                t_host, t_port, t_mode = self._resolve_voice_target()
            except Exception as exc:
                return _err(str(exc) or "读取音频资源失败", code="ASSET_ERROR")

        if t_mode == "custom" and not t_host:
            return _err("未配置语音中继", code="NOT_CONFIGURED")

        res = voice_transcribe_bytes(raw_bytes, host=t_host, port=t_port, mode=t_mode, lang=lang or "zh")
        if not res.get("ok"):
            return _err(str(res.get("error") or "语音转文字失败"), code=str(res.get("code") or "VOICE_ERROR"))

        base_off = max(0, int(offset_ms or 0))
        shifted = [
            {
                "startMs": int(s["startMs"]) + base_off,
                "endMs": int(s["endMs"]) + base_off,
                "text": s["text"],
            }
            for s in (res.get("segments") or [])
        ]
        txt = str(res.get("text") or "").strip()
        if note_id and txt:
            with self._lock:
                if self._vault.is_unlocked and self._vault.has_note(str(note_id)):
                    self._vault.update_note_ocr_text(str(note_id), txt, append=True)
        return {
            "ok": True,
            "text": txt,
            "segments": shifted,
            "durationMs": int(res.get("durationMs") or 0),
            "elapsedMs": int(res.get("elapsedMs") or 0),
        }

    def voice_translate(self, text: str, target_lang: str = "en", source_lang: str = "auto") -> dict[str, Any]:
        from .voice_client import voice_translate_text

        try:
            t_host, t_port, t_mode = self._resolve_voice_target()
        except VaultLockedError:
            return _err("请先解锁", code="VAULT_LOCKED")
        except ValueError as exc:
            return _err(str(exc), code="BAD_REQUEST")
        if t_mode == "custom" and not t_host:
            return _err("未配置翻译中继", code="NOT_CONFIGURED")
        return voice_translate_text(
            text or "",
            target_lang=target_lang or "en",
            source_lang=source_lang or "auto",
            host=t_host,
            port=t_port,
            mode=t_mode,
        )

    # ---- Inline Office / Document / Spreadsheet / Presentation Attachments ----

    def office_pick_file(self) -> dict[str, Any]:
        from .office_codec import MAX_OFFICE_RAW_BYTES, classify_doc_kind, normalize_doc_mime_and_ext

        chosen = self._pick_open_path(
            (
                "文档表格演示 (*.docx;*.xlsx;*.pptx;*.pdf;*.csv;*.tsv;*.txt;*.md;*.doc;*.xls;*.ppt)",
                "所有文件 (*.*)",
            )
        )
        if not chosen:
            return _err("已取消", code="CANCELLED", cancelled=True)

        def _run():
            fpath = Path(chosen)
            if not fpath.is_file():
                raise FileNotFoundError("找不到所选文件")
            raw = fpath.read_bytes()
            if not raw:
                raise ValueError("所选文件为空")
            if len(raw) > MAX_OFFICE_RAW_BYTES:
                raise ValueError("文档体积超出上限")
            fname = fpath.name
            norm_mime, _ = normalize_doc_mime_and_ext(fname, "")
            b64 = base64.b64encode(raw).decode("ascii")
            aid, saved_mime = self._vault.save_asset(f"data:{norm_mime};base64,{b64}", mime=norm_mime)
            return {
                "ok": True,
                "assetId": aid,
                "fileName": fname,
                "mime": saved_mime,
                "docKind": classify_doc_kind(fname, saved_mime),
                "sizeBytes": len(raw),
            }

        return self._safe_call(_run)

    def office_create_blank(self, kind: str = "doc") -> dict[str, Any]:
        from .office_codec import create_blank_office_bytes

        def _run():
            raw, fname, mime, doc_kind = create_blank_office_bytes(kind)
            b64 = base64.b64encode(raw).decode("ascii")
            aid, saved_mime = self._vault.save_asset(f"data:{mime};base64,{b64}", mime=mime)
            return {
                "ok": True,
                "assetId": aid,
                "fileName": fname,
                "mime": saved_mime,
                "docKind": doc_kind,
                "sizeBytes": len(raw),
            }

        return self._safe_call(_run)

    def office_parse_asset(self, asset_id: str, file_name: str = "", mime: str = "") -> dict[str, Any]:
        from .office_codec import parse_office_bytes

        def _run():
            raw, stored_mime = self._vault.get_asset_bytes(str(asset_id or "").strip().lower())
            eff_mime = mime or stored_mime
            parsed = parse_office_bytes(raw, file_name=file_name, mime=eff_mime)
            if parsed.get("docKind") == "pdf":
                sess = self._pdf_sessions.open_bytes(raw, file_name=file_name or "文档.pdf")
                parsed["pdfSession"] = sess
            return {"ok": True, **parsed}

        return self._safe_call(_run)

    def office_save_edited(self, payload: dict[str, Any], file_name: str = "", mime: str = "") -> dict[str, Any]:
        from .office_codec import build_office_bytes, classify_doc_kind

        def _run():
            raw, out_mime, out_name = build_office_bytes(payload or {}, file_name=file_name, mime=mime)
            b64 = base64.b64encode(raw).decode("ascii")
            aid, saved_mime = self._vault.save_asset(f"data:{out_mime};base64,{b64}", mime=out_mime)
            return {
                "ok": True,
                "assetId": aid,
                "fileName": out_name,
                "mime": saved_mime,
                "docKind": classify_doc_kind(out_name, saved_mime),
                "sizeBytes": len(raw),
            }

        return self._safe_call(_run)

    def office_export_asset(self, asset_id: str, file_name: str = "") -> dict[str, Any]:
        from .office_codec import normalize_doc_mime_and_ext

        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            try:
                raw, stored_mime = self._vault.get_asset_bytes(str(asset_id or "").strip().lower())
            except Exception as exc:
                return _err(str(exc) or "读取文档失败", code="ASSET_ERROR")

        _, ext = normalize_doc_mime_and_ext(file_name, stored_mime)
        safe_name = os.path.basename((file_name or "").strip()) or f"文档{ext}"
        chosen = self._pick_save_path(safe_name, ("所有文件 (*.*)",))
        if not chosen:
            return _err("已取消", code="CANCELLED", cancelled=True)
        try:
            Path(chosen).write_bytes(raw)
            return {"ok": True, "path": chosen}
        except OSError as exc:
            return _err(str(exc) or "导出失败", code="IO_ERROR")

    def office_open_external(self, asset_id: str, file_name: str = "") -> dict[str, Any]:
        from .office_codec import normalize_doc_mime_and_ext

        def _run():
            raw, stored_mime = self._vault.get_asset_bytes(str(asset_id or "").strip().lower())
            _, ext = normalize_doc_mime_and_ext(file_name, stored_mime)
            raw_base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", os.path.basename((file_name or "").strip())) or f"文档{ext}"
            if not Path(raw_base).suffix and ext:
                raw_base += ext
            tmp_dir = Path(tempfile.gettempdir()) / "runnote_doc_open"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            out_path = tmp_dir / f"{str(asset_id)[:8]}_{raw_base}"
            out_path.write_bytes(raw)
            if sys.platform == "win32":
                os.startfile(str(out_path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(out_path)])
            else:
                subprocess.Popen(["xdg-open", str(out_path)])
            return {"ok": True, "path": str(out_path)}

        return self._safe_call(_run)
