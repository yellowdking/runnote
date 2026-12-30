"""Content-addressed attachment-level incremental sync helpers (`runnote/domains/incremental_sync.py`)."""

from __future__ import annotations

import base64
import contextlib
import html
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

MAX_PEER_KNOWN_ASSETS = 2000
_ASSET_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")


def get_peer_known_assets_on_engine(engine: Any, dev_id: str) -> set[str]:
    pid = (dev_id or "").strip().lower()
    if not pid or pid.startswith("peer:") or not engine._can_access_sync_state():
        return set()
    try:
        cfg_dir = engine._ensure_hydrated(allow_bg=True)
        pmap = engine._read_sync_meta(cfg_dir).get("peerKnownAssets")
        if not isinstance(pmap, dict):
            return set()
        return {str(a).strip().lower() for a in (pmap.get(pid) or []) if _ASSET_HEX64_RE.match(str(a).strip().lower())}
    except Exception:
        return set()


def record_peer_known_assets_on_engine(engine: Any, dev_id: str, asset_ids: list[str] | set[str]) -> None:
    pid = (dev_id or "").strip().lower()
    if not pid or pid.startswith("peer:") or not asset_ids or not engine._can_access_sync_state():
        return
    clean_new = [str(a).strip().lower() for a in asset_ids if _ASSET_HEX64_RE.match(str(a).strip().lower())]
    if not clean_new:
        return
    try:
        cfg_dir = engine._ensure_hydrated(allow_bg=True)
        meta = engine._read_sync_meta(cfg_dir)
        pmap = dict(meta.get("peerKnownAssets") or {})
        prev = [
            str(a).strip().lower()
            for a in (pmap.get(pid) or [])
            if _ASSET_HEX64_RE.match(str(a).strip().lower()) and str(a).strip().lower() not in clean_new
        ]
        pmap[pid] = [*prev, *dict.fromkeys(clean_new)][-MAX_PEER_KNOWN_ASSETS:]
        engine._write_sync_meta(cfg_dir, {"peerKnownAssets": pmap})
    except Exception:
        pass


def stage_parcel_files_for_send_impl(
    vault: Any,
    note_id: str,
    *,
    asset_ids: list[str] | None = None,
    mime_to_ext: dict[str, str] | None = None,
    origin_device_id: str = "",
    origin_platform: str = "windows",
    known_asset_ids: set[str] | list[str] | None = None,
    pull_req_id: str = "",
    bg_read_mode: bool = False,
) -> tuple[Path, Path, list[tuple[Path, str]], dict[str, Any]]:
    from ..qr_codec import _MIME_TO_EXT, collect_note_asset_ids
    from ..vault_codec import compute_note_content_hash, html_to_markdown

    ocr_text = ""
    if bg_read_mode and hasattr(vault, "bg_get_pullable_note"):
        note, ocr_text = vault.bg_get_pullable_note(note_id)
    else:
        note = vault.get_note(note_id)
    eff_mime_to_ext = mime_to_ext if mime_to_ext is not None else _MIME_TO_EXT
    raw_aids = asset_ids if asset_ids is not None else collect_note_asset_ids(note)
    clean_asset_ids = list(dict.fromkeys(str(a).strip().lower() for a in raw_aids if _ASSET_HEX64_RE.match(str(a).strip().lower())))
    known_set = (
        {str(a).strip().lower() for a in known_asset_ids if _ASSET_HEX64_RE.match(str(a).strip().lower())}
        if known_asset_ids is not None
        else set()
    )

    export_note = json.loads(json.dumps(note, ensure_ascii=False))
    export_note["schemaVersion"] = 2
    if export_note.get("type") == "text":
        content = export_note.get("content") if isinstance(export_note.get("content"), dict) else {}
        if content.get("html") and not content.get("markdown"):
            content["markdown"] = html_to_markdown(str(content.get("html") or ""))
        export_note["content"] = content

    stage_dir = Path(tempfile.mkdtemp(prefix=f"RunNote_send_{os.getpid()}_"))
    with contextlib.suppress(OSError):
        os.chmod(stage_dir, 0o700)

    note_file = stage_dir / "note.json"
    note_file.write_text(json.dumps(export_note, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    file_specs: list[tuple[Path, str]] = [(note_file, "note")]
    asset_metas: list[dict[str, str]] = []
    reused_asset_ids: list[str] = []

    for idx, aid in enumerate(clean_asset_ids):
        if aid in known_set:
            reused_asset_ids.append(aid)
            continue
        try:
            if bg_read_mode and hasattr(vault, "bg_get_asset_bytes"):
                raw_bytes, mime = vault.bg_get_asset_bytes(aid)
            elif hasattr(vault, "get_asset_bytes"):
                raw_bytes, mime = vault.get_asset_bytes(aid)
            else:
                data_url, mime = vault.get_asset(aid)
                raw_bytes = base64.b64decode(data_url.split(",", 1)[1] if "," in data_url else data_url)
        except Exception:
            continue
        clean_mime = (mime or "").split(";")[0].strip().lower()
        fname = f"asset_{idx}_{aid[:12]}{eff_mime_to_ext.get(clean_mime, '.bin')}"
        apath = stage_dir / fname
        apath.write_bytes(raw_bytes)
        file_specs.append((apath, "asset"))
        asset_metas.append({"assetId": aid, "sha256": aid, "mime": clean_mime or "application/octet-stream", "fileName": fname})

    if not bg_read_mode:
        if hasattr(vault, "get_note_ocr_text"):
            with contextlib.suppress(Exception):
                ocr_text = str(vault.get_note_ocr_text(note_id) or "")
        elif isinstance(getattr(vault, "_index", None), dict):
            ocr_text = str((vault._index.get(note_id) or {}).get("ocrText") or "")

    sync_meta = note.get("syncMeta") if isinstance(note.get("syncMeta"), dict) else {}
    inline_meta = {
        "schemaVersion": 2,
        "format": 2,
        "noteId": str(note.get("id") or ""),
        "title": str(note.get("title") or "未命名笔记")[:120],
        "noteType": str(note.get("type") or "text"),
        "rev": max(1, int(sync_meta.get("rev") or 1)),
        "contentHash": compute_note_content_hash(export_note),
        "localContentHash": compute_note_content_hash(note),
        "baseHash": str(sync_meta.get("baseHash") or ""),
        "sortOrder": float(note.get("sortOrder", 0.0)),
        "originDeviceId": origin_device_id,
        "originPlatform": origin_platform,
        "updatedAt": str(note.get("updatedAt") or ""),
        "assetCount": len(asset_metas),
        "assets": asset_metas,
        "allAssetIds": list(clean_asset_ids),
        "reusedAssetIds": reused_asset_ids,
        "incremental": bool(reused_asset_ids),
        "ocrText": ocr_text[:4000],
        "ocrAssetIds": list(sync_meta.get("ocrAssetIds") or []),
    }
    if pull_req_id:
        inline_meta["pullReqId"] = str(pull_req_id).strip()[:64]
    meta_file = stage_dir / "meta.json"
    meta_file.write_text(json.dumps(inline_meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return stage_dir, meta_file, file_specs, inline_meta


def import_pulled_parcel_impl(
    vault: Any,
    manifest: Any,
    files: list[str],
    *,
    ext_to_mime: dict[str, str],
    record_peer: bool = True,
) -> list[dict[str, Any]]:
    from ..qr_codec import collect_note_asset_ids

    if not isinstance(manifest, dict):
        return []
    inline = manifest.get("inline_payload") if isinstance(manifest.get("inline_payload"), dict) else {}
    blobs_meta = manifest.get("blobs") if isinstance(manifest.get("blobs"), list) else []
    sender = manifest.get("sender") if isinstance(manifest.get("sender"), dict) else {}

    mime_by_name: dict[str, str] = {}
    for am in inline.get("assets") or []:
        if isinstance(am, dict) and am.get("fileName"):
            mime_by_name[str(am["fileName"])] = str(am.get("mime") or "application/octet-stream")
    for bm in blobs_meta:
        if isinstance(bm, dict) and bm.get("name") and bm.get("mime"):
            mime_by_name.setdefault(str(bm["name"]), str(bm["mime"]))

    note_payload: dict[str, Any] | None = None
    asset_files: list[Path] = []
    for fstr in files or []:
        fpath = Path(fstr)
        if not fpath.is_file():
            continue
        fname = fpath.name
        if note_payload is None and (fname == "note.json" or (fname.startswith("note_") and fname.endswith(".json"))):
            with contextlib.suppress(Exception):
                parsed = json.loads(fpath.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and ("content" in parsed or "title" in parsed):
                    note_payload = parsed
                    continue
        asset_files.append(fpath)

    for af in asset_files:
        raw = af.read_bytes()
        raw_m = mime_by_name.get(af.name) or ext_to_mime.get(af.suffix.lower(), "application/octet-stream")
        mime = raw_m.split(";")[0].strip().lower() or "application/octet-stream"
        if hasattr(vault, "save_asset_bytes"):
            vault.save_asset_bytes(raw, mime=mime)
        else:
            vault.save_asset(f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}", mime=mime)

    if note_payload is None:
        if isinstance(inline.get("note"), dict):
            note_payload = inline["note"]
        elif isinstance(inline.get("text"), str):
            text_body = inline["text"]
            first_line = next((ln.strip() for ln in text_body.splitlines() if ln.strip()), "")
            title = str(inline.get("title") or first_line[:36] or "同步笔记")
            escaped_body = html.escape(text_body).replace("\r\n", "\n").replace("\n", "<br>")
            note_payload = {"type": "text", "title": title, "content": {"html": f"<p>{escaped_body}</p>", "markdown": text_body, "embeds": []}}
        else:
            return []

    sender_id = str(sender.get("device_id") or inline.get("originDeviceId") or "").strip()
    sender_label = str(sender.get("label") or "已配对设备").strip()
    sender_platform = str(sender.get("platform") or inline.get("originPlatform") or "").strip()

    raw_all_aids = inline.get("allAssetIds") if isinstance(inline.get("allAssetIds"), list) else None
    cand_aids = list(
        dict.fromkeys(
            str(a).strip().lower()
            for a in (raw_all_aids if raw_all_aids is not None else collect_note_asset_ids(note_payload))
            if _ASSET_HEX64_RE.match(str(a).strip().lower())
        )
    )
    present_asset_ids: list[str] = []
    missing_asset_ids: list[str] = []
    for aid in cand_aids:
        has_it = False
        if hasattr(vault, "has_asset"):
            has_it = bool(vault.has_asset(aid))
        else:
            with contextlib.suppress(Exception):
                vault.get_asset(aid)
                has_it = True
        (present_asset_ids if has_it else missing_asset_ids).append(aid)

    present_set = set(present_asset_ids)
    reused_count = sum(1 for a in (inline.get("reusedAssetIds") or []) if str(a).strip().lower() in present_set)

    if hasattr(vault, "apply_incoming_sync_note"):
        try:
            merge_res = vault.apply_incoming_sync_note(
                note_payload,
                sender_id=sender_id,
                sender_label=sender_label,
                sender_platform=sender_platform,
                incoming_meta={**inline, "_presentAssetIds": present_asset_ids},
                snapshot_cb=getattr(vault, "create_note_snapshot", None),
                record_peer=record_peer,
            )
        except TypeError:
            merge_res = vault.apply_incoming_sync_note(
                note_payload,
                sender_id=sender_id,
                sender_label=sender_label,
                sender_platform=sender_platform,
                incoming_meta={**inline, "_presentAssetIds": present_asset_ids},
                snapshot_cb=getattr(vault, "create_note_snapshot", None),
            )
        summary = merge_res["summary"]
        item: dict[str, Any] = {
            "id": summary["id"], "title": summary["title"], "type": summary["type"],
            "action": merge_res.get("action", "updated"), "summary": summary,
            "reusedAssetCount": reused_count, "missingAssetIds": missing_asset_ids, "presentAssetIds": present_asset_ids,
        }
        if merge_res.get("conflictCopy"):
            item["conflictCopy"] = merge_res["conflictCopy"]
        return [item]

    note_id = str(note_payload.get("id") or "").strip()
    if note_id:
        with contextlib.suppress(Exception):
            vault.get_note(note_id)
            if hasattr(vault, "create_note_snapshot"):
                vault.create_note_snapshot(note_id, label="同步前")
        _, summary = vault.save_note(note_payload)
    else:
        _, summary = vault.create_note(note_payload)
    imported_ocr = str(inline.get("ocrText") or note_payload.get("ocrText") or "").strip()
    if imported_ocr and hasattr(vault, "update_note_ocr_text"):
        with contextlib.suppress(Exception):
            vault.update_note_ocr_text(summary["id"], imported_ocr, append=False)
    return [{
        "id": summary["id"], "title": summary["title"], "type": summary["type"], "action": "updated",
        "reusedAssetCount": reused_count, "missingAssetIds": missing_asset_ids, "presentAssetIds": present_asset_ids,
    }]


def send_note_on_engine(
    engine: Any,
    device_id: str,
    note_id: str,
    *,
    peer_label: str = "",
    peer_platform: str = "",
    force_full: bool = False,
    schema: str = "runnote.note.v2",
    pull_req_id: str = "",
    bg_read_mode: bool = False,
) -> dict[str, Any]:
    import subprocess
    from ..qr_codec import _map_sync_error, _secure_delete_dir

    dev_id = (device_id or "").strip()
    if not dev_id:
        return {"ok": False, "error": "请选择目标设备"}
    if not note_id:
        return {"ok": False, "error": "请选择要发送的笔记"}
    if engine.bin_path is None:
        return {"ok": False, "error": "未检测到同步组件"}

    stage_dir: Path | None = None
    try:
        init_res = engine._ensure_relay_initialized(allow_bg=bg_read_mode)
        if not init_res.get("ok"):
            return init_res
        stage_dir, meta_file, file_specs, inline_meta = engine._stage_note_for_send(
            note_id,
            peer_device_id=dev_id,
            force_full=force_full,
            pull_req_id=pull_req_id,
            bg_read_mode=bg_read_mode,
        )
        args = ["send", "--to", dev_id, "--schema", schema, "--inline-json", str(meta_file)]
        if bg_read_mode or pull_req_id:
            args = ["send", "--to", dev_id, "--mode", "spool", "--schema", schema, "--inline-json", str(meta_file)]
        for fpath, role in file_specs:
            args.extend(["--file", f"{fpath}:{role}"])

        rc, _, data, err_obj = engine._run_cli(args, timeout=120.0, allow_bg=bg_read_mode)
        if rc != 0 or err_obj is not None or not isinstance(data, dict):
            if isinstance(err_obj, dict) and str(err_obj.get("code") or "") == "ERR_UNAUTHORIZED_TOKEN":
                with contextlib.suppress(Exception):
                    engine.handle_peer_token_revoked(dev_id)
                return {"ok": False, "code": "PEER_UNPAIRED", "error": "对方已解除配对，请重新配对"}
            return {"ok": False, "error": _map_sync_error(err_obj, "发送笔记失败")}
        all_aids = list(inline_meta.get("allAssetIds") or [])
        uploaded_cnt = int(inline_meta.get("assetCount") or 0)
        reused_cnt = len(inline_meta.get("reusedAssetIds") or [])
        record_peer_known_assets_on_engine(engine, dev_id, all_aids)
        engine._record_peer_activity(dev_id, transfer_ts=int(time.time()), allow_bg=bg_read_mode)
        engine._persist_state(allow_bg=bg_read_mode)

        ks_label, ks_platform = engine._lookup_device_meta(dev_id)
        eff_label = peer_label or ks_label or "已配对设备"
        eff_platform = peer_platform or ks_platform
        summary = None
        if not bg_read_mode and getattr(engine._vault, "is_unlocked", False) and hasattr(engine._vault, "record_note_synced"):
            try:
                summary = engine._vault.record_note_synced(
                    note_id, dev_id, eff_label, eff_platform,
                    synced_hash=inline_meta.get("localContentHash") or inline_meta.get("contentHash"),
                    peer_last_hash=inline_meta.get("contentHash"),
                    synced_rev=inline_meta.get("rev"),
                    local_device_id=inline_meta.get("originDeviceId") or "",
                    synced_asset_ids=all_aids,
                )
            except TypeError:
                summary = engine._vault.record_note_synced(
                    note_id, dev_id, eff_label, eff_platform,
                    synced_hash=inline_meta.get("localContentHash") or inline_meta.get("contentHash"),
                    peer_last_hash=inline_meta.get("contentHash"),
                    synced_rev=inline_meta.get("rev"),
                    local_device_id=inline_meta.get("originDeviceId") or "",
                )
            except Exception:
                summary = None

        out: dict[str, Any] = {
            "ok": True,
            "msgId": str(data.get("msg_id") or ""),
            "itemId": str(data.get("item_id") or ""),
            "mode": str(data.get("mode") or ""),
            "totalBytes": int(data.get("total_bytes") or 0),
            "peerLabel": eff_label,
            "uploadedAssetCount": uploaded_cnt,
            "reusedAssetCount": reused_cnt,
            "incremental": bool(reused_cnt),
        }
        if summary is not None:
            out["summary"] = summary
        return out
    except FileNotFoundError:
        return {"ok": False, "error": "找不到该笔记"}
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "发送超时，请重试"}
    except Exception:
        return {"ok": False, "error": "发送笔记失败"}
    finally:
        _secure_delete_dir(stage_dir)
