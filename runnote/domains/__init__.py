"""Domain modules for RunNote v3.5+ modular architecture (`runnote/domains`)."""

from __future__ import annotations

from .ai_services_api import AiServicesApiMixin
from .diag import DiagLogger, VALID_DIAG_DOMAINS, diag_logger, sanitize_diag_text
from .media_office_api import MediaOfficeApiMixin, SAFE_EXTERNAL_DOC_EXTS
from .notes_api import NotesApiMixin
from .registry import (
    AttachmentBlockRegistry,
    BlockExtractorDescriptor,
    NoteTypeDescriptor,
    NoteTypeRegistry,
    attachment_block_registry,
    note_type_registry,
)
from .relay_gate import RELAY_MODES, RELAY_SERVICES, RelayGate
from .sync_lan_api import AUTOPUSH_DEBOUNCE_SEC, DEFAULT_SYNC_LABEL, SYNC_STATE_MAP, SyncLanApiMixin

__all__ = [
    "AUTOPUSH_DEBOUNCE_SEC",
    "AiServicesApiMixin",
    "AttachmentBlockRegistry",
    "BlockExtractorDescriptor",
    "DEFAULT_SYNC_LABEL",
    "DiagLogger",
    "MediaOfficeApiMixin",
    "NoteTypeDescriptor",
    "NoteTypeRegistry",
    "NotesApiMixin",
    "RELAY_MODES",
    "RELAY_SERVICES",
    "RelayGate",
    "SAFE_EXTERNAL_DOC_EXTS",
    "SYNC_STATE_MAP",
    "SyncLanApiMixin",
    "VALID_DIAG_DOMAINS",
    "attachment_block_registry",
    "diag_logger",
    "note_type_registry",
    "sanitize_diag_text",
]
