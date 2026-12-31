"""Multi-device sync, encrypted backup/restore, LAN scan, and diagnostics export mixin (`runnote/domains/sync_lan_api.py`)."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import __version__
from ..crypto import atomic_write_bytes
from ..vault import VaultLockedError
from .diag import _err, diag_logger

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


class SyncLanApiMixin:
    """Sync engine pairing/inbox/push, backup export/import, LAN topology scan, and diagnostic export."""

    _vault: Any
    _lock: threading.RLock
    _window: Any
    _sync_engine: Any
    _autopush_timers: dict[str, threading.Timer]
    _pdf_sessions: Any

    def _get_sync_engine(self):
        with self._lock:
            if self._sync_engine is None:
                from ..sync_engine import SyncEngine

                self._sync_engine = SyncEngine(self._vault)
                self._sync_engine.set_inbox_badge_callback(self._push_inbox_badge_to_ui)
                self._sync_engine.set_space_event_callback(self._push_space_event_to_ui)
            return self._sync_engine

    def _push_inbox_badge_to_ui(self, count: int) -> None:
        win = getattr(self, "_window", None)
        if win is None or not getattr(self._vault, "is_unlocked", False):
            return
        with contextlib.suppress(Exception):
            win.evaluate_js(f"window.__runnoteOnSyncInbox?.({max(0, int(count))})")

    def _push_space_event_to_ui(self, kind: str, space_id: str = "") -> None:
        win = getattr(self, "_window", None)
        if win is None or not getattr(self._vault, "is_unlocked", False):
            return
        with contextlib.suppress(Exception):
            win.evaluate_js(f"window.__runnoteOnSpaceEvent?.({json.dumps(str(kind))},{json.dumps(str(space_id))})")

    def _prune_sync_devices_bg(self) -> None:
        with contextlib.suppress(Exception):
            if self._vault.is_unlocked:
                self._get_sync_engine().prune_inactive_devices(force=True)

    def _start_sync_bg_watcher(self) -> None:
        with contextlib.suppress(Exception):
            if self._vault.is_unlocked:
                eng = self._get_sync_engine()
                eng.start_bg_watcher()
                eng.reconcile_spaces()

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
        is_space = str(summary.get("notebookId") or "").strip().lower().startswith("space_") and not bool(summary.get("noteLocked"))
        is_auto = bool(summary.get("autoPush") and summary.get("syncBadge") == "dirty")
        if not is_space and not is_auto:
            return

        def _fire():
            with self._lock:
                self._autopush_timers.pop(note_id, None)
                if not self._vault.is_unlocked:
                    return
            try:
                if is_space:
                    self.sync_push_space_note(note_id)
                if is_auto:
                    self.sync_push_note(note_id)
            except Exception:
                pass

        with self._lock:
            prev = self._autopush_timers.pop(note_id, None)
            if prev is not None:
                prev.cancel()
            delay = 3.0 if is_space else AUTOPUSH_DEBOUNCE_SEC
            t = threading.Timer(delay, _fire)
            t.daemon = True
            self._autopush_timers[note_id] = t
            t.start()

    # ---- LAN Scan ----

    def scan_lan_topology(self, cidr: str | None = None) -> dict[str, Any]:
        t0 = time.monotonic()
        try:
            from ..lan_scan import scan_lan_topology as _scan_lan

            res = _scan_lan(cidr=(cidr or "").strip() or None)
            diag_logger.record(
                "LAN",
                "LAN-SCAN",
                "scan_lan_topology",
                ok=bool(res.get("ok", True)),
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
            return res
        except Exception as exc:
            diag_logger.record("LAN", "LAN-SCAN_ERR", "scan_lan_topology", ok=False, detail=str(exc))
            return _err(f"扫描失败：{exc}", code="SCAN_ERROR")

    # ---- Sync Engine Endpoints ----

    def _run_sync(self, fn, *, stage: str = "sync_op"):
        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
        t0 = time.monotonic()
        try:
            engine = self._get_sync_engine()
            res = fn(engine)
            dur_ms = (time.monotonic() - t0) * 1000.0
            if isinstance(res, dict):
                norm = _normalize_sync_state(res)
                if stage != "sync_get_status":
                    diag_logger.record(
                        "SYNC",
                        f"SYNC-{stage.upper()}",
                        stage,
                        ok=bool(norm.get("ok", True)),
                        duration_ms=dur_ms,
                    )
                return norm
            return {"ok": True, "result": res}
        except Exception as exc:
            from ..sync_engine import redact_secrets

            clean_err = redact_secrets(str(exc))
            diag_logger.record("SYNC", "SYNC-ERROR", stage, ok=False, detail=clean_err)
            return _err(f"同步失败：{clean_err}", code="SYNC_ERROR")

    def sync_get_status(self) -> dict[str, Any]:
        return self._run_sync(lambda e: e.get_status(), stage="sync_get_status")

    def sync_set_device_label(self, label: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.set_device_label(label or ""), stage="set_label")

    def sync_configure_relay(self, uri: str = "", label: str = "") -> dict[str, Any]:
        def _do(e):
            eff_label = (label or "").strip() or DEFAULT_SYNC_LABEL
            res = e.configure_relay(uri or "", device_label=eff_label)
            if res.get("ok") and "status" not in res:
                res["status"] = e.get_status()
            return res

        return self._run_sync(_do, stage="configure_relay")

    def sync_use_default_relay(self, label: str = "") -> dict[str, Any]:
        def _do(e):
            res = e.use_default_relay(device_label=label or "")
            if res.get("ok") and "status" not in res:
                res["status"] = e.get_status()
            return res

        return self._run_sync(_do, stage="use_default_relay")

    def sync_use_cn_relay(self, passcode: str = "", label: str = "") -> dict[str, Any]:
        def _do(e):
            res = e.use_cn_relay(passcode=passcode or "", device_label=label or "")
            if res.get("ok") and "status" not in res:
                res["status"] = e.get_status()
            return res

        return self._run_sync(_do, stage="use_cn_relay")

    def sync_ping(self) -> dict[str, Any]:
        return self._run_sync(lambda e: e.ping(), stage="ping")

    def sync_pair_offer(self, mode: str = "qr") -> dict[str, Any]:
        return self._run_sync(lambda e: e.pair_offer(mode=mode or "qr"), stage="pair_offer")

    def sync_pair_accept(self, uri_or_code: str = "", label: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.pair_accept(uri_or_code or "", label=(label or "").strip() or None), stage="pair_accept")

    def sync_pair_poll(self, session_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.pair_poll(session_id or ""), stage="sync_get_status")

    def sync_confirm_sas(self, session_id: str = "", sas: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.pair_confirm_sas(session_id or "", sas or ""), stage="confirm_sas")

    def sync_pair_cancel(self, session_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.pair_cancel(session_id or ""), stage="pair_cancel")

    def sync_list_devices(self) -> dict[str, Any]:
        return self._run_sync(lambda e: e.list_devices(), stage="sync_get_status")

    def sync_revoke_device(self, device_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.revoke_device(device_id or ""), stage="revoke_device")

    def sync_send_note(self, device_id: str = "", note_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.send_note(device_id or "", note_id or ""), stage="send_note")

    def sync_share_note(self, note_id: str = "", device_id: str = "", mode: str = "qr") -> dict[str, Any]:
        return self._run_sync(lambda e: e.share_note(note_id or "", device_id=device_id or "", mode=mode or "qr"), stage="share_note")

    def sync_push_note(self, note_id: str = "", device_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.push_note(note_id or "", device_id=device_id or ""), stage="push_note")

    def sync_set_note_autopush(self, note_id: str = "", enabled: bool = True) -> dict[str, Any]:
        return self._safe_call(lambda: {"ok": True, **self._vault.set_note_autopush(note_id or "", bool(enabled))})

    def sync_send_oneshot(self, note_id: str = "", mode: str = "qr") -> dict[str, Any]:
        return self._run_sync(lambda e: e.send_oneshot(note_id or "", mode=mode or "qr"), stage="send_oneshot")

    def sync_recv_oneshot(self, uri_or_code: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.recv_oneshot(uri_or_code or ""), stage="recv_oneshot")

    def sync_list_inbox(self) -> dict[str, Any]:
        return self._run_sync(lambda e: e.list_inbox(), stage="sync_get_status")

    def sync_check_inbox(self) -> dict[str, Any]:
        return self._run_sync(lambda e: e.check_inbox(), stage="sync_get_status")

    def sync_pull_inbox(self, item_id: str | None = None) -> dict[str, Any]:
        def _do(e):
            res = e.pull_inbox(item_id=item_id or None)
            if res.get("ok") and "count" not in res:
                res["count"] = len(res.get("imported") or [])
            return res

        return self._run_sync(_do, stage="pull_inbox")

    def sync_list_spaces(self) -> dict[str, Any]:
        return self._run_sync(lambda e: e.list_spaces(), stage="space_list")

    def sync_create_space(self, name: str = "", color: str = "jade", device_ids: list[str] | None = None) -> dict[str, Any]:
        return self._run_sync(lambda e: e.create_space(name or "", color=color or "jade", device_ids=list(device_ids or [])), stage="space_create")

    def sync_invite_space(self, space_id: str = "", device_ids: list[str] | None = None) -> dict[str, Any]:
        return self._run_sync(lambda e: e.invite_to_space(space_id or "", list(device_ids or [])), stage="space_invite")

    def sync_respond_space_invite(self, space_id: str = "", accept: bool = True) -> dict[str, Any]:
        return self._run_sync(lambda e: e.respond_space_invite(space_id or "", bool(accept)), stage="space_respond")

    def sync_leave_space(self, space_id: str = "", target_device_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.leave_space(space_id or "", target_device_id=target_device_id or ""), stage="space_leave")

    def sync_push_space_note(self, note_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.push_space_note(note_id or ""), stage="space_push")

    def sync_reconcile_spaces(self, space_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.reconcile_spaces(space_id=(space_id or "").strip() or None), stage="space_reconcile")

    def sync_share_note_to_space(self, note_id: str = "", space_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.share_note_to_space(note_id or "", space_id or ""), stage="space_share")

    def sync_unshare_space_note(self, note_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.unshare_space_note(note_id or ""), stage="space_unshare")

    def sync_copy_space_note_to_local(self, note_id: str = "", target_notebook_id: str = "") -> dict[str, Any]:
        return self._run_sync(lambda e: e.copy_space_note_to_local(note_id or "", target_notebook_id or ""), stage="space_copy_local")

    # ---- Temporary Web Share ----

    def web_share_create(self, note_id: str = "", ttl_sec: int = 86400, burn_after_read: bool = False) -> dict[str, Any]:
        from .web_share import create_web_share

        return self._safe_call(lambda: create_web_share(self._vault, note_id or "", ttl_sec=int(ttl_sec or 86400), burn_after_read=bool(burn_after_read)))

    def web_share_list(self, note_id: str = "") -> dict[str, Any]:
        from .web_share import list_web_shares

        return self._safe_call(lambda: list_web_shares(self._vault, note_id or None))

    def web_share_revoke(self, share_id: str = "") -> dict[str, Any]:
        from .web_share import revoke_web_share

        return self._safe_call(lambda: revoke_web_share(self._vault, share_id or ""))

    def web_share_revoke_all(self, note_id: str = "") -> dict[str, Any]:
        from .web_share import revoke_all_web_shares

        return self._safe_call(lambda: revoke_all_web_shares(self._vault, note_id or None))

    # ---- Backup, Data Dir & Diagnostics Export ----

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
            diag_logger.record("VAULT", "VAULT-BACKUP_EXPORT", "export_backup", ok=True, detail=f"files={count}")
            return {"ok": True, "path": chosen, "fileCount": count}

        return self._safe_call(_run)

    def restore_backup(self) -> dict[str, Any]:
        chosen = self._pick_open_path(("润记备份 (*.rnbak)", "所有文件 (*.*)"))
        if not chosen:
            return _err("已取消恢复", code="CANCELLED", cancelled=True)

        def _run():
            res = self._vault.restore_backup(chosen)
            self._cancel_all_autopush_timers()
            self._clear_auto_ocr_queue()
            self._pdf_sessions.close_all()
            self._cleanup_staged_doc_dirs()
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
            diag_logger.record("VAULT", "VAULT-BACKUP_RESTORE", "restore_backup", ok=True)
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

    def export_diagnostics(self) -> dict[str, Any]:
        with self._lock:
            unlocked = bool(self._vault.is_unlocked)
            runtime_extra: dict[str, Any] = {"vaultUnlocked": unlocked}
            if unlocked:
                with contextlib.suppress(Exception):
                    runtime_extra["ocrMode"] = self._vault.get_ocr_public_config().get("mode", "builtin")
                with contextlib.suppress(Exception):
                    runtime_extra["voiceMode"] = self._vault.get_voice_public_config().get("mode", "builtin")

        diag_logger.record("UI", "UI-DIAG_EXPORT", "export_diagnostics", ok=True)
        report = diag_logger.export_report(__version__, extra=runtime_extra)
        json_str = json.dumps(report, ensure_ascii=False, indent=2)

        if self._window is None:
            return {"ok": True, "report": report, "json": json_str}

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        chosen = self._pick_save_path(
            f"RunNote_Diag_{ts}.json",
            ("JSON 文件 (*.json)", "所有文件 (*.*)"),
        )
        if not chosen:
            return _err("已取消", code="CANCELLED", cancelled=True)
        try:
            atomic_write_bytes(Path(chosen), json_str.encode("utf-8"))
            return {"ok": True, "path": str(chosen), "report": report, "json": json_str}
        except OSError as exc:
            return _err(f"导出失败：{exc}", code="IO_ERROR")
