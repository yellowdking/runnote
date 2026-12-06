"""Domain modules for RunNote v3.5+ modular architecture (`runnote/domains`)."""

from __future__ import annotations

from .ai_services_api import AiServicesApiMixin
from .diag import DiagLogger, VALID_DIAG_DOMAINS, diag_logger, sanitize_diag_text
from .fts_search import FtsSearchIndex, VALID_SEARCH_SCOPES, tokenize_for_fts
from .links_api import (
    LinksApiMixin,
    extract_diagram_nodes_map,
    extract_note_wikilinks,
    normalize_node_links,
)
from .media_office_api import MediaOfficeApiMixin, SAFE_EXTERNAL_DOC_EXTS
from .note_lock_api import (
    NOTE_LOCK_PBKDF2_ITERATIONS,
    NoteLockApiMixin,
    build_locked_note_payload,
    build_note_lock_dict,
    check_biometric_available,
    clear_biometric_cache,
    derive_note_lock_verifier,
    is_note_lock_enabled,
    normalize_note_lock,
    verify_note_lock_passcode,
    verify_os_biometrics,
)
from .notes_api import NotesApiMixin
from .pdf_export_api import (
    A4_DPI,
    A4_HEIGHT_PX,
    A4_WIDTH_PX,
    PdfExportApiMixin,
    composite_strokes_on_image,
    normalize_pdf_page_annotations,
    render_note_long_pil,
    slice_long_image_to_a4_pages,
)
from .offline_ai import (
    detect_script_lang,
    ensure_offline_models,
    offline_models_ready,
    offline_ocr_ping,
    offline_ocr_recognize_bytes,
    offline_transcribe_bytes,
    offline_translate_text,
    offline_voice_ping,
    resolve_offline_models_dir,
    unload_offline_models,
)
from .quick_capture import (
    QC_WINDOW_HEIGHT,
    QC_WINDOW_WIDTH,
    QuickCaptureApiMixin,
    QuickCaptureWindowController,
    extract_inline_tags,
    read_system_clipboard,
)
from .registry import (
    AttachmentBlockRegistry,
    BlockExtractorDescriptor,
    NoteTypeDescriptor,
    NoteTypeRegistry,
    attachment_block_registry,
    note_type_registry,
)
from .relay_gate import RELAY_MODES, RELAY_SERVICES, RelayGate
from .snapshots_api import AUTO_SNAPSHOT_INTERVAL_SEC, MAX_LOCAL_SNAPSHOTS, SnapshotsApiMixin
from .sync_lan_api import AUTOPUSH_DEBOUNCE_SEC, DEFAULT_SYNC_LABEL, SYNC_STATE_MAP, SyncLanApiMixin
from .todo_api import (
    DEFAULT_TODO_NOTE_TITLE,
    TodoApiMixin,
    TodoReminderScheduler,
    extract_note_todos,
    mutate_note_todo_content,
    normalize_due_at,
)

PDFExportApiMixin = PdfExportApiMixin

__all__ = [
    "A4_DPI",
    "A4_HEIGHT_PX",
    "A4_WIDTH_PX",
    "AUTO_SNAPSHOT_INTERVAL_SEC",
    "AUTOPUSH_DEBOUNCE_SEC",
    "AiServicesApiMixin",
    "AttachmentBlockRegistry",
    "BlockExtractorDescriptor",
    "DEFAULT_SYNC_LABEL",
    "DEFAULT_TODO_NOTE_TITLE",
    "DiagLogger",
    "FtsSearchIndex",
    "LinksApiMixin",
    "MAX_LOCAL_SNAPSHOTS",
    "MediaOfficeApiMixin",
    "NOTE_LOCK_PBKDF2_ITERATIONS",
    "NoteLockApiMixin",
    "NoteTypeDescriptor",
    "NoteTypeRegistry",
    "NotesApiMixin",
    "PDFExportApiMixin",
    "PdfExportApiMixin",
    "QC_WINDOW_HEIGHT",
    "QC_WINDOW_WIDTH",
    "QuickCaptureApiMixin",
    "QuickCaptureWindowController",
    "RELAY_MODES",
    "RELAY_SERVICES",
    "RelayGate",
    "SAFE_EXTERNAL_DOC_EXTS",
    "SYNC_STATE_MAP",
    "SnapshotsApiMixin",
    "SyncLanApiMixin",
    "TodoApiMixin",
    "TodoReminderScheduler",
    "VALID_DIAG_DOMAINS",
    "VALID_SEARCH_SCOPES",
    "attachment_block_registry",
    "build_locked_note_payload",
    "build_note_lock_dict",
    "check_biometric_available",
    "clear_biometric_cache",
    "composite_strokes_on_image",
    "derive_note_lock_verifier",
    "detect_script_lang",
    "diag_logger",
    "ensure_offline_models",
    "extract_diagram_nodes_map",
    "extract_inline_tags",
    "extract_note_todos",
    "extract_note_wikilinks",
    "is_note_lock_enabled",
    "mutate_note_todo_content",
    "normalize_due_at",
    "normalize_node_links",
    "normalize_note_lock",
    "normalize_pdf_page_annotations",
    "note_type_registry",
    "offline_models_ready",
    "offline_ocr_ping",
    "offline_ocr_recognize_bytes",
    "offline_transcribe_bytes",
    "offline_translate_text",
    "offline_voice_ping",
    "read_system_clipboard",
    "render_note_long_pil",
    "resolve_offline_models_dir",
    "sanitize_diag_text",
    "slice_long_image_to_a4_pages",
    "tokenize_for_fts",
    "unload_offline_models",
    "verify_note_lock_passcode",
    "verify_os_biometrics",
]
