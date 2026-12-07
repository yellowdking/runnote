"""Multimodal zero-text photo scene tagging (`搜图`) & TF-IDF semantic related notes (`相关推荐`) (`runnote/domains/semantic_vision.py`)."""

from __future__ import annotations

import colorsys
import contextlib
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

from ..crypto import KIND_INDEX, VaultCorruptionError, atomic_write_bytes, decrypt_json, encrypt_json
from .diag import _err, diag_logger

VISUAL_TAGS_CACHE_FILENAME = "visual_tags_cache.enc"
VISUAL_TAGS_CACHE_FILE_ID = "visual_tags_cache"
_ASSET_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
_WORD_OR_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+|[a-z0-9]{2,}")
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "have", "has",
    "not", "but", "you", "all", "can", "her", "his", "one", "our", "out", "into", "http", "https",
    "一个", "我们", "可以", "这个", "那个", "以及", "进行", "使用", "通过", "笔记", "未命名", "新建",
})

_VISION_ID_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("sky", ("蓝天", "天空", "风景", "blue", "sky", "landscape")),
    ("cloud", ("蓝天", "云朵", "天空", "sky", "cloud")),
    ("ocean", ("海洋", "大海", "海边", "风景", "blue", "ocean", "sea")),
    ("water", ("水面", "湖泊", "海洋", "water", "ocean")),
    ("beach", ("海滩", "海洋", "风景", "beach", "ocean")),
    ("plant", ("绿植", "植物", "自然", "green", "plant", "foliage")),
    ("foliage", ("绿植", "树叶", "自然", "green", "foliage", "plant")),
    ("tree", ("树木", "树林", "绿植", "自然", "green", "tree", "nature")),
    ("grass", ("草地", "绿植", "自然", "green", "grass", "nature")),
    ("document", ("文档", "单据", "票据", "document", "receipt")),
    ("diagram", ("白板", "草图", "示意图", "架构图", "diagram", "sketch", "whiteboard")),
    ("chart", ("图表", "表格", "示意图", "chart", "table", "diagram")),
    ("screenshot", ("屏幕", "截图", "界面", "screen", "screenshot")),
    ("night", ("夜景", "夜晚", "灯光", "night", "light")),
    ("sunset", ("日落", "晚霞", "暖色", "sunset", "warm")),
    ("person", ("人物", "人像", "portrait", "person")),
)


def _macos_vision_classify_tags(image_bytes: bytes) -> list[str]:
    if sys.platform != "darwin":
        return []
    from .offline_ai import _find_macos_vision_helper

    helper = _find_macos_vision_helper()
    if helper is None:
        return []
    fd, tmp_str = tempfile.mkstemp(prefix=f"RunNote_vcls_{os.getpid()}_", suffix=".png")
    tmp_path = Path(tmp_str)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(image_bytes)
        proc = subprocess.run(
            [str(helper), "--classify", str(tmp_path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15.0,
        )
        if proc.returncode != 0:
            return []
        parsed = json.loads((proc.stdout or "{}").strip() or "{}")
        out: list[str] = []
        for raw_lbl in parsed.get("labels") or []:
            low = str(raw_lbl or "").lower()
            for key, mapped in _VISION_ID_MAP:
                if key in low:
                    out.extend(mapped)
        return out
    except Exception:
        return []
    finally:
        with contextlib.suppress(OSError):
            if tmp_path.is_file():
                tmp_path.write_bytes(b"\x00" * min(len(image_bytes), 32768))
            tmp_path.unlink(missing_ok=True)


def analyze_image_visual_tags(image_bytes: bytes) -> list[str]:
    """Extract bilingual Chinese + English visual scene tags from raster image bytes."""
    if not isinstance(image_bytes, (bytes, bytearray, memoryview)) or len(image_bytes) < 16:
        return []
    raw_bytes = bytes(image_bytes)
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(raw_bytes)) as im:
            orig_w, orig_h = im.size
            if orig_w < 4 or orig_h < 4:
                return []
            ar = orig_w / max(1.0, float(orig_h))
            thumb = im.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
            rgb_bytes = thumb.tobytes()
    except Exception:
        return []

    n_px = 64 * 64
    lum = [0.0] * n_px
    hue = [0.0] * n_px
    sat = [0.0] * n_px
    val = [0.0] * n_px

    blue_cnt = green_cnt = warm_cnt = red_seal_cnt = 0
    top_blue = bot_blue = bot_green = center_skin = 0
    dark_cnt = bright_cnt = paper_cnt = 0

    for idx in range(n_px):
        off = idx * 3
        r, g, b = rgb_bytes[off] / 255.0, rgb_bytes[off + 1] / 255.0, rgb_bytes[off + 2] / 255.0
        y_coord, x_coord = divmod(idx, 64)
        lv = 0.299 * r + 0.587 * g + 0.114 * b
        h_u, s_u, v_u = colorsys.rgb_to_hsv(r, g, b)
        h_deg = h_u * 360.0
        lum[idx], hue[idx], sat[idx], val[idx] = lv, h_deg, s_u, v_u

        if lv < 0.23:
            dark_cnt += 1
        elif lv > 0.80:
            bright_cnt += 1
        if lv > 0.80 and s_u < 0.15:
            paper_cnt += 1

        if s_u >= 0.20 and v_u >= 0.22:
            if 182.0 <= h_deg <= 258.0:
                blue_cnt += 1
                if y_coord < 32:
                    top_blue += 1
                else:
                    bot_blue += 1
            elif 70.0 <= h_deg <= 168.0:
                green_cnt += 1
                if y_coord >= 28:
                    bot_green += 1
            elif (h_deg <= 48.0 or h_deg >= 340.0) and s_u >= 0.28 and v_u >= 0.32:
                warm_cnt += 1

        if (h_deg <= 18.0 or h_deg >= 342.0) and s_u >= 0.42 and v_u >= 0.25 and r > g * 1.35 and r > b * 1.35:
            red_seal_cnt += 1

        if 16 <= x_coord < 48 and 12 <= y_coord < 52:
            if 8.0 <= h_deg <= 38.0 and 0.18 <= s_u <= 0.62 and v_u >= 0.35 and r > g > b:
                center_skin += 1

    mean_lum = sum(lum) / n_px
    std_lum = math.sqrt(sum((v - mean_lum) ** 2 for v in lum) / n_px)
    mean_sat = sum(sat) / n_px
    dark_f = dark_cnt / n_px
    paper_f = paper_cnt / n_px
    blue_f = blue_cnt / n_px
    green_f = green_cnt / n_px
    warm_f = warm_cnt / n_px
    red_f = red_seal_cnt / n_px
    skin_f = center_skin / float(32 * 40)

    edge_cnt = axis_edge_cnt = bright_on_dark_cnt = 0
    row_gy = [0.0] * 63
    col_gx = [0.0] * 63
    for y in range(63):
        r_off = y * 64
        for x in range(63):
            p = r_off + x
            gx = abs(lum[p + 1] - lum[p])
            gy = abs(lum[p + 64] - lum[p])
            row_gy[y] += gy
            col_gx[x] += gx
            mag = gx + gy
            if mag > 0.14:
                edge_cnt += 1
                if gx > 2.1 * gy or gy > 2.1 * gx:
                    axis_edge_cnt += 1
                if max(lum[p], lum[p + 1], lum[p + 64]) > 0.42:
                    bright_on_dark_cnt += 1

    edge_f = edge_cnt / float(63 * 63)
    axis_ratio = axis_edge_cnt / max(1, edge_cnt)
    grid_lines = sum(1 for v in row_gy if (v / 63.0) > 0.075) + sum(1 for v in col_gx if (v / 63.0) > 0.075)

    tags: list[str] = list(_macos_vision_classify_tags(raw_bytes))

    if blue_f >= 0.20:
        tags.extend(["蓝天", "海洋", "天空", "大海", "风景", "蓝色", "blue", "sky", "ocean", "landscape"])
        if top_blue > bot_blue * 1.15 and bot_green / (n_px * 0.5) >= 0.12:
            tags.extend(["户外", "自然", "草地", "outdoor", "nature"])
    if green_f >= 0.18:
        tags.extend(["绿植", "草地", "自然", "植物", "树林", "风景", "绿色", "green", "plant", "foliage", "grass", "nature"])
    if dark_f >= 0.52 and bright_on_dark_cnt >= 14 and warm_f < 0.22:
        tags.extend(["深色", "代码", "屏幕", "终端", "截图", "界面", "dark", "screen", "code", "terminal", "screenshot"])
    if dark_f >= 0.45 and (warm_f >= 0.05 or (bright_cnt >= 18 and mean_sat >= 0.22 and blue_f < 0.25)):
        tags.extend(["夜景", "灯光", "暖色", "夜晚", "night", "warm", "light"])
    elif warm_f >= 0.24 and dark_f < 0.52 and paper_f < 0.45:
        tags.extend(["日落", "晚霞", "暖色", "风景", "sunset", "warm", "golden"])

    if paper_f >= 0.42 and 0.004 <= red_f <= 0.35:
        tags.extend(["红章", "印章", "合同", "公章", "单据", "文档", "红色", "stamp", "seal", "red", "contract", "document"])
    if paper_f >= 0.40 and (grid_lines >= 4 or (axis_ratio >= 0.56 and edge_f >= 0.032)):
        tags.extend(["表格", "单据", "文档", "票据", "清单", "table", "receipt", "document", "grid"])
    if paper_f >= 0.48 and 0.005 <= edge_f <= 0.30 and mean_sat < 0.28:
        tags.extend(["白板", "手绘", "草图", "示意图", "架构图", "流程图", "whiteboard", "sketch", "diagram", "drawing"])
    if skin_f >= 0.20 and paper_f < 0.60 and red_f < 0.08:
        tags.extend(["人像", "人物", "自拍", "portrait", "person"])

    if ar >= 1.55:
        tags.extend(["横图", "宽屏", "wide"])
    elif ar <= 0.62:
        tags.extend(["竖图", "长图", "tall"])
    if std_lum >= 0.26 and not tags:
        tags.extend(["高对比", "contrast"])

    deduped: list[str] = []
    seen: set[str] = set()
    for t in tags:
        clean = t.strip()
        if clean and clean not in seen:
            seen.add(clean)
            deduped.append(clean)
    return deduped


def load_visual_tags_cache(data_dir: Path, dek: bytes | bytearray) -> dict[str, str]:
    """Load encrypted `visual_tags_cache.enc` (`KIND_INDEX`, `file_id='visual_tags_cache'`)."""
    cpath = data_dir / VISUAL_TAGS_CACHE_FILENAME
    if not cpath.is_file():
        return {}
    with contextlib.suppress(VaultCorruptionError, OSError):
        loaded = decrypt_json(cpath.read_bytes(), dek, expected_kind=KIND_INDEX, file_id=VISUAL_TAGS_CACHE_FILE_ID)
        assets = loaded.get("assets") if isinstance(loaded, dict) else None
        if isinstance(assets, dict):
            return {
                str(k).strip().lower(): str(v)[:1000]
                for k, v in assets.items()
                if _ASSET_HEX64_RE.match(str(k).strip().lower()) and isinstance(v, str)
            }
    return {}


def persist_visual_tags_cache(data_dir: Path, dek: bytes | bytearray, cache_map: dict[str, str]) -> None:
    """Persist `visual_tags_cache.enc` encrypted under vault DEK with `KIND_INDEX`."""
    blob = encrypt_json(
        {"version": 1, "assets": cache_map},
        dek,
        kind=KIND_INDEX,
        file_id=VISUAL_TAGS_CACHE_FILE_ID,
    )
    atomic_write_bytes(data_dir / VISUAL_TAGS_CACHE_FILENAME, blob)


_RASTER_IMAGE_MIMES = ("image/png", "image/jpeg", "image/jpg", "image/webp", "image/bmp", "image/gif")


def resolve_visual_tags_for_refs(
    vault: Any, refs: list[dict[str, str]], visual_cache: dict[str, str], visual_skip_aids: set[str]
) -> tuple[str, bool, bool]:
    vis_chunks: list[str] = []
    vis_dirty = has_vis = False
    for ref in refs:
        aid = str(ref.get("assetId") or "").strip().lower()
        if not (aid and _ASSET_HEX64_RE.match(aid)):
            continue
        if aid in visual_cache:
            if vtag := visual_cache[aid]:
                vis_chunks.append(vtag)
                has_vis = True
        elif aid not in visual_skip_aids and vault is not None and hasattr(vault, "get_asset_bytes"):
            with contextlib.suppress(Exception):
                raw_bytes, asset_mime = vault.get_asset_bytes(aid)
                eff_mime = (str(ref.get("mime") or "") or asset_mime or "").lower()
                if eff_mime.startswith(_RASTER_IMAGE_MIMES) or raw_bytes[:8] == b"\x89PNG\r\n\x1a\n" or raw_bytes[:2] == b"\xff\xd8":
                    vtags = " ".join(analyze_image_visual_tags(raw_bytes))
                    visual_cache[aid], vis_dirty = vtags, True
                    if vtags:
                        vis_chunks.append(vtags)
                        has_vis = True
                else:
                    visual_skip_aids.add(aid)
    return " ".join(vis_chunks).strip(), vis_dirty, has_vis


def _extract_weighted_terms(text: str, weight: float, bag: dict[str, float]) -> None:
    if not text or weight <= 0.0:
        return
    low = text.lower()
    for m in _WORD_OR_CJK_RE.finditer(low):
        tok = m.group(0)
        if tok in _STOPWORDS:
            continue
        if "\u3400" <= tok[0] <= "\u9fff":
            if len(tok) == 1:
                bag[tok] = bag.get(tok, 0.0) + weight * 0.5
            else:
                for i in range(len(tok) - 1):
                    bg = tok[i : i + 2]
                    if bg not in _STOPWORDS:
                        bag[bg] = bag.get(bg, 0.0) + weight
        elif len(tok) >= 2:
            bag[tok] = bag.get(tok, 0.0) + weight


def _collect_excluded_linked_ids(vault: Any, src_note: dict[str, Any]) -> set[str]:
    from .links_api import extract_note_wikilinks, normalize_node_links

    excluded: set[str] = {str(src_note.get("id") or "")}
    title_to_id = {
        str(e.get("title") or "").strip().casefold(): nid
        for nid, e in vault._index.items()
        if not e.get("trashed") and str(e.get("title") or "").strip()
    }
    for ref in extract_note_wikilinks(src_note):
        if ref.get("noteId") and ref["noteId"] in vault._index:
            excluded.add(ref["noteId"])
        elif ref.get("noteTitle"):
            if matched := title_to_id.get(ref["noteTitle"].strip().casefold()):
                excluded.add(matched)

    content = src_note.get("content") if isinstance(src_note.get("content"), dict) else {}
    for mounts in normalize_node_links(content.get("nodeLinks")).values():
        for m in mounts:
            if m.get("noteId"):
                excluded.add(str(m["noteId"]))
    for emb in content.get("embeds") or []:
        if isinstance(emb, dict) and emb.get("sourceNoteId"):
            excluded.add(str(emb["sourceNoteId"]))
    return excluded


class SemanticVisionApiMixin:
    """Pywebview API endpoints for semantic related notes (`相关推荐`) & visual concept inspection."""

    _vault: Any
    _lock: threading.RLock

    def get_related_notes(self, note_id: str, limit: int = 4) -> dict[str, Any]:
        """Compute TF-IDF + character-bigram + tag + visual-concept cosine similarity across unlocked notes."""
        from ..vault_codec import public_summary

        nid = str(note_id or "").strip()
        cap = max(1, min(12, int(limit or 4)))
        t0 = time.monotonic()

        with self._lock:
            if not self._vault.is_unlocked:
                return _err("请先解锁", code="VAULT_LOCKED")
            if not nid or not self._vault.has_note(nid):
                return _err("找不到该笔记", code="NOT_FOUND")
            if self._vault.is_note_locked_effective(nid):
                return {"ok": True, "related": []}

            try:
                src_note = self._vault.get_note(nid)
            except Exception as exc:
                return self._map_exception(exc)

            excluded_ids = _collect_excluded_linked_ids(self._vault, src_note)
            fts_docs = self._vault._fts.snapshot_unlocked_docs()

            vectors: dict[str, dict[str, float]] = {}
            df_counts: Counter[str] = Counter()

            for cand_id, entry in self._vault._index.items():
                if entry.get("trashed") or self._vault.is_note_locked_effective(cand_id):
                    continue
                bag: dict[str, float] = {}
                _extract_weighted_terms(str(entry.get("title") or ""), 3.0, bag)
                for tag in entry.get("tags") or []:
                    _extract_weighted_terms(str(tag), 4.0, bag)
                doc_rec = fts_docs.get(cand_id) or {}
                _extract_weighted_terms(str(doc_rec.get("body") or entry.get("searchText") or ""), 1.2, bag)
                _extract_weighted_terms(str(doc_rec.get("ocr") or entry.get("ocrText") or ""), 1.1, bag)
                _extract_weighted_terms(str(doc_rec.get("voice") or ""), 1.1, bag)
                _extract_weighted_terms(str(doc_rec.get("attach") or ""), 1.0, bag)
                _extract_weighted_terms(str(doc_rec.get("visual") or ""), 2.2, bag)
                if bag:
                    vectors[cand_id] = bag
                    for term in bag:
                        df_counts[term] += 1

            src_bag = vectors.get(nid)
            if not src_bag:
                return {"ok": True, "related": []}

            n_docs = max(1, len(vectors))
            idf = {term: math.log((1.0 + n_docs) / (1.0 + df)) + 1.0 for term, df in df_counts.items()}

            def _tfidf_norm(bag: dict[str, float]) -> tuple[dict[str, float], float]:
                weighted = {t: (1.0 + math.log(tf)) * idf.get(t, 1.0) for t, tf in bag.items() if tf > 0}
                norm = math.sqrt(sum(v * v for v in weighted.values()))
                return weighted, norm

            src_vec, src_norm = _tfidf_norm(src_bag)
            if src_norm <= 1e-9:
                return {"ok": True, "related": []}

            scored: list[tuple[float, str, dict[str, Any]]] = []
            for cand_id, cand_bag in vectors.items():
                if cand_id in excluded_ids:
                    continue
                cand_vec, cand_norm = _tfidf_norm(cand_bag)
                if cand_norm <= 1e-9:
                    continue
                dot = sum(w * cand_vec[t] for t, w in src_vec.items() if t in cand_vec)
                if dot <= 0.0:
                    continue
                sim = dot / (src_norm * cand_norm)
                if sim < 0.055:
                    continue
                entry = self._vault._index.get(cand_id)
                if not entry:
                    continue
                summary = public_summary(entry)
                summary["score"] = round(sim, 4)
                scored.append((sim, str(summary.get("updatedAt") or ""), summary))

        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        related = [item for _, _, item in scored[:cap]]
        diag_logger.record(
            "NOTE",
            "NOTE-RELATED_OK",
            "get_related_notes",
            ok=True,
            duration_ms=(time.monotonic() - t0) * 1000.0,
            detail=f"count={len(related)}",
        )
        return {"ok": True, "related": related}
