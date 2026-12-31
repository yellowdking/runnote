"""Batched peer-pull (`note_batch`) staging, chunking, and vault import helpers."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from ..qr_codec import _EXT_TO_MIME, _MIME_TO_EXT, _map_sync_error, _secure_delete_dir, collect_note_asset_ids
from ..vault_codec import compute_note_content_hash, html_to_markdown

MAX_BATCH_NOTES = 10
MAX_BATCH_BYTES = 16 * 1024 * 1024
_ASSET_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")


def _export_pullable_note(note: dict[str, Any]) -> dict[str, Any]:
    export_note = json.loads(json.dumps(note, ensure_ascii=False))
    export_note["schemaVersion"] = 2
    if export_note.get("type") == "text":
        content = export_note.get("content") if isinstance(export_note.get("content"), dict) else {}
        if content.get("html") and not content.get("markdown"):
            content["markdown"] = html_to_markdown(str(content.get("html") or ""))
        export_note["content"] = content
    return export_note


def _read_asset_for_pull(vault: Any, aid: str, *, bg_mode: bool) -> tuple[bytes, str] | None:
    try:
        if bg_mode and hasattr(vault, "bg_get_asset_bytes"):
            return vault.bg_get_asset_bytes(aid)
        if hasattr(vault, "get_asset_bytes"):
            return vault.get_asset_bytes(aid)
        data_url, mime = vault.get_asset(aid)
        raw = base64.b64decode(data_url.split(",", 1)[1] if "," in data_url else data_url)
        return raw, mime
    except Exception:
        return None


def _build_note_batch_chunks(
    engine: Any,
    sender_id: str,
    note_ids: list[str],
    *,
    bg_mode: bool,
) -> tuple[list[tuple[list[dict[str, Any]], dict[str, tuple[bytes, str]]]], int, list[str]]:
    known_set = engine._get_peer_known_assets(sender_id)
    chunks: list[tuple[list[dict[str, Any]], dict[str, tuple[bytes, str]]]] = []
    cur_items: list[dict[str, Any]] = []
    cur_assets: dict[str, tuple[bytes, str]] = {}
    cur_bytes = 0
    skipped = 0
    all_sent_assets: list[str] = []

    for nid in note_ids:
        try:
            if hasattr(engine._vault, "bg_get_pullable_note"):
                note, ocr_text = engine._vault.bg_get_pullable_note(nid)
            else:
                note = engine._vault.get_note(nid)
                ocr_text = str(engine._vault.get_note_ocr_text(nid) or "") if hasattr(engine._vault, "get_note_ocr_text") else ""
        except Exception:
            skipped += 1
            continue

        export_note = _export_pullable_note(note)
        raw_aids = collect_note_asset_ids(note)
        clean_aids = list(dict.fromkeys(str(a).strip().lower() for a in raw_aids if _ASSET_HEX64_RE.match(str(a).strip().lower())))
        reused: list[str] = []
        note_assets: dict[str, tuple[bytes, str]] = {}
        note_asset_bytes = 0
        for aid in clean_aids:
            if aid in known_set or aid in cur_assets:
                if aid in known_set:
                    reused.append(aid)
                continue
            loaded = _read_asset_for_pull(engine._vault, aid, bg_mode=bg_mode)
            if loaded is not None:
                note_assets[aid] = loaded
                note_asset_bytes += len(loaded[0])

        if cur_items and (len(cur_items) >= MAX_BATCH_NOTES or (cur_bytes + note_asset_bytes) > MAX_BATCH_BYTES):
            chunks.append((cur_items, cur_assets))
            cur_items, cur_assets, cur_bytes = [], {}, 0

        sync_meta = note.get("syncMeta") if isinstance(note.get("syncMeta"), dict) else {}
        item_meta = {
            "noteId": str(note.get("id") or ""),
            "title": str(note.get("title") or "未命名笔记")[:120],
            "noteType": str(note.get("type") or "text"),
            "rev": max(1, int(sync_meta.get("rev") or 1)),
            "contentHash": compute_note_content_hash(export_note),
            "localContentHash": compute_note_content_hash(note),
            "baseHash": str(sync_meta.get("baseHash") or ""),
            "updatedAt": str(note.get("updatedAt") or ""),
            "allAssetIds": clean_aids,
            "reusedAssetIds": reused,
            "ocrText": str(ocr_text or "")[:4000],
            "ocrAssetIds": list(sync_meta.get("ocrAssetIds") or []),
        }
        cur_items.append({"note": export_note, "meta": item_meta})
        for aid, pair in note_assets.items():
            cur_assets[aid] = pair
        cur_bytes += note_asset_bytes
        all_sent_assets.extend(clean_aids)

    if cur_items:
        chunks.append((cur_items, cur_assets))
    return chunks, skipped, list(dict.fromkeys(all_sent_assets))


def send_note_batch_response(
    engine: Any,
    sender_id: str,
    req_id: str,
    note_ids: list[str],
    *,
    allow_bg: bool,
    send_frame_fn: Any,
    is_paired_fn: Any,
) -> None:
    bg_mode = not getattr(engine._vault, "is_unlocked", False)
    chunks, skipped_count, all_assets = _build_note_batch_chunks(engine, sender_id, note_ids, bg_mode=bg_mode)
    if not chunks:
        send_frame_fn(
            engine,
            sender_id,
            {"op": "pull_done", "reqId": req_id, "sentCount": 0, "skippedCount": skipped_count, "respondedAt": int(time.time())},
            allow_bg=allow_bg,
        )
        return

    sent_total = 0
    final_delivered = False
    last_err_msg = ""
    batch_total = len(chunks)
    for b_idx, (items, assets_map) in enumerate(chunks):
        if not is_paired_fn(engine, sender_id, allow_bg=allow_bg):
            return
        stage_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_batch_{os.getpid()}_"))
        try:
            with contextlib.suppress(OSError):
                os.chmod(stage_dir, 0o700)
            asset_metas: list[dict[str, str]] = []
            extra_files: list[tuple[Path, str]] = []
            for a_idx, (aid, (raw_bytes, mime)) in enumerate(assets_map.items()):
                clean_mime = (mime or "").split(";")[0].strip().lower() or "application/octet-stream"
                fname = f"asset_{a_idx}_{aid[:12]}{_MIME_TO_EXT.get(clean_mime, '.bin')}"
                apath = stage_dir / fname
                apath.write_bytes(raw_bytes)
                extra_files.append((apath, "asset"))
                asset_metas.append({"assetId": aid, "sha256": aid, "mime": clean_mime, "fileName": fname})
            batch_doc = {"version": 1, "reqId": req_id, "items": items, "assets": asset_metas}
            batch_file = stage_dir / "batch.json"
            batch_file.write_text(json.dumps(batch_doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            extra_files.insert(0, (batch_file, "batch"))

            is_final = b_idx == (batch_total - 1)
            next_sent = sent_total + len(items)
            ok, err_obj = send_frame_fn(
                engine,
                sender_id,
                {
                    "op": "note_batch",
                    "reqId": req_id,
                    "batchIndex": b_idx,
                    "batchTotal": batch_total,
                    "noteCount": len(items),
                    "sentCount": next_sent,
                    "skippedCount": skipped_count,
                    "isFinal": is_final,
                    "respondedAt": int(time.time()),
                },
                extra_files=extra_files,
                allow_bg=allow_bg,
            )
            if ok:
                sent_total = next_sent
                if is_final:
                    final_delivered = True
            elif isinstance(err_obj, dict) and str(err_obj.get("code") or "") == "ERR_UNAUTHORIZED_TOKEN":
                engine.handle_peer_token_revoked(sender_id, allow_bg=allow_bg)
                return
            else:
                last_err_msg = _map_sync_error(err_obj, "对方上传笔记失败，请重试")
                record_pull_diag("PULL-NOTE-RESP", f"chunk={b_idx + 1}/{batch_total} err={err_obj}", ok=False)
                skipped_count += len(items)
        finally:
            _secure_delete_dir(stage_dir)

    if not final_delivered:
        send_frame_fn(
            engine,
            sender_id,
            {
                "op": "pull_done",
                "reqId": req_id,
                "sentCount": sent_total,
                "skippedCount": skipped_count,
                "error": last_err_msg or "对方上传笔记失败，请重试",
                "respondedAt": int(time.time()),
            },
            allow_bg=allow_bg,
        )

    if all_assets and sent_total > 0:
        engine._record_peer_known_assets(sender_id, all_assets)
        engine._persist_state(allow_bg=allow_bg)


def import_note_batch_into_vault(
    engine: Any,
    sender_id: str,
    sender: dict[str, Any],
    recv_data: dict[str, Any],
) -> list[dict[str, Any]]:
    files = recv_data.get("files") if isinstance(recv_data.get("files"), list) else []
    batch_doc: dict[str, Any] | None = None
    asset_files: list[Path] = []
    for fstr in files:
        fpath = Path(fstr)
        if not fpath.is_file():
            continue
        if batch_doc is None and fpath.name.endswith(".json"):
            with contextlib.suppress(Exception):
                parsed = json.loads(fpath.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
                    batch_doc = parsed
                    continue
        asset_files.append(fpath)
    if batch_doc is None:
        return []

    mime_by_name: dict[str, str] = {}
    for am in batch_doc.get("assets") or []:
        if isinstance(am, dict) and am.get("fileName"):
            mime_by_name[str(am["fileName"])] = str(am.get("mime") or "application/octet-stream")

    for af in asset_files:
        raw = af.read_bytes()
        raw_m = mime_by_name.get(af.name) or _EXT_TO_MIME.get(af.suffix.lower(), "application/octet-stream")
        mime = raw_m.split(";")[0].strip().lower() or "application/octet-stream"
        if hasattr(engine._vault, "save_asset_bytes"):
            engine._vault.save_asset_bytes(raw, mime=mime)
        else:
            engine._vault.save_asset(f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}", mime=mime)

    sender_label = str(sender.get("label") or "已配对设备").strip()
    sender_platform = str(sender.get("platform") or "").strip()
    imported: list[dict[str, Any]] = []
    all_present_assets: list[str] = []

    for entry in batch_doc.get("items") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("note"), dict):
            continue
        note_payload = entry["note"]
        meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
        cand_aids = list(dict.fromkeys(
            str(a).strip().lower()
            for a in (meta.get("allAssetIds") or collect_note_asset_ids(note_payload))
            if _ASSET_HEX64_RE.match(str(a).strip().lower())
        ))
        present_aids = [aid for aid in cand_aids if hasattr(engine._vault, "has_asset") and engine._vault.has_asset(aid)]
        all_present_assets.extend(present_aids)
        merge_res = engine._vault.apply_incoming_sync_note(
            note_payload,
            sender_id=sender_id,
            sender_label=sender_label,
            sender_platform=sender_platform,
            incoming_meta={**meta, "_presentAssetIds": present_aids},
            snapshot_cb=getattr(engine._vault, "create_note_snapshot", None),
            record_peer=True,
        )
        summary = merge_res.get("summary") or {}
        if summary:
            imported.append({**summary, "status": merge_res.get("action") or "updated", "conflict": merge_res.get("action") == "conflict"})

    if all_present_assets:
        engine._record_peer_known_assets(sender_id, list(dict.fromkeys(all_present_assets)))
    return imported


def enrich_catalog_notes(vault: Any, raw_notes: list[Any]) -> list[dict[str, Any]]:
    local_by_id = {str(e.get("id") or ""): e for e in vault.list_notes() if e.get("id")}
    enriched: list[dict[str, Any]] = []
    for item in raw_notes or []:
        if not isinstance(item, dict) or not str(item.get("id") or "").strip():
            continue
        nid, r_hash = str(item["id"]).strip(), str(item.get("contentHash") or "")
        r_upd, r_rev = str(item.get("updatedAt") or ""), int(item.get("rev") or 1)
        loc = local_by_id.get(nid)
        if loc is None:
            sync_state = "new"
        elif (
            (r_hash and str(loc.get("contentHash") or "") == r_hash)
            or (
                r_hash
                and any(
                    str(p.get("lastSyncedHash") or "") == r_hash or str(p.get("peerLastHash") or "") == r_hash
                    for p in (loc.get("syncedPeers") or [])
                    if isinstance(p, dict)
                )
            )
            or (r_upd and str(loc.get("updatedAt") or "") == r_upd and int(loc.get("rev") or 1) == r_rev)
        ):
            sync_state = "synced"
        else:
            sync_state = "updated"
        enriched.append({
            "id": nid,
            "title": str(item.get("title") or "无标题"),
            "type": str(item.get("type") or "text"),
            "updatedAt": r_upd,
            "rev": r_rev,
            "contentHash": r_hash,
            "tags": item.get("tags") if isinstance(item.get("tags"), list) else [],
            "syncState": sync_state,
        })
    return enriched


def poll_wait_step(attempt: int, bg_alive: bool) -> float:
    ramp = (0.6, 0.8, 1.2, 2.0) if bg_alive else (0.5, 0.7, 1.0, 1.2)
    return ramp[min(max(0, int(attempt)), len(ramp) - 1)]


def record_pull_diag(code: str, detail: str, *, ok: bool = False) -> None:
    with contextlib.suppress(Exception):
        from .diag import diag_logger

        diag_logger.record("SYNC", code, detail[:240], ok=ok)


def record_pull_timing(stage: str, *, ok: bool, send_ms: float, total_ms: float, polls: int, count: int = 0) -> None:
    with contextlib.suppress(Exception):
        from .diag import diag_logger

        diag_logger.record(
            "SYNC",
            stage,
            f"send={int(send_ms)}ms total={int(total_ms)}ms polls={polls} count={count}",
            ok=ok,
            duration_ms=total_ms,
        )


def send_catalog_response(
    engine: Any,
    sender_id: str,
    req_id: str,
    *,
    allow_bg: bool,
    send_frame_fn: Any,
) -> None:
    if not hasattr(engine._vault, "bg_list_pullable_catalog"):
        return
    try:
        notes = engine._vault.bg_list_pullable_catalog()
    except Exception:
        return
    cfg_dir = engine._ensure_hydrated(allow_bg=allow_bg)
    ks, meta = engine._read_keystore_dict(cfg_dir), engine._read_sync_meta(cfg_dir)
    local_id = str(meta.get("deviceId") or ks.get("device_id") or "").strip().lower()
    local_label = str(ks.get("local_label") or meta.get("deviceLabel") or "润记桌面端").strip()
    blob_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_pull_{os.getpid()}_"))
    try:
        with contextlib.suppress(OSError):
            os.chmod(blob_dir, 0o700)
        cat_file = blob_dir / "catalog.json"
        cat_doc = {"version": 1, "reqId": req_id, "deviceId": local_id, "deviceLabel": local_label, "notes": notes}
        cat_file.write_text(json.dumps(cat_doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        ok, err_obj = send_frame_fn(
            engine,
            sender_id,
            {"op": "catalog_resp", "reqId": req_id, "respondedAt": int(time.time()), "noteCount": len(notes)},
            extra_files=[(cat_file, "catalog")],
            allow_bg=allow_bg,
        )
        if not ok and isinstance(err_obj, dict) and str(err_obj.get("code") or "") == "ERR_UNAUTHORIZED_TOKEN":
            engine.handle_peer_token_revoked(sender_id, allow_bg=allow_bg)
    finally:
        _secure_delete_dir(blob_dir)


def extract_catalog_from_recv_data(data: dict[str, Any]) -> dict[str, Any] | None:
    for fstr in (data.get("files") if isinstance(data.get("files"), list) else []):
        fpath = Path(fstr)
        if fpath.is_file() and fpath.name.endswith(".json"):
            with contextlib.suppress(Exception):
                parsed = json.loads(fpath.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("notes"), list):
                    return parsed
    return None
