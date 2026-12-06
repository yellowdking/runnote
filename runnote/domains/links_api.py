"""Bi-directional Wiki-Links, Backlinks, Diagram Node Mounts & Knowledge Graph (`runnote/domains/links_api.py`)."""

from __future__ import annotations

import html as html_lib
import re
import threading
from typing import Any

from ..vault_codec import SAFE_ID_RE, TAG_RE, VALID_NOTE_TYPES, WS_RE
from .diag import _err, diag_logger
from .note_lock_api import build_locked_note_payload

TYPE_PREFIX_LABELS: dict[str, str] = {"text": "图文", "sketch": "涂鸦", "mindmap": "导图", "topology": "拓扑", "voice": "语音"}
PRE_OR_CODE_HTML_RE = re.compile(r"<(?:pre|code)\b[^>]*>.*?</(?:pre|code)>", re.IGNORECASE | re.DOTALL)
WIKILINK_ANCHOR_RE = re.compile(r"<a\b(?P<attrs>[^>]*?(?:\brn-wikilink\b|\bdata-note-(?:id|title)\s*=)[^>]*?)>(?P<body>.*?)</a>", re.I | re.S)
RAW_WIKILINK_RE = re.compile(r"\[\[([^\[\]\r\n]+?)\]\]")
INLINE_CODE_MD_RE = re.compile(r"`[^`\r\n]+`")


def _plain_text(markup: str) -> str:
    return WS_RE.sub(" ", html_lib.unescape(TAG_RE.sub(" ", markup or ""))).strip()


def _parse_wikilink_token(raw_token: str) -> tuple[str, str]:
    s = (raw_token or "").strip()
    if s.startswith("[[") and s.endswith("]]"):
        s = s[2:-2].strip()
    if not s:
        return "", ""
    if "|" in s:
        cid, ctitle = (p.strip() for p in s.split("|", 1))
        if SAFE_ID_RE.match(cid) and ctitle:
            return cid, ctitle
    return "", s


def _snippet_around(full_text: str, needle: str, radius: int = 28) -> str:
    txt = WS_RE.sub(" ", full_text or "").strip()
    if not txt:
        return ""
    pos = txt.find(needle) if needle else -1
    if pos < 0:
        return txt[:64]
    lo, hi = max(0, pos - radius), min(len(txt), pos + len(needle) + radius)
    return f"{'…' if lo > 0 else ''}{txt[lo:hi].strip()}{'…' if hi < len(txt) else ''}"


def normalize_node_links(raw_node_links: Any) -> dict[str, list[dict[str, str]]]:
    """Normalize `content['nodeLinks']` -> `{nodeId: [{'noteId': ..., 'noteTitle': ...}, ...]}`."""
    if not isinstance(raw_node_links, dict):
        return {}
    out: dict[str, list[dict[str, str]]] = {}
    for raw_nid, raw_list in raw_node_links.items():
        node_id = str(raw_nid or "").strip()
        if not node_id or len(node_id) > 128 or not isinstance(raw_list, list):
            continue
        clean_items: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            tid = str(item.get("noteId") or "").strip()
            if not tid or not SAFE_ID_RE.match(tid) or tid in seen:
                continue
            seen.add(tid)
            ttitle = str(item.get("noteTitle") or "未命名笔记").strip() or "未命名笔记"
            clean_items.append({"noteId": tid, "noteTitle": ttitle[:120]})
        if clean_items:
            out[node_id] = clean_items
    return out


def extract_diagram_nodes_map(note: dict[str, Any]) -> dict[str, str]:
    """Return `{nodeId: humanReadableNodeLabel}` for topology, mindmap, or sketch notes."""
    content = note.get("content") if isinstance(note.get("content"), dict) else {}
    ntype = str(note.get("type") or "text").strip().lower()
    mapping: dict[str, str] = {}

    if ntype == "topology":
        for n in content.get("nodes") or []:
            if isinstance(n, dict) and n.get("id"):
                nid = str(n["id"]).strip()
                mapping[nid] = str(n.get("name") or n.get("ip") or n.get("role") or nid).strip() or "设备"
        for g in content.get("groups") or []:
            if isinstance(g, dict) and g.get("id"):
                gid = str(g["id"]).strip()
                mapping.setdefault(gid, str(g.get("title") or g.get("subnet") or gid).strip() or "分组")
    elif ntype == "mindmap":
        raw_nodes = content.get("nodes")
        if isinstance(raw_nodes, dict):
            for k, v in raw_nodes.items():
                if isinstance(v, dict) and str(v.get("id") or k).strip():
                    nid = str(v.get("id") or k).strip()
                    mapping[nid] = str(v.get("text") or v.get("title") or nid).strip() or "节点"
        elif isinstance(raw_nodes, list):
            for v in raw_nodes:
                if isinstance(v, dict) and v.get("id"):
                    nid = str(v["id"]).strip()
                    mapping[nid] = str(v.get("text") or v.get("title") or nid).strip() or "节点"
        if isinstance(content.get("root"), dict):
            stack = [content["root"]]
            while stack:
                cur = stack.pop()
                if not isinstance(cur, dict):
                    continue
                cid = str(cur.get("id") or "").strip()
                if cid and cid not in mapping:
                    mapping[cid] = str(cur.get("text") or cur.get("title") or cid).strip() or "节点"
                stack.extend(ch for ch in (cur.get("children") or []) if isinstance(ch, dict))
    elif ntype == "sketch":
        for sh in content.get("shapes") or []:
            if isinstance(sh, dict) and sh.get("id"):
                sid = str(sh["id"]).strip()
                mapping[sid] = str(sh.get("text") or sh.get("kind") or sid).strip()
    return mapping


def extract_note_wikilinks(note: dict[str, Any]) -> list[dict[str, str]]:
    """Extract wiki-links `{'noteId', 'noteTitle', 'snippet'}` from a note's HTML and Markdown."""
    if not isinstance(note, dict) or note.get("trashed"):
        return []
    content = note.get("content") if isinstance(note.get("content"), dict) else {}
    html_str = str(content.get("html") or content.get("bodyHtml") or "")
    md_str = str(content.get("markdown") or content.get("body") or "")
    refs: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add_ref(nid: str, ntitle: str, snippet: str) -> None:
        clean_id = nid.strip() if (nid and SAFE_ID_RE.match(nid.strip())) else ""
        clean_title = WS_RE.sub(" ", ntitle or "").strip()
        key = (clean_id, clean_title.casefold())
        if (clean_id or clean_title) and key not in seen:
            seen.add(key)
            refs.append({"noteId": clean_id, "noteTitle": clean_title, "snippet": snippet[:96]})

    if html_str:
        masked_html = PRE_OR_CODE_HTML_RE.sub(" ", html_str)
        full_plain = _plain_text(masked_html)
        for m in WIKILINK_ANCHOR_RE.finditer(masked_html):
            attrs, body = m.group("attrs"), m.group("body")
            id_m = re.search(r'\bdata-note-id\s*=\s*["\']([^"\']*)["\']', attrs, re.I)
            title_m = re.search(r'\bdata-note-title\s*=\s*["\']([^"\']*)["\']', attrs, re.I)
            nid = html_lib.unescape(id_m.group(1)).strip() if id_m else ""
            ntitle = html_lib.unescape(title_m.group(1)).strip() if title_m else ""
            if not ntitle:
                _, ntitle = _parse_wikilink_token(_plain_text(body))
            _add_ref(nid, ntitle, _snippet_around(full_plain, f"[[{ntitle}]]" if ntitle else _plain_text(body)))

        rem_plain = _plain_text(WIKILINK_ANCHOR_RE.sub(" ", masked_html))
        for m_raw in RAW_WIKILINK_RE.finditer(rem_plain):
            nid, ntitle = _parse_wikilink_token(m_raw.group(1))
            _add_ref(nid, ntitle, _snippet_around(rem_plain, m_raw.group(0)))

    if md_str:
        in_fence = False
        for raw_ln in md_str.replace("\r\n", "\n").split("\n"):
            if raw_ln.strip().startswith("```"):
                in_fence = not in_fence
            elif not in_fence:
                clean_ln = INLINE_CODE_MD_RE.sub(" ", raw_ln)
                for m_md in RAW_WIKILINK_RE.finditer(clean_ln):
                    nid, ntitle = _parse_wikilink_token(m_md.group(1))
                    _add_ref(nid, ntitle, _snippet_around(clean_ln, m_md.group(0)))
    return refs


def _resolve_target_note(note_id: str, note_title: str, by_id: dict[str, dict[str, Any]], by_title_lc: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    return by_id[note_id] if (note_id and note_id in by_id) else (by_title_lc.get(note_title.strip().casefold()) if note_title else None)


class LinksApiMixin:
    """JS bridge endpoints for Bi-directional Wiki-Links, Backlinks, Node Mounts & Knowledge Graph."""

    _vault: Any
    _lock: threading.RLock

    def _load_active_notes_lookup(self) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        notes: list[dict[str, Any]] = []
        by_id: dict[str, dict[str, Any]] = {}
        by_title_lc: dict[str, dict[str, Any]] = {}
        for sm in self._vault.list_notes({"trashed": False}):
            nid = str(sm.get("id") or "")
            if not nid:
                continue
            try:
                full_note = self._vault.get_note(nid)
            except Exception:
                continue
            if full_note.get("trashed"):
                continue
            notes.append(full_note)
            by_id[nid] = full_note
            t_key = str(full_note.get("title") or "").strip().casefold()
            if t_key and t_key not in by_title_lc:
                by_title_lc[t_key] = full_note
        return notes, by_id, by_title_lc

    @staticmethod
    def _format_node_mount_snippet(src_type: str, node_id: str, node_label: str) -> str:
        prefix = TYPE_PREFIX_LABELS.get(src_type, "节点")
        return prefix if (node_id == "_note" or not node_label) else f"{prefix} · {node_label}"

    def links_get_note_relations(self, note_id: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            self._vault._require_unlocked()
            cur_id = str(note_id or "").strip()
            cur_note = self._vault.get_note(cur_id)
            cur_locked = self._vault.is_note_locked_effective(cur_id)
            cur_title = str(cur_note.get("title") or "").strip()
            active_notes, by_id, by_title_lc = self._load_active_notes_lookup()
            cur_content = {} if cur_locked else (cur_note.get("content") if isinstance(cur_note.get("content"), dict) else {})
            cur_nodes_map = {} if cur_locked else extract_diagram_nodes_map(cur_note)

            hydrated_node_links: dict[str, list[dict[str, str]]] = {}
            for m_nid, m_items in normalize_node_links(cur_content.get("nodeLinks")).items():
                refreshed = [
                    {"noteId": e["noteId"], "noteTitle": str(by_id[e["noteId"]].get("title") or e["noteTitle"])} if e["noteId"] in by_id else e
                    for e in m_items if e["noteId"] in by_id or not self._vault.has_note(e["noteId"])
                ]
                if refreshed:
                    hydrated_node_links[m_nid] = refreshed

            outgoing: list[dict[str, Any]] = []
            seen_out: set[str] = set()

            def _push_out(target: dict[str, Any] | None, kind: str, via_nid: str = "", via_lbl: str = "") -> None:
                if target is not None and target["id"] != cur_id and target["id"] not in seen_out:
                    seen_out.add(target["id"])
                    outgoing.append({"noteId": target["id"], "title": str(target.get("title") or "未命名笔记"), "type": str(target.get("type") or "text"), "kind": kind, "viaNodeId": via_nid, "viaNodeLabel": via_lbl})

            if not cur_locked:
                for wref in extract_note_wikilinks(cur_note):
                    _push_out(_resolve_target_note(wref["noteId"], wref["noteTitle"], by_id, by_title_lc), "wikilink")
                for emb in cur_content.get("embeds") or []:
                    if isinstance(emb, dict):
                        _push_out(by_id.get(str(emb.get("sourceNoteId") or "").strip()), "embed")
                for m_nid, m_items in hydrated_node_links.items():
                    v_lbl = "" if m_nid == "_note" else (cur_nodes_map.get(m_nid) or m_nid)
                    for entry in m_items:
                        _push_out(by_id.get(entry["noteId"]), "node_mount", via_nid=m_nid, via_lbl=v_lbl)

            backlinks: list[dict[str, Any]] = []
            seen_back: set[tuple[str, str, str]] = set()

            def _push_back(src_note: dict[str, Any], kind: str, snippet: str, via_nid: str = "", via_lbl: str = "") -> None:
                sid = src_note["id"]
                if sid != cur_id and (sid, kind, via_nid) not in seen_back:
                    seen_back.add((sid, kind, via_nid))
                    lk = self._vault.is_note_locked_effective(sid)
                    eff_snip = "已加锁" if lk else snippet
                    backlinks.append({"sourceNoteId": sid, "sourceTitle": str(src_note.get("title") or "未命名笔记"), "sourceType": str(src_note.get("type") or "text"), "kind": kind, "contextSnippet": eff_snip, "snippet": eff_snip, "viaNodeId": "" if lk else via_nid, "viaNodeLabel": "" if lk else via_lbl})

            for other in active_notes:
                if other["id"] == cur_id:
                    continue
                o_type = str(other.get("type") or "text")
                o_content = other.get("content") if isinstance(other.get("content"), dict) else {}
                o_mounts = normalize_node_links(o_content.get("nodeLinks"))
                if o_mounts:
                    o_nodes_map = extract_diagram_nodes_map(other)
                    for m_nid, m_items in o_mounts.items():
                        for entry in m_items:
                            if entry["noteId"] == cur_id:
                                v_lbl = "" if m_nid == "_note" else (o_nodes_map.get(m_nid) or m_nid)
                                _push_back(other, "node_mount", self._format_node_mount_snippet(o_type, m_nid, v_lbl), via_nid=m_nid, via_lbl=v_lbl)

                for wref in extract_note_wikilinks(other):
                    resolved = _resolve_target_note(wref["noteId"], wref["noteTitle"], by_id, by_title_lc)
                    if (resolved is not None and resolved["id"] == cur_id) or (
                        not wref["noteId"] and cur_title and wref["noteTitle"].casefold() == cur_title.casefold()
                    ):
                        _push_back(other, "wikilink", wref["snippet"] or str(other.get("title") or ""))

                for emb in o_content.get("embeds") or []:
                    if isinstance(emb, dict) and str(emb.get("sourceNoteId") or "").strip() == cur_id:
                        _push_back(other, "embed", "关联图示")

            return {"ok": True, "noteId": cur_id, "outgoing": outgoing, "backlinks": backlinks, "nodeLinks": hydrated_node_links}

        return self._safe_call(_run)

    def links_mount_node_note(self, diagram_note_id: str, node_id: str, target_note_id: str = "", create_title: str = "", create_type: str = "text") -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            self._vault._require_unlocked()
            diag_id, clean_node_id = str(diagram_note_id or "").strip(), str(node_id or "").strip()
            if not diag_id or not clean_node_id:
                raise ValueError("缺少节点标识")
            if self._vault.is_note_locked_effective(diag_id):
                return _err("请先解锁该笔记", code="NOTE_LOCKED")
            diag_note = self._vault.get_note(diag_id)
            if diag_note.get("trashed"):
                raise ValueError("无法修改回收站中的笔记")
            tid, ctitle, created = str(target_note_id or "").strip(), str(create_title or "").strip(), False
            if tid:
                target_note = self._vault.get_note(tid)
                if target_note.get("trashed"):
                    raise ValueError("目标笔记在回收站中")
            elif ctitle:
                ctype = str(create_type or "text").strip().lower()
                nbs = self._vault.get_config().get("notebooks") or []
                target_note, _ = self._vault.create_note({"type": ctype if ctype in VALID_NOTE_TYPES else "text", "title": ctitle, "notebookId": diag_note.get("notebookId") or (nbs[0]["id"] if nbs else None)})
                created = True
            else:
                raise ValueError("请指定关联笔记或新建标题")
            if target_note["id"] == diag_id:
                raise ValueError("不能关联自身")
            content = diag_note.setdefault("content", {})
            if not isinstance(content, dict):
                content = diag_note["content"] = {}
            node_links = normalize_node_links(content.get("nodeLinks"))
            bucket = node_links.setdefault(clean_node_id, [])
            existing = next((x for x in bucket if x["noteId"] == target_note["id"]), None)
            t_label = str(target_note.get("title") or "未命名笔记")
            if existing is not None:
                existing["noteTitle"] = t_label
            else:
                bucket.append({"noteId": target_note["id"], "noteTitle": t_label})
            content["nodeLinks"] = node_links
            updated_at, summary, sync_meta = self._vault.save_note_full(diag_note)
            self._schedule_autopush_if_needed(summary["id"], summary)
            diag_logger.record("NOTE", "LINK-MOUNT", "links_mount_node_note", ok=True, detail=f"created={created}")
            return {"ok": True, "diagramNoteId": diag_id, "nodeId": clean_node_id, "targetNote": target_note, "created": created, "nodeLinks": node_links, "updatedAt": updated_at, "summary": summary, "syncMeta": sync_meta}

        return self._safe_call(_run)

    def links_unmount_node_note(self, diagram_note_id: str, node_id: str, target_note_id: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            self._vault._require_unlocked()
            diag_id, clean_node_id, tid = str(diagram_note_id or "").strip(), str(node_id or "").strip(), str(target_note_id or "").strip()
            if not diag_id or not clean_node_id or not tid:
                raise ValueError("参数不完整")
            if self._vault.is_note_locked_effective(diag_id):
                return _err("请先解锁该笔记", code="NOTE_LOCKED")
            diag_note = self._vault.get_note(diag_id)
            if diag_note.get("trashed"):
                raise ValueError("无法修改回收站中的笔记")

            content = diag_note.setdefault("content", {})
            node_links = normalize_node_links(content.get("nodeLinks"))
            if clean_node_id in node_links:
                rem = [x for x in node_links[clean_node_id] if x["noteId"] != tid]
                if rem:
                    node_links[clean_node_id] = rem
                else:
                    del node_links[clean_node_id]
            content["nodeLinks"] = node_links
            updated_at, summary, sync_meta = self._vault.save_note_full(diag_note)
            self._schedule_autopush_if_needed(summary["id"], summary)
            return {"ok": True, "diagramNoteId": diag_id, "nodeId": clean_node_id, "nodeLinks": node_links, "updatedAt": updated_at, "summary": summary, "syncMeta": sync_meta}

        return self._safe_call(_run)

    def links_resolve_or_create(self, title_or_id: str, create_if_missing: bool = True) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            self._vault._require_unlocked()
            raw = str(title_or_id or "").strip()
            if raw.startswith("[[") and raw.endswith("]]"):
                raw = raw[2:-2].strip()
            if not raw:
                raise ValueError("笔记名称不能为空")

            cand_id, cand_title = raw, raw
            if "|" in raw:
                p_id, p_title = raw.split("|", 1)
                cand_id = p_id.strip() or cand_id
                cand_title = p_title.strip() or cand_title

            if SAFE_ID_RE.match(cand_id) and self._vault.has_note(cand_id):
                by_id_note = self._vault.get_note(cand_id)
                if not by_id_note.get("trashed"):
                    if self._vault.is_note_locked_effective(cand_id):
                        return {"ok": True, "locked": True, "note": build_locked_note_payload(cand_id, self._vault.get_note_summary(cand_id)), "created": False}
                    return {"ok": True, "note": by_id_note, "created": False}

            want_lc = cand_title.casefold()
            for sm in self._vault.list_notes({"trashed": False}):
                if str(sm.get("title") or "").strip().casefold() == want_lc:
                    if self._vault.is_note_locked_effective(sm["id"]):
                        return {"ok": True, "locked": True, "note": build_locked_note_payload(sm["id"], sm), "created": False}
                    return {"ok": True, "note": self._vault.get_note(sm["id"]), "created": False}

            if not create_if_missing:
                return {"ok": True, "note": None, "created": False}

            nbs = self._vault.get_config().get("notebooks") or []
            note, summary = self._vault.create_note(
                {"type": "text", "title": cand_title[:120], "notebookId": nbs[0]["id"] if nbs else None, "content": {"html": "<p><br></p>", "markdown": "", "embeds": []}}
            )
            diag_logger.record("NOTE", "LINK-CREATE", "links_resolve_or_create", ok=True)
            return {"ok": True, "note": note, "summary": summary, "created": True}

        return self._safe_call(_run)

    def links_get_graph(self) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            self._vault._require_unlocked()
            active_notes, by_id, by_title_lc = self._load_active_notes_lookup()
            nodes_dict: dict[str, dict[str, Any]] = {
                n["id"]: {"id": n["id"], "title": str(n.get("title") or "未命名笔记"), "type": str(n.get("type") or "text"), "linkCount": 0}
                for n in active_notes
            }
            edge_map: dict[tuple[str, str, str], dict[str, Any]] = {}

            def _record_edge(src_id: str, dst_id: str, kind: str, label: str = "") -> None:
                if not src_id or not dst_id or src_id == dst_id or src_id not in nodes_dict or dst_id not in nodes_dict:
                    return
                key, clean_lbl = (src_id, dst_id, kind), label.strip()
                if key not in edge_map:
                    edge_map[key] = {"source": src_id, "target": dst_id, "kind": kind, "label": clean_lbl}
                elif clean_lbl and clean_lbl not in edge_map[key]["label"].split(" / "):
                    prev = edge_map[key]["label"]
                    edge_map[key]["label"] = f"{prev} / {clean_lbl}" if prev else clean_lbl

            for n in active_notes:
                sid = n["id"]
                if self._vault.is_note_locked_effective(sid):
                    continue
                content = n.get("content") if isinstance(n.get("content"), dict) else {}
                for wref in extract_note_wikilinks(n):
                    target = _resolve_target_note(wref["noteId"], wref["noteTitle"], by_id, by_title_lc)
                    if target is not None:
                        _record_edge(sid, target["id"], "wikilink")
                for emb in content.get("embeds") or []:
                    if isinstance(emb, dict) and str(emb.get("sourceNoteId") or "").strip() in by_id:
                        _record_edge(sid, str(emb["sourceNoteId"]).strip(), "embed")
                mounts = normalize_node_links(content.get("nodeLinks"))
                if mounts:
                    nmap = extract_diagram_nodes_map(n)
                    for m_nid, m_items in mounts.items():
                        lbl = "" if m_nid == "_note" else (nmap.get(m_nid) or m_nid)
                        for entry in m_items:
                            if entry["noteId"] in by_id:
                                _record_edge(sid, entry["noteId"], "node_mount", lbl)

            edges = list(edge_map.values())
            for e in edges:
                nodes_dict[e["source"]]["linkCount"] += 1
                nodes_dict[e["target"]]["linkCount"] += 1
            return {"ok": True, "nodes": list(nodes_dict.values()), "edges": edges}

        return self._safe_call(_run)
