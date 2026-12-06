"""In-memory SQLite FTS5 full-text search & encrypted document text cache (`runnote/domains/fts_search.py`)."""

from __future__ import annotations

import contextlib
import re
import sqlite3
import threading
import unicodedata
from pathlib import Path
from typing import Any

from ..crypto import KIND_INDEX, VaultCorruptionError, atomic_write_bytes, decrypt_json, encrypt_json
from ..office_codec import normalize_doc_mime_and_ext, parse_office_bytes
from ..pdf_tools import extract_pdf_text
from ..qr_codec import collect_note_asset_ids
from ..sync_room_bridge import sanitize_text_note_embeds_and_body
from .registry import _MD_INLINE_ASSET_RE, _WS_RE, _strip_html, attachment_block_registry, note_type_registry

MAX_ATTACHMENT_TEXT_CHARS = 8000
DOC_TEXT_CACHE_FILENAME = "doc_text_cache.enc"
DOC_TEXT_CACHE_FILE_ID = "doc_text_cache"
VALID_SEARCH_SCOPES = ("all", "text", "voice", "attachment", "ocr")
_INDEXABLE_DOC_EXTS = {".docx", ".doc", ".xlsx", ".csv", ".tsv", ".pptx", ".txt", ".md", ".rtf", ".pdf"}
_ASSET_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
_CJK_RUN_RE = re.compile(r"^[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]+$")
_TOKEN_SCAN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]+|[a-z\u00c0-\u024f0-9_]+")


def _norm_low(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or "")).lower()


def tokenize_for_fts(text: str) -> str:
    """Emit lowercase ASCII/word tokens plus CJK unigrams & adjacent bigrams for SQLite FTS5 `unicode61`."""
    norm = _norm_low(text)
    if not norm:
        return ""
    tokens: list[str] = []
    for m in _TOKEN_SCAN_RE.finditer(norm):
        chunk = m.group(0)
        if _CJK_RUN_RE.match(chunk):
            tokens.extend(list(chunk))
            tokens.extend(chunk[i : i + 2] for i in range(len(chunk) - 1))
        else:
            tokens.append(chunk)
            if "_" in chunk:
                tokens.extend(part for part in chunk.split("_") if part)
    return " ".join(tokens)


def _build_term_fts_clause(term: str) -> str:
    parts: list[str] = []
    for m in _TOKEN_SCAN_RE.finditer(_norm_low(term)):
        c = m.group(0)
        parts.extend(([f'"{c}"'] if len(c) == 1 else [f'"{c[i : i + 2]}"' for i in range(len(c) - 1)]) if _CJK_RUN_RE.match(c) else [f'"{c}"*'])
    return " AND ".join(parts)


def extract_asset_document_text(
    raw_bytes: bytes, file_name: str = "", mime: str = "", max_chars: int = MAX_ATTACHMENT_TEXT_CHARS
) -> str:
    """Extract up to `max_chars` plaintext from Office, text/CSV/RTF, or PDF bytes."""
    if not raw_bytes:
        return ""
    cap = max(1, int(max_chars or MAX_ATTACHMENT_TEXT_CHARS))
    norm_mime, ext = normalize_doc_mime_and_ext(file_name, mime)
    if norm_mime.startswith(("image/", "audio/", "video/")):
        return ""
    if ext == ".pdf" or norm_mime == "application/pdf" or bytes(raw_bytes[:5]).startswith(b"%PDF-"):
        with contextlib.suppress(Exception):
            return extract_pdf_text(raw_bytes, max_chars=cap)
        return ""
    if ext not in _INDEXABLE_DOC_EXTS:
        return ""
    try:
        parsed = parse_office_bytes(raw_bytes, file_name=file_name, mime=norm_mime)
    except Exception:
        return ""
    chunks: list[str] = []
    if parsed.get("editableText") or parsed.get("previewText"):
        chunks.append(str(parsed.get("editableText") or parsed.get("previewText")))
    for sh in parsed.get("sheets") or []:
        if isinstance(sh, dict):
            if sh.get("name"):
                chunks.append(str(sh["name"]))
            for row in sh.get("rows") or []:
                if isinstance(row, list):
                    line = " ".join(str(c).strip() for c in row if str(c or "").strip())
                    if line:
                        chunks.append(line)
    for sld in parsed.get("slides") or []:
        if isinstance(sld, dict):
            chunks.extend(str(sld[k]) for k in ("title", "body") if sld.get(k))
    return _WS_RE.sub(" ", "\n".join(chunks)).strip()[:cap]


def _collect_voice_dict_texts(obj: dict[str, Any], out: list[str]) -> None:
    out.extend(str(obj[k]).strip() for k in ("title", "transcript", "summaryNote") if str(obj.get(k) or "").strip())
    out.extend(str(s["text"]).strip() for s in (obj.get("transcriptSegments") or []) if isinstance(s, dict) and str(s.get("text") or "").strip())
    tr = obj.get("translation")
    tr_txt = str(tr.get("text") or "").strip() if isinstance(tr, dict) else (tr.strip() if isinstance(tr, str) else "")
    if tr_txt:
        out.append(tr_txt)
    for list_key in ("annotations", "markers"):
        for item in obj.get(list_key) or []:
            if isinstance(item, dict):
                lbl = str(item.get("text") or item.get("label") or item.get("title") or "").strip()
                if lbl:
                    out.append(lbl)


def extract_note_voice_text(note: dict[str, Any]) -> str:
    content = note.get("content") if isinstance(note.get("content"), dict) else {}
    parts: list[str] = []
    if str(note.get("type") or "") == "voice":
        _collect_voice_dict_texts(content, parts)
    for clip in content.get("voiceClips") or []:
        if isinstance(clip, dict):
            _collect_voice_dict_texts(clip, parts)
    return _WS_RE.sub(" ", " ".join(parts)).strip()[:MAX_ATTACHMENT_TEXT_CHARS]


def extract_note_doc_refs(note: dict[str, Any]) -> list[dict[str, str]]:
    content = note.get("content") if isinstance(note.get("content"), dict) else {}
    refs: list[dict[str, str]] = []
    seen_aids: set[str] = set()
    for d in content.get("docAttachments") or []:
        if isinstance(d, dict):
            aid = str(d.get("assetId") or "").strip().lower()
            if aid and _ASSET_HEX64_RE.match(aid):
                seen_aids.add(aid)
            refs.append({
                "assetId": aid, "fileName": str(d.get("fileName") or "").strip(),
                "mime": str(d.get("mime") or "").strip(),
                "previewText": str(d.get("previewText") or "").strip()[:MAX_ATTACHMENT_TEXT_CHARS],
            })
    for aid in collect_note_asset_ids(note):
        if aid not in seen_aids:
            seen_aids.add(aid)
            refs.append({"assetId": aid, "fileName": "", "mime": "", "previewText": "", "probeOnly": "1"})
    return refs


def extract_note_pure_body_text(note: dict[str, Any], entry: dict[str, Any] | None = None) -> str:
    ntype = str(note.get("type") or "text").strip().lower()
    if ntype == "voice":
        return ""
    content = note.get("content") if isinstance(note.get("content"), dict) else {}
    if ntype == "text":
        from ..vault_codec import markdown_to_html

        sanitized = sanitize_text_note_embeds_and_body(content, markdown_to_html)
        html_str, md_str = str(sanitized.get("html") or ""), str(sanitized.get("markdown") or "")
        plain = _WS_RE.sub(" ", _MD_INLINE_ASSET_RE.sub(" ", _strip_html(html_str) or md_str.strip())).strip()
        parts: list[str] = [plain] if plain else []
        parts.extend(str(e["title"]) for e in (sanitized.get("embeds") or []) if isinstance(e, dict) and e.get("title"))
        for desc in attachment_block_registry.list_descriptors():
            if desc.kind not in ("doc", "voice"):
                parts.extend(str(p) for p in (desc.search_extractor(sanitized, html_str, md_str) or []) if p)
        return _WS_RE.sub(" ", " ".join(parts)).strip()[:4000]
    return str(entry.get("searchText") or "") if (entry is not None and "searchText" in entry) else note_type_registry.extract_search_and_excerpt(note)[0]


def _make_snippet(text: str, text_low: str, terms: list[str], fallback: str, pre: int = 24, post: int = 64) -> str:
    if not text:
        return fallback
    hits = [(text_low.find(t), len(t)) for t in terms if text_low.find(t) >= 0]
    if not hits:
        return text[:80] or fallback
    pos, mlen = min(hits, key=lambda x: x[0])
    start, end = max(0, pos - pre), min(len(text), pos + mlen + post)
    return f"{'…' if start > 0 else ''}{text[start:end].strip()}{'…' if end < len(text) else ''}"


class FtsSearchIndex:
    """Strictly `:memory:` SQLite FTS5 index with encrypted per-asset document text cache."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._fts5_supported: bool = True
        self._docs: dict[str, dict[str, Any]] = {}
        self._doc_cache: dict[str, str] = {}
        self._probe_skip_aids: set[str] = set()

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.clear()

    def _ensure_conn(self) -> sqlite3.Connection | None:
        if self._conn is not None or not self._fts5_supported:
            return self._conn
        conn = sqlite3.connect(":memory:", check_same_thread=False)
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE notes_fts USING fts5("
                "note_id UNINDEXED, title_tok, tags_tok, body_tok, ocr_tok, attach_tok, voice_tok, tokenize='unicode61')"
            )
            self._conn = conn
            return conn
        except sqlite3.OperationalError:
            conn.close()
            self._fts5_supported = False
            return None

    def clear(self) -> None:
        with self._lock:
            self._docs.clear()
            self._doc_cache.clear()
            self._probe_skip_aids.clear()
            if self._conn is not None:
                with contextlib.suppress(Exception):
                    self._conn.close()
                self._conn = None

    def load_doc_cache(self, data_dir: Path, dek: bytes | bytearray) -> None:
        with self._lock:
            self._doc_cache.clear()
            cpath = data_dir / DOC_TEXT_CACHE_FILENAME
            if not cpath.is_file():
                return
            with contextlib.suppress(VaultCorruptionError, OSError):
                loaded = decrypt_json(cpath.read_bytes(), dek, expected_kind=KIND_INDEX, file_id=DOC_TEXT_CACHE_FILE_ID)
                assets = loaded.get("assets") if isinstance(loaded, dict) else None
                if isinstance(assets, dict):
                    self._doc_cache = {
                        str(k).strip().lower(): v[:MAX_ATTACHMENT_TEXT_CHARS]
                        for k, v in assets.items()
                        if _ASSET_HEX64_RE.match(str(k).strip().lower()) and isinstance(v, str)
                    }

    def persist_doc_cache(self, data_dir: Path, dek: bytes | bytearray) -> None:
        with self._lock:
            blob = encrypt_json({"version": 1, "assets": self._doc_cache}, dek, kind=KIND_INDEX, file_id=DOC_TEXT_CACHE_FILE_ID)
            atomic_write_bytes(data_dir / DOC_TEXT_CACHE_FILENAME, blob)

    def _resolve_attachment_text(self, vault: Any, refs: list[dict[str, str]]) -> tuple[str, bool, bool]:
        chunks: list[str] = []
        cache_dirty, has_doc = False, False
        for ref in refs:
            aid = str(ref.get("assetId") or "").strip().lower()
            fname, mime, ptxt = str(ref.get("fileName") or "").strip(), str(ref.get("mime") or "").strip(), str(ref.get("previewText") or "").strip()
            has_doc = has_doc or not ref.get("probeOnly")
            if fname:
                chunks.append(fname)
            extracted = ""
            if aid and _ASSET_HEX64_RE.match(aid):
                if aid in self._doc_cache:
                    extracted = self._doc_cache[aid]
                    has_doc = has_doc or bool(extracted)
                elif aid not in self._probe_skip_aids and vault is not None and hasattr(vault, "get_asset_bytes"):
                    with contextlib.suppress(Exception):
                        raw_bytes, asset_mime = vault.get_asset_bytes(aid)
                        eff_mime = mime or asset_mime
                        norm_m, ext = normalize_doc_mime_and_ext(fname, eff_mime)
                        if ext == ".pdf" or norm_m == "application/pdf" or bytes(raw_bytes[:5]).startswith(b"%PDF-") or ext in _INDEXABLE_DOC_EXTS:
                            has_doc = True
                            extracted = extract_asset_document_text(raw_bytes, file_name=fname, mime=eff_mime)
                            self._doc_cache[aid], cache_dirty = extracted, True
                        else:
                            self._probe_skip_aids.add(aid)
            if not extracted and ptxt:
                extracted = ptxt[:MAX_ATTACHMENT_TEXT_CHARS]
            if extracted:
                chunks.append(extracted)
        return "\n".join(chunks).strip(), cache_dirty, has_doc

    def remove_note(self, note_id: str) -> None:
        nid = str(note_id or "")
        with self._lock:
            self._docs.pop(nid, None)
            if self._conn is not None:
                self._conn.execute("DELETE FROM notes_fts WHERE note_id = ?", (nid,))

    def upsert_note(self, entry: dict[str, Any], *, note: dict[str, Any] | None = None, vault: Any = None, persist_cache: bool = True) -> bool:
        nid = str(entry.get("id") or "")
        if not nid:
            return False
        with self._lock:
            if entry.get("trashed"):
                self.remove_note(nid)
                return False
            title = str(entry.get("title") or "")
            tags_str = " ".join(str(t).strip() for t in (entry.get("tags") or []) if str(t).strip())
            locked_eff = bool(entry.get("noteLocked", False)) and (vault is None or nid not in getattr(vault, "_unlocked_note_ids", ()))
            ntype = str((note or entry).get("type") or "text")
            if locked_eff:
                body_str = ocr_str = attach_str = voice_str = ""
                cache_dirty = has_doc = has_voice = False
            elif note is not None:
                ocr_str = str(entry.get("ocrText") or "")
                body_str, voice_str, refs = extract_note_pure_body_text(note, entry), extract_note_voice_text(note), extract_note_doc_refs(note)
                has_voice = ntype == "voice" or bool((note.get("content") or {}).get("voiceClips") if isinstance(note.get("content"), dict) else False)
                attach_str, cache_dirty, has_doc = self._resolve_attachment_text(vault, refs)
            else:
                ocr_str = str(entry.get("ocrText") or "")
                body_str = str(entry["bodyText"]) if "bodyText" in entry else ("" if ntype == "voice" else str(entry.get("searchText") or ""))
                voice_str = str(entry["voiceText"]) if "voiceText" in entry else (str(entry.get("searchText") or "") if ntype == "voice" else "")
                refs, has_voice = list(entry.get("docAssets") or []), ntype == "voice" or bool(voice_str) or bool(entry.get("hasVoice"))
                attach_str, cache_dirty, has_doc = self._resolve_attachment_text(vault, refs)
            self._docs[nid] = {
                "entry": entry, "locked": locked_eff, "title": title, "tags": tags_str, "body": body_str, "ocr": ocr_str, "attach": attach_str, "voice": voice_str,
                "tl": _norm_low(title), "gl": _norm_low(tags_str), "bl": _norm_low(body_str),
                "ol": _norm_low(ocr_str), "al": _norm_low(attach_str), "vl": _norm_low(voice_str),
                "hasAttachment": bool(has_doc or attach_str), "hasVoice": bool(has_voice or voice_str),
            }
            conn = self._ensure_conn()
            if conn is not None:
                conn.execute("DELETE FROM notes_fts WHERE note_id = ?", (nid,))
                conn.execute(
                    "INSERT INTO notes_fts VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (nid, tokenize_for_fts(title), tokenize_for_fts(tags_str), tokenize_for_fts(body_str),
                     tokenize_for_fts(ocr_str), tokenize_for_fts(attach_str), tokenize_for_fts(voice_str)),
                )
            if cache_dirty and persist_cache and vault is not None and getattr(vault, "_dek", None) is not None:
                self.persist_doc_cache(vault.data_dir, vault._dek)
            return cache_dirty

    def rebuild(self, vault: Any, entries: dict[str, dict[str, Any]]) -> None:
        with self._lock:
            self._docs.clear()
            if self._conn is not None:
                self._conn.execute("DELETE FROM notes_fts")
            dirty = False
            for nid, entry in entries.items():
                if entry.get("trashed"):
                    continue
                note_obj = None
                if "bodyText" not in entry and vault is not None and hasattr(vault, "get_note"):
                    with contextlib.suppress(Exception):
                        note_obj = vault.get_note(nid)
                dirty = self.upsert_note(entry, note=note_obj, vault=vault, persist_cache=False) or dirty
            if dirty and vault is not None and getattr(vault, "_dek", None) is not None:
                self.persist_doc_cache(vault.data_dir, vault._dek)

    def search(self, query: str, *, scope: str = "all", sorted_active: list[dict[str, Any]] | None = None, limit: int = 50) -> list[dict[str, Any]]:
        from ..vault_codec import public_summary

        sc = str(scope or "all").strip().lower()
        sc = sc if sc in VALID_SEARCH_SCOPES else "all"
        raw_q = (query or "").strip()
        with self._lock:
            if not raw_q:
                base_list = sorted_active if sorted_active is not None else [d["entry"] for d in self._docs.values()]
                out_empty: list[dict[str, Any]] = []
                for e in base_list:
                    rec = self._docs.get(e["id"]) or {}
                    is_lk = bool(rec.get("locked") or e.get("noteLocked"))
                    if (sc == "text" and e.get("type") != "text") or (sc == "voice" and (is_lk or not (e.get("type") == "voice" or rec.get("hasVoice")))):
                        continue
                    if (sc == "attachment" and (is_lk or not rec.get("hasAttachment"))) or (sc == "ocr" and (is_lk or not str(e.get("ocrText") or "").strip())):
                        continue
                    msrc = sc if sc in ("voice", "attachment", "ocr") else "content"
                    snip = "已加锁" if is_lk else (str(e.get("ocrText") or "")[:80] if sc == "ocr" and e.get("ocrText") else e.get("excerpt", ""))
                    out_empty.append(dict(public_summary(e), snippet=snip, matchSource=msrc))
                    if len(out_empty) >= min(20, max(1, int(limit))):
                        break
                return out_empty

            raw_terms = [t for t in raw_q.split() if t]
            has_hash_tag = any(rt.startswith("#") and len(rt) > 1 for rt in raw_terms)
            clean_terms = [t for t in (_norm_low(rt[1:] if rt.startswith("#") and len(rt) > 1 else rt) for rt in raw_terms) if t]
            if not clean_terms:
                return []

            cand_bm25: dict[str, float] = {}
            conn, clauses = self._ensure_conn(), [c for c in (_build_term_fts_clause(t) for t in clean_terms) if c]
            if conn is not None and len(clauses) == len(clean_terms):
                col_prefix = {"text": "{title_tok tags_tok body_tok} : ", "voice": "{voice_tok} : ", "attachment": "{attach_tok} : ", "ocr": "{ocr_tok} : "}.get(sc, "")
                fts_expr = f"{col_prefix}({' AND '.join(f'({c})' for c in clauses)})"
                with contextlib.suppress(sqlite3.OperationalError):
                    for nid, rk in conn.execute(
                        "SELECT note_id, bm25(notes_fts, 0.0, 10.0, 5.0, 2.0, 2.0, 3.0, 3.0) AS rk "
                        "FROM notes_fts WHERE notes_fts MATCH ? ORDER BY rk LIMIT 250", (fts_expr,),
                    ).fetchall():
                        cand_bm25[str(nid)] = float(-rk)

            def _score_cands(cids: list[str]) -> list[tuple[float, str, dict[str, Any]]]:
                res: list[tuple[float, str, dict[str, Any]]] = []
                for nid in cids:
                    rec = self._docs.get(nid)
                    if rec is None or (sc == "text" and rec["entry"].get("type") == "voice"):
                        continue
                    tl, gl, bl, ol, al, vl = rec["tl"], rec["gl"], rec["bl"], rec["ol"], rec["al"], rec["vl"]
                    hay = {"text": f"{tl}\n{gl}\n{bl}", "voice": vl, "attachment": al, "ocr": ol}.get(sc, f"{tl}\n{gl}\n{bl}\n{ol}\n{al}\n{vl}")
                    if not all(t in hay for t in clean_terms):
                        continue
                    score = cand_bm25.get(nid, 0.0)
                    for t in clean_terms:
                        if sc in ("all", "text"):
                            score += (10.0 if t in tl else 0.0) + (5.0 if t in gl else 0.0) + (2.0 if t in bl else 0.0)
                        score += (3.0 if sc in ("all", "attachment") and t in al else 0.0) + (3.0 if sc in ("all", "voice") and t in vl else 0.0)
                        score += 2.0 if sc in ("all", "ocr") and t in ol else 0.0
                    in_t, in_g, in_b = any(t in tl for t in clean_terms), any(t in gl for t in clean_terms), any(t in bl for t in clean_terms)
                    in_a, in_v = any(t in al for t in clean_terms), any(t in vl for t in clean_terms)
                    entry, exc = rec["entry"], rec["entry"].get("excerpt", "")
                    if sc == "attachment":
                        msrc, snip = "attachment", _make_snippet(rec["attach"], al, clean_terms, exc)
                    elif sc == "voice":
                        msrc, snip = "voice", _make_snippet(rec["voice"], vl, clean_terms, exc)
                    elif sc == "ocr":
                        msrc, snip = "ocr", _make_snippet(rec["ocr"], ol, clean_terms, exc, 20, 60)
                    elif has_hash_tag and in_g:
                        msrc, snip = "tag", exc
                    elif in_t:
                        msrc, snip = "title", (_make_snippet(rec["body"], bl, clean_terms, exc) if in_b else exc)
                    elif in_g:
                        msrc, snip = "tag", exc
                    elif sc == "text" or in_b:
                        msrc, snip = "content", _make_snippet(rec["body"], bl, clean_terms, exc)
                    elif in_a:
                        msrc, snip = "attachment", _make_snippet(rec["attach"], al, clean_terms, exc)
                    elif in_v:
                        msrc, snip = "voice", _make_snippet(rec["voice"], vl, clean_terms, exc)
                    else:
                        msrc, snip = "ocr", _make_snippet(rec["ocr"], ol, clean_terms, exc, 20, 60)
                    item = public_summary(entry)
                    item["snippet"], item["matchSource"] = ("已加锁" if rec.get("locked") else snip), msrc
                    res.append((score, str(item.get("updatedAt") or ""), item))
                return res

            scored = _score_cands(list(cand_bm25.keys())) if cand_bm25 else []
            if not scored:
                scored = _score_cands([k for k in self._docs.keys() if k not in cand_bm25])
            scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
            return [it for _, _, it in scored[: max(1, int(limit))]]
