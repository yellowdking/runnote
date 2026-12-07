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
    denoiser_models_ready,
    detect_script_lang,
    diarization_models_ready,
    ensure_offline_models,
    offline_models_ready,
    offline_ocr_ping,
    offline_ocr_recognize_bytes,
    offline_transcribe_bytes,
    offline_translate_text,
    offline_voice_ping,
    resolve_offline_models_dir,
    tts_models_ready,
    unload_offline_engines,
    unload_offline_models,
    warmup_offline_voice_async,
)
from .ocr_layout_api import OcrLayoutApiMixin, formula_to_latex, is_math_formula_text, reconstruct_table_and_formulas
from .semantic_vision import SemanticVisionApiMixin, analyze_image_visual_tags
from .sketch_smart_api import SketchSmartApiMixin, beautify_strokes_list
from .tts_api import TtsApiMixin, synthesize_tts_wav
from .video_notes_api import VideoNotesApiMixin, probe_video_duration_and_poster
from .voice_plus_api import VoicePlusApiMixin, assign_speakers_to_segments, denoise_samples, diarize_samples, encode_pcm16_wav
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
    "OcrLayoutApiMixin",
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
    "SemanticVisionApiMixin",
    "SketchSmartApiMixin",
    "SnapshotsApiMixin",
    "SyncLanApiMixin",
    "TodoApiMixin",
    "TodoReminderScheduler",
    "TtsApiMixin",
    "VALID_DIAG_DOMAINS",
    "VALID_SEARCH_SCOPES",
    "VideoNotesApiMixin",
    "VoicePlusApiMixin",
    "analyze_image_visual_tags",
    "assign_speakers_to_segments",
    "attachment_block_registry",
    "beautify_strokes_list",
    "build_locked_note_payload",
    "build_note_lock_dict",
    "check_biometric_available",
    "clear_biometric_cache",
    "composite_strokes_on_image",
    "denoise_samples",
    "denoiser_models_ready",
    "derive_note_lock_verifier",
    "detect_script_lang",
    "diag_logger",
    "diarization_models_ready",
    "diarize_samples",
    "encode_pcm16_wav",
    "ensure_offline_models",
    "extract_diagram_nodes_map",
    "extract_inline_tags",
    "extract_note_todos",
    "extract_note_wikilinks",
    "formula_to_latex",
    "is_math_formula_text",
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
    "probe_video_duration_and_poster",
    "read_system_clipboard",
    "reconstruct_table_and_formulas",
    "render_note_long_pil",
    "resolve_offline_models_dir",
    "sanitize_diag_text",
    "slice_long_image_to_a4_pages",
    "synthesize_tts_wav",
    "tokenize_for_fts",
    "tts_models_ready",
    "unload_offline_engines",
    "unload_offline_models",
    "verify_note_lock_passcode",
    "verify_os_biometrics",
    "warmup_offline_voice_async",
]
