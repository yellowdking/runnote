"""JS-to-Python API bridge facade exposed via `window.pywebview.api`."""

from __future__ import annotations

import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .crypto import VaultAuthError, VaultCorruptionError
from .domains.ai_services_api import AiServicesApiMixin
from .domains.diag import _decode_data_url, _err, diag_logger
from .domains.links_api import LinksApiMixin
from .domains.media_office_api import SAFE_EXTERNAL_DOC_EXTS, MediaOfficeApiMixin
from .domains.note_lock_api import NoteLockApiMixin
from .domains.notes_api import NotesApiMixin
from .domains.ocr_layout_api import OcrLayoutApiMixin
from .domains.pdf_export_api import PdfExportApiMixin
from .domains.quick_capture import QuickCaptureApiMixin, QuickCaptureWindowController
from .domains.semantic_vision import SemanticVisionApiMixin
from .domains.sketch_smart_api import SketchSmartApiMixin
from .domains.snapshots_api import SnapshotsApiMixin
from .domains.sync_lan_api import (
    AUTOPUSH_DEBOUNCE_SEC,
    DEFAULT_SYNC_LABEL,
    SYNC_STATE_MAP,
    SyncLanApiMixin,
    _normalize_sync_state,
)
from .domains.todo_api import TodoApiMixin, TodoReminderScheduler
from .domains.video_notes_api import VideoNotesApiMixin
from .domains.voice_plus_api import VoicePlusApiMixin
from .pdf_tools import PdfSessionManager
from .vault import VaultLockedError, VaultManager

__all__ = [
    "AUTOPUSH_DEBOUNCE_SEC",
    "DEFAULT_SYNC_LABEL",
    "LinksApiMixin",
    "NoteLockApiMixin",
    "OcrLayoutApiMixin",
    "PdfExportApiMixin",
    "QuickCaptureApiMixin",
    "QuickCaptureWindowController",
    "RunNoteApi",
    "SAFE_EXTERNAL_DOC_EXTS",
    "SYNC_STATE_MAP",
    "SemanticVisionApiMixin",
    "SketchSmartApiMixin",
    "SnapshotsApiMixin",
    "TodoApiMixin",
    "TodoReminderScheduler",
    "VideoNotesApiMixin",
    "VoicePlusApiMixin",
    "_decode_data_url",
    "_err",
    "_normalize_sync_state",
]


class RunNoteApi(
    NotesApiMixin,
    NoteLockApiMixin,
    LinksApiMixin,
    TodoApiMixin,
    QuickCaptureApiMixin,
    MediaOfficeApiMixin,
    PdfExportApiMixin,
    AiServicesApiMixin,
    VoicePlusApiMixin,
    OcrLayoutApiMixin,
    SemanticVisionApiMixin,
    SketchSmartApiMixin,
    VideoNotesApiMixin,
    SyncLanApiMixin,
    SnapshotsApiMixin,
):
    """Unified pywebview JS API composed from domain-focused mixins."""

    def __init__(
        self,
        vault: VaultManager,
        *,
        on_tray_settings: Callable[[bool, str], dict[str, Any] | None] | None = None,
        on_hide_to_tray: Callable[[], bool] | None = None,
        clipboard_provider_override: Callable[[], dict[str, Any]] | None = None,
        biometric_verifier_override: Callable[..., bool] | None = None,
        biometric_available_override: Callable[[], bool] | None = None,
    ):
        self._vault = vault
        self._lock = threading.RLock()
        self._window: Any = None
        self._on_tray_settings = on_tray_settings
        self._on_hide_to_tray = on_hide_to_tray
        self._qc_controller: QuickCaptureWindowController | None = None
        self._clipboard_provider_override = clipboard_provider_override
        self._biometric_verifier_override = biometric_verifier_override
        self._biometric_available_override = biometric_available_override
        self.biometric_verifier_override = biometric_verifier_override
        self.biometric_available_override = biometric_available_override
        self._sync_engine: Any = None
        self._autopush_timers: dict[str, threading.Timer] = {}
        self._auto_ocr_queue: queue.Queue[tuple[int, str, str] | None] = queue.Queue()
        self._auto_ocr_inflight: set[tuple[int, str, str]] = set()
        self._auto_ocr_epoch: int = 0
        self._auto_ocr_worker: threading.Thread | None = None
        self._window_size_restored: bool = False
        self._pdf_sessions = PdfSessionManager()
        self._staged_doc_dirs: set[Path] = set()
        self._tray: Any = None
        self._last_activity_mono: float = time.monotonic()
        self._reminder_notify_cb: Callable[[str, str], Any] | None = None
        self._todo_scheduler = TodoReminderScheduler(self, auto_start=True)
        from .domains.offline_ai import warmup_offline_voice_async

        warmup_offline_voice_async()

    def attach_window(self, window: Any) -> None:
        self._window = window

    def attach_tray(self, tray: Any) -> None:
        self._tray = tray

    def set_reminder_notify_callback(self, cb: Callable[[str, str], Any] | None) -> None:
        self._reminder_notify_cb = cb

    def set_tray_callback(self, cb: Callable[[bool, str], dict[str, Any] | None] | None) -> None:
        self._on_tray_settings = cb

    def set_hide_to_tray_callback(self, cb: Callable[[], bool] | None) -> None:
        self._on_hide_to_tray = cb

    @property
    def last_activity_mono(self) -> float:
        return self._last_activity_mono

    def mark_user_activity(self) -> None:
        self._last_activity_mono = time.monotonic()

    def shutdown(self) -> None:
        self._todo_scheduler.stop()
        self.quick_capture_destroy()
        self._cancel_all_autopush_timers()
        self._clear_auto_ocr_queue(stop_worker=True)
        self._pdf_sessions.close_all()
        self._cleanup_staged_doc_dirs()
        from .domains.offline_ai import unload_offline_models

        unload_offline_models()
        if self._sync_engine is not None:
            try:
                self._sync_engine.close()
            except Exception:
                pass
        try:
            self._vault.force_clear_memory()
        except Exception:
            pass

    @staticmethod
    def _map_exception(exc: Exception) -> dict[str, Any]:
        if isinstance(exc, VaultAuthError):
            return _err(str(exc), code="WRONG_PASSWORD")
        if isinstance(exc, VaultLockedError):
            return _err(str(exc), code="VAULT_LOCKED")
        if isinstance(exc, PermissionError):
            return _err(str(exc), code="NO_PASSWORD_SET")
        if isinstance(exc, VaultCorruptionError):
            return _err(str(exc), code="CORRUPT_DATA")
        if isinstance(exc, FileNotFoundError):
            return _err(str(exc), code="NOT_FOUND")
        if isinstance(exc, ValueError):
            return _err(str(exc), code="INVALID_ARGUMENT")
        diag_logger.record("VAULT", "VAULT-INTERNAL_ERR", "safe_call", ok=False, detail=str(exc))
        return _err(f"操作失败：{exc}", code="INTERNAL_ERROR")

    def _safe_call(self, fn):
        try:
            with self._lock:
                return fn()
        except Exception as exc:
            return self._map_exception(exc)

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
        chosen = str(res[0]) if isinstance(res, (list, tuple)) else str(res)
        if not chosen:
            return None
        expected_ext = Path(default_name or "").suffix
        if expected_ext and not Path(chosen).suffix:
            chosen += expected_ext
        return chosen

    def _pick_open_path(self, file_types: tuple[str, ...]) -> str | None:
        if self._window is None:
            return None
        import webview

        dialog_type = getattr(webview.FileDialog, "OPEN", getattr(webview, "OPEN_DIALOG", 10))
        eff_types = () if (sys.platform == "darwin" and file_types == ("所有文件 (*.*)",)) else file_types
        res = self._window.create_file_dialog(
            dialog_type,
            allow_multiple=False,
            file_types=eff_types,
        )
        if not res:
            return None
        if isinstance(res, (list, tuple)):
            return str(res[0]) if res else None
        return str(res)
