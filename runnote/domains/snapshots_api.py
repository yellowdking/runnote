"""Rolling local encrypted vault snapshots mixin (`runnote/domains/snapshots_api.py`)."""

from __future__ import annotations

import contextlib
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .diag import diag_logger

MAX_LOCAL_SNAPSHOTS = 5
AUTO_SNAPSHOT_INTERVAL_SEC = 86400.0
SNAP_NAME_RE = re.compile(r"^snap_(\d{8})_(\d{6})_([a-f0-9]{4})\.rnbak$")

_snap_seq_lock = threading.Lock()
_snap_seq_counter = secrets.randbelow(0x4000)


def _next_snap_filename(now_dt: datetime | None = None) -> str:
    global _snap_seq_counter
    dt = now_dt or datetime.now()
    with _snap_seq_lock:
        _snap_seq_counter = (_snap_seq_counter + 1) & 0xFFFF
        seq_hex = f"{_snap_seq_counter:04x}"
    return f"snap_{dt.strftime('%Y%m%d_%H%M%S')}_{seq_hex}.rnbak"


def _resolve_safe_snapshot_path(backups_dir: Path, snapshot_id: str) -> Path:
    clean_id = str(snapshot_id or "").strip()
    if (
        not clean_id
        or "/" in clean_id
        or "\\" in clean_id
        or ".." in clean_id
        or ":" in clean_id
        or not SNAP_NAME_RE.match(clean_id)
    ):
        raise ValueError("无效的快照标识")
    bdir = backups_dir.resolve()
    target = (backups_dir / clean_id).resolve()
    if target.parent != bdir:
        raise ValueError("无效的快照标识")
    return target


def _snapshot_sort_key(path: Path) -> tuple[float, str]:
    try:
        st = path.stat()
        return (float(st.st_mtime_ns), path.name)
    except OSError:
        return (0.0, path.name)


def _snapshot_info(path: Path) -> dict[str, Any]:
    st = path.stat()
    iso_ts = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return {
        "id": path.name,
        "createdAt": iso_ts,
        "sizeBytes": int(st.st_size),
    }


class SnapshotsApiMixin:
    """Rolling local `.rnbak` vault snapshots (`snap_YYYYMMDD_HHMMSS_<4hex>.rnbak`, max 5)."""

    _vault: Any
    _lock: threading.RLock
    _sync_engine: Any
    _pdf_sessions: Any

    def _iter_snap_files(self) -> list[Path]:
        bdir = self._vault.backups_dir
        if not bdir.is_dir():
            return []
        files = [
            p
            for p in bdir.iterdir()
            if p.is_file() and SNAP_NAME_RE.match(p.name)
        ]
        files.sort(key=_snapshot_sort_key, reverse=True)
        return files

    def _prune_local_snapshots(self, keep: int = MAX_LOCAL_SNAPSHOTS) -> list[Path]:
        files = self._iter_snap_files()
        cap = max(1, int(keep))
        for stale in files[cap:]:
            with contextlib.suppress(OSError):
                stale.unlink(missing_ok=True)
        return files[:cap]

    def _create_snapshot_unlocked(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        self._vault._require_unlocked()
        bdir = self._vault.backups_dir
        bdir.mkdir(parents=True, exist_ok=True)
        fname = _next_snap_filename()
        dest = bdir / fname
        while dest.exists():
            fname = _next_snap_filename()
            dest = bdir / fname
        self._vault.export_backup(dest)
        kept = self._prune_local_snapshots(MAX_LOCAL_SNAPSHOTS)
        created_info = _snapshot_info(dest) if dest.is_file() else _snapshot_info(kept[0])
        all_infos = [_snapshot_info(p) for p in kept if p.is_file()]
        return created_info, all_infos

    def _maybe_auto_local_snapshot(self) -> dict[str, Any] | None:
        with contextlib.suppress(Exception):
            with self._lock:
                if not self._vault.is_unlocked or len(getattr(self._vault, "_index", {})) < 1:
                    return None
                snaps = self._iter_snap_files()
                if snaps:
                    latest_mtime = max(p.stat().st_mtime for p in snaps)
                    if (time.time() - latest_mtime) < AUTO_SNAPSHOT_INTERVAL_SEC:
                        return None
                info, _ = self._create_snapshot_unlocked()
                diag_logger.record("VAULT", "VAULT-SNAP_AUTO", "auto_local_snapshot", ok=True)
                return info
        return None

    def list_local_snapshots(self) -> dict[str, Any]:
        def _run():
            self._vault._require_unlocked()
            snaps = [_snapshot_info(p) for p in self._iter_snap_files()]
            return {"ok": True, "snapshots": snaps}

        return self._safe_call(_run)

    def create_local_snapshot(self) -> dict[str, Any]:
        def _run():
            info, all_snaps = self._create_snapshot_unlocked()
            diag_logger.record("VAULT", "VAULT-SNAP_CREATE", "create_local_snapshot", ok=True)
            return {"ok": True, "snapshot": info, "snapshots": all_snaps}

        return self._safe_call(_run)

    def restore_local_snapshot(self, snapshot_id: str = "") -> dict[str, Any]:
        def _run():
            target = _resolve_safe_snapshot_path(self._vault.backups_dir, snapshot_id)
            if not target.is_file():
                raise FileNotFoundError("找不到该快照")
            res = self._vault.restore_backup(target)
            self._cancel_all_autopush_timers()
            self._clear_auto_ocr_queue()
            self._pdf_sessions.close_all()
            self._cleanup_staged_doc_dirs()
            if self._sync_engine is not None:
                with contextlib.suppress(Exception):
                    self._sync_engine.lock()
            if not res.get("needsUnlock") and self._vault.is_unlocked:
                with contextlib.suppress(Exception):
                    cfg = self._vault.get_public_config()
                    self._apply_theme_internal(cfg.get("theme", "light"))
                    self._apply_tray_from_config(cfg)
                    res["config"] = cfg
                    res["notes"] = self._vault.list_notes()
            diag_logger.record("VAULT", "VAULT-SNAP_RESTORE", "restore_local_snapshot", ok=True)
            return {"ok": True, **res}

        return self._safe_call(_run)

    def delete_local_snapshot(self, snapshot_id: str = "") -> dict[str, Any]:
        def _run():
            self._vault._require_unlocked()
            target = _resolve_safe_snapshot_path(self._vault.backups_dir, snapshot_id)
            if not target.is_file():
                raise FileNotFoundError("找不到该快照")
            target.unlink()
            snaps = [_snapshot_info(p) for p in self._iter_snap_files()]
            diag_logger.record("VAULT", "VAULT-SNAP_DELETE", "delete_local_snapshot", ok=True)
            return {"ok": True, "snapshots": snaps}

        return self._safe_call(_run)
