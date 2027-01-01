"""RunNote temporary web share client (v2: split manifest + dual-track chunked disk blobs)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..crypto import atomic_write_bytes, decrypt_json, encrypt_json
from ..vault_codec import KIND_SYNC_STATE, html_to_markdown
from .note_lock_api import normalize_note_lock

WEB_SHARE_AAD = b"runnote.share.v2"
WEB_SHARE_BLOB_AAD_PREFIX = "runnote.share.v2.blob:"
WEB_SHARE_E2EE_THRESHOLD = 15 * 1024 * 1024
WEB_SHARE_MAX_BLOB_BYTES = 200 * 1024 * 1024
WEB_SHARE_MAX_SHARE_BYTES = 300 * 1024 * 1024
WEB_SHARE_MAX_MANIFEST_BYTES = 2 * 1024 * 1024
WEB_SHARE_CHUNK_BYTES = 8 * 1024 * 1024
WEB_SHARE_MAX_BLOBS = 64

_ASSET_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
_INLINE_ASSET_URI_RE = re.compile(r"asset://([a-f0-9]{64})", re.IGNORECASE)
_HTML_ASSET_ID_RE = re.compile(r'data-asset-id=["\']([a-f0-9]{64})["\']', re.IGNORECASE)
_SAFE_IMAGE_MIME_RE = re.compile(r"^image/(?:png|jpeg|jpg|webp|gif)$", re.IGNORECASE)
_MIME_EXT = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/webp": ".webp", "image/gif": ".gif",
    "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov",
    "audio/mp4": ".m4a", "audio/x-m4a": ".m4a", "audio/mpeg": ".mp3", "audio/wav": ".wav",
    "audio/webm": ".webm", "audio/ogg": ".ogg", "application/pdf": ".pdf",
}

_SEAL_MASK = b"\x08[n\xf6tY\xd1*\x80\x9f\xbf^\x1d0?pe\xd4.\x8f\\\xd0U\x1a,9\x82\xdc\xdcz\xf5\xbe"
_SEAL_BLOB = (
    b"sy\x1b\xd4N{\xb9^\xf4\xef\xccd2\x1fM\x05\x0b\xbaA\xfb9\xfed.\x1a\n\xb3\xe9\xf2\x02\x8c\xc4"
    b"*wL\x82Vc\xf3D\xcb\xf6\xd96Hei)4\xe3\\\xb8o\xb4\x17*Fk\xf1\xab\x8aN\x80\x8a97(\xac<\x10\xb0Y"
    b"\xc2\xf4\xcem(q\x06\x15*\xec\x0c\xf2"
)


def _unseal_share_service() -> tuple[str, str]:
    raw = bytes(_SEAL_BLOB[i] ^ _SEAL_MASK[i % len(_SEAL_MASK)] for i in range(len(_SEAL_BLOB)))
    cfg = json.loads(raw.decode("utf-8"))
    return str(cfg["u"]).rstrip("/"), str(cfg["t"])


def _store_path(vault: Any) -> Path:
    return Path(vault.data_dir) / "web_shares.bin"


def _load_records(vault: Any) -> list[dict[str, Any]]:
    dek = vault._require_unlocked()
    path = _store_path(vault)
    if not path.is_file():
        return []
    try:
        data = decrypt_json(path.read_bytes(), dek, expected_kind=KIND_SYNC_STATE, file_id="web_shares")
        return [r for r in data if isinstance(r, dict) and r.get("id")] if isinstance(data, list) else []
    except Exception:
        return []


def _save_records(vault: Any, records: list[dict[str, Any]]) -> None:
    dek = vault._require_unlocked()
    atomic_write_bytes(_store_path(vault), encrypt_json(records, dek, kind=KIND_SYNC_STATE, file_id="web_shares"))


def _build_mindmap_tree(content: dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(content.get("root"), dict):
        return content["root"]
    nodes = content.get("nodes")
    if not isinstance(nodes, dict) or not nodes:
        return None
    root_id = str(content.get("rootId") or "root")
    if root_id not in nodes:
        root_id = next(iter(nodes.keys()))
    seen: set[str] = set()

    def _walk(nid: str) -> dict[str, Any]:
        seen.add(nid)
        n = nodes.get(nid) if isinstance(nodes.get(nid), dict) else {}
        kids = [
            str(v.get("id") or k)
            for k, v in nodes.items()
            if isinstance(v, dict) and str(v.get("parentId") or "") == nid and str(v.get("id") or k) not in seen
        ]
        kids.sort(key=lambda cid: (float((nodes.get(cid) or {}).get("order") or 0), cid))
        return {"text": str(n.get("text") or n.get("title") or "节点").strip(), "children": [_walk(c) for c in kids]}

    return _walk(root_id)


def _mindmap_to_markdown(node: Any, depth: int = 0) -> list[str]:
    if not isinstance(node, dict):
        return []
    label = str(node.get("text") or node.get("title") or node.get("label") or "").strip()
    lines = [f"{'  ' * depth}- {label}"] if label else []
    for child in node.get("children") or []:
        lines.extend(_mindmap_to_markdown(child, depth + 1))
    return lines


def _topology_to_markdown(content: dict[str, Any]) -> str:
    nodes = content.get("nodes") if isinstance(content.get("nodes"), list) else []
    edges = content.get("edges") if isinstance(content.get("edges"), list) else content.get("links") or []
    id_to_name: dict[str, str] = {}
    lines: list[str] = []
    if nodes:
        lines.append("## 节点")
        for n in nodes:
            if not isinstance(n, dict):
                continue
            nid = str(n.get("id") or "")
            name = str(n.get("label") or n.get("name") or nid or "节点").strip()
            ip = str(n.get("ip") or "").strip()
            id_to_name[nid] = name
            lines.append(f"- {name}" + (f" (`{ip}`)" if ip else ""))
    if edges:
        lines.extend(["", "## 连接"])
        for e in edges:
            if not isinstance(e, dict):
                continue
            s = id_to_name.get(str(e.get("source") or e.get("from") or ""), str(e.get("source") or ""))
            t = id_to_name.get(str(e.get("target") or e.get("to") or ""), str(e.get("target") or ""))
            lbl = str(e.get("label") or "").strip()
            lines.append(f"- {s} → {t}" + (f"（{lbl}）" if lbl else ""))
    return "\n".join(lines).strip()


def _extract_blob_specs(markdown: str, content: dict[str, Any], ntype: str) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def _add(kind: str, ref: str, asset_id: str, name: str, mime: str, tx: str = "") -> None:
        aid = str(asset_id or "").strip().lower()
        if not _ASSET_HEX64_RE.match(aid) or len(specs) >= WEB_SHARE_MAX_BLOBS:
            return
        clean_ref = str(ref or aid).strip()
        if (kind, clean_ref, aid) in seen:
            return
        seen.add((kind, clean_ref, aid))
        specs.append({
            "kind": kind, "ref": clean_ref, "assetId": aid,
            "name": str(name or "").strip(),
            "mime": str(mime or "").split(";")[0].strip().lower(),
            "transcript": str(tx or "").strip(),
        })

    html_str = str(content.get("html") or "")
    for aid in [*_INLINE_ASSET_URI_RE.findall(markdown), *_HTML_ASSET_ID_RE.findall(html_str)]:
        _add("image", aid.lower(), aid.lower(), "", "")
    for doc in content.get("docAttachments") or []:
        if isinstance(doc, dict) and doc.get("assetId"):
            _add("doc", str(doc.get("id") or doc["assetId"]), str(doc["assetId"]), str(doc.get("fileName") or "文档"), str(doc.get("mime") or ""))
    for vid in content.get("videoAttachments") or []:
        if isinstance(vid, dict) and vid.get("assetId"):
            _add("video", str(vid.get("id") or vid["assetId"]), str(vid["assetId"]), str(vid.get("fileName") or vid.get("title") or "视频.mp4"), str(vid.get("mime") or "video/mp4"), str(vid.get("transcript") or ""))
    for clip in content.get("voiceClips") or []:
        if not isinstance(clip, dict):
            continue
        cid, tx = str(clip.get("id") or ""), str(clip.get("transcript") or "").strip()
        for idx, seg in enumerate(clip.get("segments") or []):
            if isinstance(seg, dict) and seg.get("assetId"):
                _add("audio", cid or str(seg["assetId"]), str(seg["assetId"]), str(clip.get("title") or f"语音_{idx + 1}"), str(seg.get("mime") or "audio/mp4"), str(seg.get("text") or "").strip() or (tx if idx == 0 else ""))
    if ntype == "voice":
        for idx, seg in enumerate(content.get("segments") or []):
            if isinstance(seg, dict) and seg.get("assetId"):
                _add("audio", str(seg.get("id") or seg["assetId"]), str(seg["assetId"]), f"语音_{idx + 1}", str(seg.get("mime") or "audio/mp4"), str(seg.get("text") or ""))
    return specs


def pack_note_for_web_share(vault: Any, note_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    nid = str(note_id or "").strip()
    if not nid:
        raise ValueError("请选择笔记")
    if hasattr(vault, "is_note_locked_effective") and vault.is_note_locked_effective(nid):
        raise ValueError("已加锁笔记不支持网页分享")
    note = vault.get_note(nid)
    if normalize_note_lock(note.get("noteLock")) is not None:
        raise ValueError("已加锁笔记不支持网页分享")

    ntype = str(note.get("type") or "text").strip()
    content = note.get("content") if isinstance(note.get("content"), dict) else {}
    markdown, extra = "", {}

    if ntype == "text":
        markdown = str(content.get("markdown") or "").strip() or (html_to_markdown(str(content.get("html") or "")).strip() if content.get("html") else "")
    elif ntype == "mindmap":
        tree = _build_mindmap_tree(content)
        if tree is not None:
            extra["mindmap"] = tree
            markdown = "\n".join(_mindmap_to_markdown(tree))
    elif ntype == "sketch":
        extra["sketch"] = {"bg": str(content.get("bg") or "#ffffff"), "strokes": content.get("strokes") if isinstance(content.get("strokes"), list) else []}
        markdown = str(content.get("markdown") or content.get("text") or "").strip()
    elif ntype == "topology":
        markdown = _topology_to_markdown(content)
    elif ntype == "voice":
        parts = [str(s.get("text") or "").strip() for s in (content.get("segments") or []) if isinstance(s, dict) and str(s.get("text") or "").strip()]
        markdown = str(content.get("transcript") or content.get("markdown") or "\n\n".join(parts)).strip()

    manifest_blobs: dict[str, dict[str, Any]] = {}
    upload_blobs: list[dict[str, Any]] = []
    total_wire = 0

    for spec in _extract_blob_specs(markdown, content, ntype):
        try:
            raw_bytes, loaded_mime = vault.get_asset_bytes(spec["assetId"])
        except Exception:
            continue
        if not raw_bytes:
            continue
        mime = (spec["mime"] or loaded_mime or "application/octet-stream").split(";")[0].strip().lower()
        if spec["kind"] == "image" and not _SAFE_IMAGE_MIME_RE.match(mime):
            continue
        raw_len = len(raw_bytes)
        if raw_len > WEB_SHARE_MAX_BLOB_BYTES:
            raise ValueError("单个附件大小超出限制（最大 200 MB）")
        mode = "e2ee" if raw_len <= WEB_SHARE_E2EE_THRESHOLD else "direct"
        wire_len = (raw_len + 29) if mode == "e2ee" else raw_len
        if total_wire + wire_len > WEB_SHARE_MAX_SHARE_BYTES:
            raise ValueError("笔记附件总大小超出限制（最大 300 MB）")
        total_wire += wire_len

        bid = f"b{len(upload_blobs)}"
        name = spec["name"] or f"{bid}{_MIME_EXT.get(mime, '')}"
        if "." not in name and mime in _MIME_EXT:
            name += _MIME_EXT[mime]
        bt = secrets.token_urlsafe(16).rstrip("=")
        entry: dict[str, Any] = {
            "kind": spec["kind"], "ref": spec["ref"], "name": name[:120],
            "mime": mime, "size": raw_len, "mode": mode, "token": bt,
        }
        if spec["transcript"]:
            entry["transcript"] = spec["transcript"][:4000]
        manifest_blobs[bid] = entry
        upload_blobs.append({
            "id": bid, "mode": mode, "mime": mime, "name": name[:120],
            "size": wire_len, "tokenHash": hashlib.sha256(bt.encode("ascii")).hexdigest(), "raw": raw_bytes,
        })

    manifest = {
        "v": 2, "title": str(note.get("title") or "无标题")[:120], "type": ntype,
        "updatedAt": str(note.get("updatedAt") or ""), "tags": [str(t) for t in (note.get("tags") or [])[:16]],
        "markdown": markdown, "blobs": manifest_blobs, **extra,
    }
    return manifest, upload_blobs


def encrypt_web_share_manifest(manifest: dict[str, Any], key: bytes | None = None) -> tuple[bytes, bytes, str]:
    plain = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    k, iv = (key if key is not None else os.urandom(32)), os.urandom(12)
    wire = b"\x02" + iv + AESGCM(k).encrypt(iv, plain, WEB_SHARE_AAD)
    if len(wire) > WEB_SHARE_MAX_MANIFEST_BYTES:
        raise ValueError("笔记正文过大，超出网页分享限制")
    return wire, k, base64.urlsafe_b64encode(k).decode("ascii").rstrip("=")


def encrypt_web_share_blob(raw_bytes: bytes, key: bytes, blob_id: str) -> bytes:
    iv = os.urandom(12)
    return b"\x02" + iv + AESGCM(key).encrypt(iv, raw_bytes, f"{WEB_SHARE_BLOB_AAD_PREFIX}{blob_id}".encode("ascii"))


def decrypt_web_share_payload(wire: bytes, key_b64u: str) -> dict[str, Any]:
    if len(wire) < 29 or wire[0] != 2:
        raise ValueError("无效的分享数据")
    key = base64.urlsafe_b64decode(key_b64u + "=" * ((4 - len(key_b64u) % 4) % 4))
    return json.loads(AESGCM(key).decrypt(wire[1:13], wire[13:], WEB_SHARE_AAD).decode("utf-8"))


def decrypt_web_share_blob(wire: bytes, key_b64u: str, blob_id: str) -> bytes:
    if len(wire) < 29 or wire[0] != 2:
        raise ValueError("无效的附件数据")
    key = base64.urlsafe_b64decode(key_b64u + "=" * ((4 - len(key_b64u) % 4) % 4))
    return AESGCM(key).decrypt(wire[1:13], wire[13:], f"{WEB_SHARE_BLOB_AAD_PREFIX}{blob_id}".encode("ascii"))


def _http_json(req: urllib.request.Request, timeout: int = 30) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 413:
            raise ValueError("笔记内容过大，超出网页分享限制") from exc
        if exc.code == 429:
            raise ValueError("操作过于频繁，请稍后再试") from exc
        if exc.code == 507:
            raise ValueError("分享服务器存储空间不足，请稍后重试") from exc
        raise ValueError("生成链接失败，请稍后重试") from exc
    except Exception as exc:
        raise ValueError("网络连接失败，请检查网络后重试") from exc


def create_web_share(
    vault: Any,
    note_id: str,
    *,
    ttl_sec: int = 86400,
    burn_after_read: bool = False,
    base_url: str | None = None,
    upload_token: str | None = None,
) -> dict[str, Any]:
    manifest, upload_blobs = pack_note_for_web_share(vault, note_id)
    manifest_wire, key, key_b64u = encrypt_web_share_manifest(manifest)
    svc_base, svc_tok = _unseal_share_service()
    eff_base = (base_url or svc_base).rstrip("/")
    eff_tok = upload_token if upload_token is not None else svc_tok
    eff_ttl = max(300, min(7 * 86400, int(ttl_sec or 86400)))
    auth_h = {"Authorization": f"Bearer {eff_tok}"}

    init_body = json.dumps({
        "ttl": eff_ttl,
        "maxViews": 1 if burn_after_read else 0,
        "blobs": [{k: b[k] for k in ("id", "size", "mode", "mime", "name", "tokenHash")} for b in upload_blobs],
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    init_data = _http_json(urllib.request.Request(
        f"{eff_base}/api/v1/shares/init", data=init_body, method="POST",
        headers={**auth_h, "Content-Type": "application/json"},
    ), timeout=20)
    sid = str(init_data.get("id") or "").strip()
    upload_id = str(init_data.get("uploadId") or "").strip()
    del_tok = str(init_data.get("deleteToken") or "").strip()
    exp_at = int(init_data.get("expiresAt") or (int(time.time()) + eff_ttl))

    for b in upload_blobs:
        payload = encrypt_web_share_blob(b["raw"], key, b["id"]) if b["mode"] == "e2ee" else b["raw"]
        offset = 0
        while offset < len(payload):
            chunk = payload[offset : offset + WEB_SHARE_CHUNK_BYTES]
            _http_json(urllib.request.Request(
                f"{eff_base}/api/v1/shares/{sid}/blobs/{b['id']}?offset={offset}",
                data=chunk, method="PUT",
                headers={**auth_h, "X-Upload-Id": upload_id, "Content-Type": "application/octet-stream"},
            ), timeout=60)
            offset += len(chunk)

    commit_data = _http_json(urllib.request.Request(
        f"{eff_base}/api/v1/shares/{sid}/commit", data=manifest_wire, method="POST",
        headers={**auth_h, "X-Upload-Id": upload_id, "Content-Type": "application/octet-stream"},
    ), timeout=25)
    base_share_url = str(commit_data.get("url") or init_data.get("url") or f"{eff_base}/s/{sid}").rstrip("/")
    record = {
        "id": sid, "noteId": str(note_id).strip(), "title": manifest["title"],
        "url": f"{base_share_url}#{key_b64u}", "deleteToken": del_tok,
        "createdAt": int(time.time()), "expiresAt": int(commit_data.get("expiresAt") or exp_at),
        "burnAfterRead": bool(burn_after_read),
    }

    now = int(time.time())
    existing = [r for r in _load_records(vault) if int(r.get("expiresAt") or 0) > now and r.get("id") != sid]
    existing.insert(0, record)
    _save_records(vault, existing[:100])
    return {"ok": True, "share": {k: v for k, v in record.items() if k != "deleteToken"}}


def _fetch_remote_active_ids(share_ids: list[str], *, base_url: str | None = None, upload_token: str | None = None) -> set[str] | None:
    if not share_ids:
        return set()
    svc_base, svc_tok = _unseal_share_service()
    eff_base = (base_url or svc_base).rstrip("/")
    eff_tok = upload_token if upload_token is not None else svc_tok
    req = urllib.request.Request(
        f"{eff_base}/api/v1/shares/status",
        data=json.dumps({"ids": share_ids[:200]}, separators=(",", ":")).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {eff_tok}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("ok") and isinstance(data.get("active"), list):
            return {str(x).strip() for x in data["active"] if str(x).strip()}
    except Exception:
        return None
    return None


def list_web_shares(
    vault: Any,
    note_id: str | None = None,
    *,
    sync_remote: bool = True,
    base_url: str | None = None,
    upload_token: str | None = None,
) -> dict[str, Any]:
    now = int(time.time())
    raw = _load_records(vault)
    alive = [r for r in raw if int(r.get("expiresAt") or 0) > now]
    if sync_remote and alive:
        remote_active = _fetch_remote_active_ids([str(r.get("id") or "") for r in alive], base_url=base_url, upload_token=upload_token)
        if remote_active is not None:
            alive = [r for r in alive if str(r.get("id") or "") in remote_active]
    if len(alive) != len(raw):
        _save_records(vault, alive)
    nid = str(note_id or "").strip()
    filtered = [r for r in alive if (not nid or str(r.get("noteId") or "") == nid)]
    return {"ok": True, "shares": [{k: v for k, v in r.items() if k != "deleteToken"} for r in filtered]}


def revoke_web_share(vault: Any, share_id: str, *, base_url: str | None = None) -> dict[str, Any]:
    sid = str(share_id or "").strip()
    if not sid:
        raise ValueError("缺少链接标识")
    records = _load_records(vault)
    target = next((r for r in records if str(r.get("id") or "") == sid), None)
    if target is None:
        return {"ok": True}
    svc_base, _ = _unseal_share_service()
    eff_base = (base_url or svc_base).rstrip("/")
    del_tok = str(target.get("deleteToken") or "")
    if del_tok:
        req = urllib.request.Request(f"{eff_base}/api/v1/shares/{sid}", method="DELETE", headers={"X-Delete-Token": del_tok})
        try:
            with urllib.request.urlopen(req, timeout=15):
                pass
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise ValueError("撤销失败，请稍后重试") from exc
        except Exception as exc:
            raise ValueError("网络连接失败，请检查网络后重试") from exc
    _save_records(vault, [r for r in records if str(r.get("id") or "") != sid])
    return {"ok": True}


def revoke_all_web_shares(vault: Any, note_id: str | None = None, *, base_url: str | None = None) -> dict[str, Any]:
    nid = str(note_id or "").strip()
    targets = [r for r in _load_records(vault) if (not nid or str(r.get("noteId") or "") == nid)]
    revoked = 0
    for rec in targets:
        sid = str(rec.get("id") or "")
        if sid:
            revoke_web_share(vault, sid, base_url=base_url)
            revoked += 1
    return {"ok": True, "revoked": revoked}
