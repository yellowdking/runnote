"""Pluggable NoteTypeRegistry and AttachmentBlockRegistry (`runnote/domains/registry.py`)."""

from __future__ import annotations

import copy
import html
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable

from ..sync_room_bridge import sanitize_text_note_embeds_and_body
from ..templates import default_content_for_type

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_ASSET_HEX_RE = re.compile(r"[a-f0-9]{64}")
_HTML_ASSET_RE = re.compile(r'data-asset-id=["\']([a-fA-F0-9]{64})["\']', re.IGNORECASE)
_URI_ASSET_RE = re.compile(r"asset://([a-fA-F0-9]{64})", re.IGNORECASE)
_GIF_ALT_RE = re.compile(r"!\[[^\]]*动图[^\]]*\]\(asset://([a-fA-F0-9]{64})\)", re.IGNORECASE)
_GIF_FIG_RE = re.compile(
    r'<figure[^>]*data-asset-id=["\']([a-fA-F0-9]{64})["\'][^>]*>.*?alt=["\'][^"\']*动图[^"\']*["\'].*?</figure>',
    re.IGNORECASE | re.DOTALL,
)
_MD_INLINE_ASSET_RE = re.compile(
    r"!\[[^\]]*\]\((?:asset://[a-f0-9]{64}|voice://[A-Za-z0-9_-]{1,96}|doc://[A-Za-z0-9_-]{1,96}|video://[A-Za-z0-9_-]{1,96})\)",
    re.IGNORECASE,
)


def _strip_html(markup: str) -> str:
    text = _TAG_RE.sub(" ", markup or "")
    text = html.unescape(text)
    return _WS_RE.sub(" ", text).strip()


@dataclass(frozen=True)
class NoteTypeDescriptor:
    type_id: str
    label: str
    default_title: str
    default_content_factory: Callable[[], dict[str, Any]]
    search_excerpt_extractor: Callable[[dict[str, Any]], tuple[list[str], str]]
    builtin: bool = False


@dataclass(frozen=True)
class BlockExtractorDescriptor:
    kind: str
    search_extractor: Callable[[dict[str, Any], str, str], list[str]]
    asset_extractor: Callable[[dict[str, Any], str, str], list[str]]
    excerpt_fallback: Callable[[dict[str, Any], str, str], str] | None = None
    priority: int = 100
    builtin: bool = False


class AttachmentBlockRegistry:
    """Extensible registry of rich text inline/attachment block extractors."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._items: dict[str, BlockExtractorDescriptor] = {}

    def register(self, descriptor: BlockExtractorDescriptor) -> None:
        kind = str(descriptor.kind or "").strip().lower()
        if not kind:
            raise ValueError("Block kind cannot be empty")
        with self._lock:
            self._items[kind] = descriptor

    def unregister(self, kind: str) -> bool:
        key = str(kind or "").strip().lower()
        with self._lock:
            cur = self._items.get(key)
            if cur is None or cur.builtin:
                return False
            del self._items[key]
            return True

    def get(self, kind: str) -> BlockExtractorDescriptor | None:
        with self._lock:
            return self._items.get(str(kind or "").strip().lower())

    def kinds(self) -> list[str]:
        with self._lock:
            return [d.kind for d in sorted(self._items.values(), key=lambda x: (x.priority, x.kind))]

    def list_descriptors(self) -> list[BlockExtractorDescriptor]:
        with self._lock:
            return sorted(self._items.values(), key=lambda x: (x.priority, x.kind))

    def extract_text_blocks_search_and_fallback(
        self,
        sanitized_content: dict[str, Any],
        html_str: str,
        md_str: str,
    ) -> tuple[list[str], str]:
        parts: list[str] = []
        fallback_excerpt = ""
        for desc in self.list_descriptors():
            extracted = desc.search_extractor(sanitized_content, html_str, md_str)
            if extracted:
                parts.extend(str(p) for p in extracted if p)
            if not fallback_excerpt and desc.excerpt_fallback is not None:
                cand = desc.excerpt_fallback(sanitized_content, html_str, md_str)
                if cand:
                    fallback_excerpt = cand
        return parts, fallback_excerpt

    def extract_asset_ids(self, content: dict[str, Any]) -> list[str]:
        if not isinstance(content, dict):
            return []
        html_str = str(content.get("html") or content.get("bodyHtml") or "")
        md_str = str(content.get("markdown") or "")
        found: list[str] = []
        seen: set[str] = set()
        for desc in self.list_descriptors():
            for raw_id in desc.asset_extractor(content, html_str, md_str):
                aid = str(raw_id or "").strip().lower()
                if len(aid) == 64 and _ASSET_HEX_RE.fullmatch(aid) and aid not in seen:
                    seen.add(aid)
                    found.append(aid)
        return found


class NoteTypeRegistry:
    """Extensible registry of note types, default templates, and search/excerpt extractors."""

    def __init__(self, synced_type_set: set[str] | None = None) -> None:
        self._lock = threading.RLock()
        self._items: dict[str, NoteTypeDescriptor] = {}
        self._synced_set = synced_type_set

    def bind_valid_types_set(self, target_set: set[str]) -> None:
        with self._lock:
            self._synced_set = target_set
            target_set.update(self._items.keys())

    def register(self, descriptor: NoteTypeDescriptor) -> None:
        tid = str(descriptor.type_id or "").strip().lower()
        if not tid or not re.match(r"^[a-z0-9_-]{1,32}$", tid):
            raise ValueError(f"无效的笔记类型标识: {descriptor.type_id}")
        with self._lock:
            self._items[tid] = descriptor
            if self._synced_set is not None:
                self._synced_set.add(tid)

    def unregister(self, type_id: str) -> bool:
        tid = str(type_id or "").strip().lower()
        with self._lock:
            cur = self._items.get(tid)
            if cur is None or cur.builtin:
                return False
            del self._items[tid]
            if self._synced_set is not None:
                self._synced_set.discard(tid)
            return True

    def get(self, type_id: str) -> NoteTypeDescriptor | None:
        with self._lock:
            return self._items.get(str(type_id or "").strip().lower())

    def is_valid(self, type_id: str) -> bool:
        with self._lock:
            return str(type_id or "").strip().lower() in self._items

    def valid_types(self) -> set[str]:
        with self._lock:
            return set(self._items.keys())

    def default_title(self, type_id: str) -> str:
        desc = self.get(type_id)
        return desc.default_title if desc is not None else "未命名笔记"

    def default_content(self, type_id: str) -> dict[str, Any]:
        desc = self.get(type_id)
        if desc is not None:
            return copy.deepcopy(desc.default_content_factory())
        return default_content_for_type(type_id)

    def extract_search_and_excerpt(self, note: dict[str, Any]) -> tuple[str, str]:
        ntype = str(note.get("type") or "text").strip().lower()
        content = note.get("content")
        safe_content = content if isinstance(content, dict) else {}
        desc = self.get(ntype)
        if desc is None:
            parts: list[str] = []
            excerpt = ""
        else:
            parts, excerpt = desc.search_excerpt_extractor(safe_content)
        search_text = _WS_RE.sub(" ", " ".join(str(p) for p in parts if p)).strip()[:4000]
        return search_text, str(excerpt or "")[:96]


attachment_block_registry = AttachmentBlockRegistry()
note_type_registry = NoteTypeRegistry()


def _register_builtin_blocks() -> None:
    def _doc_search(content: dict[str, Any], _h: str, _m: str) -> list[str]:
        parts: list[str] = []
        for d in content.get("docAttachments") or []:
            if isinstance(d, dict):
                if d.get("fileName"):
                    parts.append(str(d["fileName"]))
                if d.get("previewText"):
                    parts.append(str(d["previewText"]))
        return parts

    def _doc_assets(content: dict[str, Any], _h: str, _m: str) -> list[str]:
        return [
            str(d["assetId"])
            for d in (content.get("docAttachments") or [])
            if isinstance(d, dict) and d.get("assetId")
        ]

    def _doc_fallback(content: dict[str, Any], _h: str, _m: str) -> str:
        docs = [d for d in (content.get("docAttachments") or []) if isinstance(d, dict)]
        return f"[文档 · {len(docs)}]" if docs else ""

    def _voice_search(content: dict[str, Any], _h: str, _m: str) -> list[str]:
        from ..voice_client import extract_text_voice_clips_search

        v_parts, _ = extract_text_voice_clips_search(content)
        return v_parts

    def _voice_assets(content: dict[str, Any], _h: str, _m: str) -> list[str]:
        out: list[str] = []
        for clip in content.get("voiceClips") or []:
            if isinstance(clip, dict):
                for seg in clip.get("segments") or []:
                    if isinstance(seg, dict) and seg.get("assetId"):
                        out.append(str(seg["assetId"]))
        return out

    def _voice_fallback(content: dict[str, Any], _h: str, _m: str) -> str:
        from ..voice_client import extract_text_voice_clips_search

        _, v_cnt = extract_text_voice_clips_search(content)
        return f"[语音 · {v_cnt}段]" if v_cnt > 0 else ""

    def _video_search(content: dict[str, Any], _h: str, _m: str) -> list[str]:
        parts: list[str] = []
        for v in content.get("videoAttachments") or []:
            if not isinstance(v, dict):
                continue
            for k in ("fileName", "title", "transcript"):
                if str(v.get(k) or "").strip():
                    parts.append(str(v[k]).strip())
            for m in v.get("markers") or []:
                if isinstance(m, dict) and str(m.get("text") or m.get("label") or "").strip():
                    parts.append(str(m.get("text") or m.get("label")).strip())
            for s in (v.get("segments") or v.get("transcriptSegments") or []):
                if isinstance(s, dict):
                    spk = str(s.get("speaker") or "").strip()
                    txt = str(s.get("text") or "").strip()
                    if spk:
                        parts.append(spk)
                    if txt:
                        parts.append(txt)
        return parts

    def _video_assets(content: dict[str, Any], _h: str, _m: str) -> list[str]:
        out: list[str] = []
        for v in content.get("videoAttachments") or []:
            if isinstance(v, dict):
                for k in ("assetId", "posterAssetId"):
                    if v.get(k):
                        out.append(str(v[k]))
        return out

    def _video_fallback(content: dict[str, Any], _h: str, _m: str) -> str:
        vids = [v for v in (content.get("videoAttachments") or []) if isinstance(v, dict)]
        return f"[视频 · {len(vids)}]" if vids else ""

    def _gif_assets(_c: dict[str, Any], html_str: str, md_str: str) -> list[str]:
        return [*_GIF_FIG_RE.findall(html_str), *_GIF_ALT_RE.findall(md_str)]

    def _img_assets(_c: dict[str, Any], html_str: str, md_str: str) -> list[str]:
        combined = f"{html_str}\n{md_str}"
        return [*_HTML_ASSET_RE.findall(combined), *_URI_ASSET_RE.findall(combined), *_ASSET_HEX_RE.findall(combined.lower())]

    def _img_fallback(_c: dict[str, Any], html_str: str, md_str: str) -> str:
        ids = set(_ASSET_HEX_RE.findall(f"{html_str}\n{md_str}".lower()))
        return f"[图片 · {len(ids)}张]" if ids else ""

    attachment_block_registry.register(
        BlockExtractorDescriptor("doc", _doc_search, _doc_assets, _doc_fallback, priority=10, builtin=True)
    )
    attachment_block_registry.register(
        BlockExtractorDescriptor("voice", _voice_search, _voice_assets, _voice_fallback, priority=20, builtin=True)
    )
    attachment_block_registry.register(
        BlockExtractorDescriptor("videoAttachments", _video_search, _video_assets, _video_fallback, priority=22, builtin=True)
    )
    attachment_block_registry.register(
        BlockExtractorDescriptor("table", lambda _c, _h, _m: [], lambda _c, _h, _m: [], None, priority=30, builtin=True)
    )
    attachment_block_registry.register(
        BlockExtractorDescriptor("gif", lambda _c, _h, _m: [], _gif_assets, None, priority=40, builtin=True)
    )
    attachment_block_registry.register(
        BlockExtractorDescriptor("image", lambda _c, _h, _m: [], _img_assets, _img_fallback, priority=50, builtin=True)
    )


def _register_builtin_note_types() -> None:
    def _extract_text(content: dict[str, Any]) -> tuple[list[str], str]:
        from ..vault_codec import markdown_to_html

        sanitized = sanitize_text_note_embeds_and_body(content, markdown_to_html)
        html_str = str(sanitized.get("html") or "")
        md_str = str(sanitized.get("markdown") or "")
        raw_plain = _strip_html(html_str) or md_str.strip()
        plain = _WS_RE.sub(" ", _MD_INLINE_ASSET_RE.sub(" ", raw_plain)).strip()

        meta_parts: list[str] = []
        diagrams = sanitized.get("embeds") or []
        for emb in diagrams:
            if isinstance(emb, dict) and emb.get("title"):
                meta_parts.append(str(emb["title"]))

        blk_parts, blk_fallback = attachment_block_registry.extract_text_blocks_search_and_fallback(
            sanitized, html_str, md_str
        )
        meta_parts.extend(blk_parts)

        parts: list[str] = []
        if plain:
            parts.append(plain[:3000] if meta_parts else plain)
        parts.extend(meta_parts)

        if plain:
            excerpt = plain[:96]
        elif blk_fallback:
            excerpt = blk_fallback
        elif diagrams:
            excerpt = f"[关联图示 · {len(diagrams)}]"
        else:
            excerpt = ""
        return parts, excerpt

    def _extract_voice(content: dict[str, Any]) -> tuple[list[str], str]:
        from ..voice_client import extract_voice_search_and_excerpt

        return extract_voice_search_and_excerpt(content)

    def _extract_mindmap(content: dict[str, Any]) -> tuple[list[str], str]:
        nodes = content.get("nodes") or {}
        labels = [str(n.get("text", "")).strip() for n in nodes.values() if isinstance(n, dict) and n.get("text")]
        return labels, " · ".join(labels[:5])[:96]

    def _extract_topology(content: dict[str, Any]) -> tuple[list[str], str]:
        parts: list[str] = []
        groups = content.get("groups") or []
        nodes = content.get("nodes") or []
        links = content.get("links") or []
        for g in groups:
            if isinstance(g, dict):
                for k in ("title", "subnet"):
                    if g.get(k):
                        parts.append(str(g[k]))
        device_names: list[str] = []
        for n in nodes:
            if isinstance(n, dict):
                name = str(n.get("name", "")).strip()
                if name:
                    device_names.append(name)
                for k in ("name", "ip", "mac", "role", "notes", "deviceType"):
                    if n.get(k):
                        parts.append(str(n[k]))
        for lnk in links:
            if isinstance(lnk, dict):
                for k in ("label", "vlan", "bandwidth"):
                    if lnk.get(k):
                        parts.append(str(lnk[k]))
        excerpt = (f"{len(nodes)} 台设备 · " + " / ".join(device_names[:4]) if nodes else "空白网络拓扑")[:96]
        return parts, excerpt

    def _extract_sketch(content: dict[str, Any]) -> tuple[list[str], str]:
        shapes = content.get("shapes") or []
        strokes = content.get("strokes") or []
        texts = [
            str(s.get("text", "")).strip()
            for s in shapes
            if isinstance(s, dict) and s.get("kind") == "text" and s.get("text")
        ]
        if texts:
            excerpt = " · ".join(texts[:4])[:96]
        else:
            excerpt = f"{len(strokes)} 笔手绘 · {len(shapes)} 个图形" if (strokes or shapes) else "空白涂鸦画板"
        return texts, excerpt

    for tid, lbl, title in (
        ("text", "图文", "未命名图文笔记"),
        ("sketch", "涂鸦", "未命名涂鸦画板"),
        ("mindmap", "导图", "未命名思维导图"),
        ("topology", "拓扑", "未命名网络拓扑"),
        ("voice", "语音", "未命名语音笔记"),
    ):
        ext_map = {
            "text": _extract_text,
            "sketch": _extract_sketch,
            "mindmap": _extract_mindmap,
            "topology": _extract_topology,
            "voice": _extract_voice,
        }
        note_type_registry.register(
            NoteTypeDescriptor(
                type_id=tid,
                label=lbl,
                default_title=title,
                default_content_factory=lambda t=tid: default_content_for_type(t),
                search_excerpt_extractor=ext_map[tid],
                builtin=True,
            )
        )


_register_builtin_blocks()
_register_builtin_note_types()
