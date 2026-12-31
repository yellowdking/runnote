"""Zero-trust end-to-end encrypted temporary web share client for RunNote."""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..crypto import atomic_write_bytes, decrypt_json, encrypt_json
from ..qr_codec import collect_note_asset_ids
from ..vault_codec import KIND_SYNC_STATE, html_to_markdown
from .note_lock_api import normalize_note_lock

WEB_SHARE_AAD = b"runnote.share.v1"
WEB_SHARE_STORE_AAD = b"runnote_web_shares_v1"
WEB_SHARE_MAX_WIRE_BYTES = 20 * 1024 * 1024
WEB_SHARE_MAX_RAW_ASSETS_BYTES = 13 * 1024 * 1024
_ASSET_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
_SAFE_IMAGE_MIME_RE = re.compile(r"^image/(?:png|jpeg|jpg|webp|gif|svg\+xml)$", re.IGNORECASE)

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
    blob = encrypt_json(records, dek, kind=KIND_SYNC_STATE, file_id="web_shares")
    atomic_write_bytes(_store_path(vault), blob)


def _mindmap_to_markdown(node: Any, depth: int = 0) -> list[str]:
    if not isinstance(node, dict):
        return []
    label = str(node.get("text") or node.get("title") or node.get("label") or "").strip()
    lines: list[str] = []
    if label:
        lines.append(f"{'  ' * depth}- {label}")
    for child in node.get("children") or []:
        lines.extend(_mindmap_to_markdown(child, depth + 1))
    return lines


def _topology_to_markdown(content: dict[str, Any]) -> str:
    nodes = content.get("nodes") if isinstance(content.get("nodes"), list) else []
    edges = content.get("edges") if isinstance(content.get("edges"), list) else []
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
        lines.append("")
        lines.append("## 连接")
        for e in edges:
            if not isinstance(e, dict):
                continue
            s = id_to_name.get(str(e.get("source") or e.get("from") or ""), str(e.get("source") or ""))
            t = id_to_name.get(str(e.get("target") or e.get("to") or ""), str(e.get("target") or ""))
            lbl = str(e.get("label") or "").strip()
            lines.append(f"- {s} → {t}" + (f"（{lbl}）" if lbl else ""))
    return "\n".join(lines).strip()


def pack_note_for_web_share(vault: Any, note_id: str) -> dict[str, Any]:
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
    markdown = ""
    extra: dict[str, Any] = {}

    if ntype == "text":
        markdown = str(content.get("markdown") or "").strip()
        if not markdown and content.get("html"):
            markdown = html_to_markdown(str(content.get("html") or "")).strip()
    elif ntype == "mindmap":
        root = content.get("root")
        if isinstance(root, dict):
            extra["mindmap"] = root
            markdown = "\n".join(_mindmap_to_markdown(root))
    elif ntype == "sketch":
        strokes = content.get("strokes") if isinstance(content.get("strokes"), list) else []
        extra["sketch"] = {"bg": str(content.get("bg") or "#ffffff"), "strokes": strokes}
        markdown = str(content.get("markdown") or content.get("text") or "").strip()
    elif ntype == "topology":
        markdown = _topology_to_markdown(content)
    elif ntype == "voice":
        segs = content.get("segments") if isinstance(content.get("segments"), list) else []
        parts = [str(s.get("text") or "").strip() for s in segs if isinstance(s, dict) and str(s.get("text") or "").strip()]
        markdown = str(content.get("transcript") or content.get("markdown") or "\n\n".join(parts)).strip()

    assets: dict[str, dict[str, str]] = {}
    used_bytes = 0
    cand_ids = list(dict.fromkeys(
        str(a).strip().lower()
        for a in collect_note_asset_ids(note)
        if _ASSET_HEX64_RE.match(str(a).strip().lower())
    ))
    for aid in cand_ids:
        try:
            raw_bytes, mime = vault.get_asset_bytes(aid)
        except Exception:
            continue
        clean_mime = (mime or "").split(";")[0].strip().lower()
        if not _SAFE_IMAGE_MIME_RE.match(clean_mime):
            continue
        if used_bytes + len(raw_bytes) > WEB_SHARE_MAX_RAW_ASSETS_BYTES:
            raise ValueError("笔记图片总大小超出限制（最大 13 MB）")
        used_bytes += len(raw_bytes)
        assets[aid] = {"mime": clean_mime, "data": base64.b64encode(raw_bytes).decode("ascii")}

    return {
        "v": 1,
        "title": str(note.get("title") or "无标题")[:120],
        "type": ntype,
        "updatedAt": str(note.get("updatedAt") or ""),
        "tags": [str(t) for t in (note.get("tags") or [])[:16]],
        "markdown": markdown,
        "assets": assets,
        **extra,
    }


def encrypt_web_share_bundle(bundle: dict[str, Any]) -> tuple[bytes, str]:
    plain = json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    key = os.urandom(32)
    iv = os.urandom(12)
    ct = AESGCM(key).encrypt(iv, plain, WEB_SHARE_AAD)
    wire = b"\x01" + iv + ct
    if len(wire) > WEB_SHARE_MAX_WIRE_BYTES:
        raise ValueError("笔记内容过大，超出网页分享限制")
    key_b64u = base64.urlsafe_b64encode(key).decode("ascii").rstrip("=")
    return wire, key_b64u


def decrypt_web_share_payload(wire: bytes, key_b64u: str) -> dict[str, Any]:
    if len(wire) < 29 or wire[0] != 1:
        raise ValueError("无效的分享数据")
    pad = "=" * ((4 - len(key_b64u) % 4) % 4)
    key = base64.urlsafe_b64decode(key_b64u + pad)
    plain = AESGCM(key).decrypt(wire[1:13], wire[13:], WEB_SHARE_AAD)
    return json.loads(plain.decode("utf-8"))


def create_web_share(
    vault: Any,
    note_id: str,
    *,
    ttl_sec: int = 86400,
    burn_after_read: bool = False,
    base_url: str | None = None,
    upload_token: str | None = None,
) -> dict[str, Any]:
    bundle = pack_note_for_web_share(vault, note_id)
    wire, key_b64u = encrypt_web_share_bundle(bundle)
    svc_base, svc_tok = _unseal_share_service()
    eff_base = (base_url or svc_base).rstrip("/")
    eff_tok = upload_token if upload_token is not None else svc_tok
    eff_ttl = max(300, min(7 * 86400, int(ttl_sec or 86400)))
    max_views = 1 if burn_after_read else 0

    req = urllib.request.Request(
        f"{eff_base}/api/v1/shares",
        data=wire,
        method="POST",
        headers={
            "Authorization": f"Bearer {eff_tok}",
            "Content-Type": "application/octet-stream",
            "X-Share-TTL": str(eff_ttl),
            "X-Share-Max-Views": str(max_views),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 413:
            raise ValueError("笔记内容过大，超出网页分享限制") from exc
        if exc.code == 429:
            raise ValueError("操作过于频繁，请稍后再试") from exc
        raise ValueError("生成链接失败，请稍后重试") from exc
    except Exception as exc:
        raise ValueError("网络连接失败，请检查网络后重试") from exc

    sid = str(data.get("id") or "").strip()
    del_tok = str(data.get("deleteToken") or "").strip()
    exp_at = int(data.get("expiresAt") or (int(time.time()) + eff_ttl))
    share_url = f"{str(data.get('url') or f'{eff_base}/s/{sid}').rstrip('/')}#{key_b64u}"
    record = {
        "id": sid,
        "noteId": str(note_id).strip(),
        "title": bundle["title"],
        "url": share_url,
        "deleteToken": del_tok,
        "createdAt": int(time.time()),
        "expiresAt": exp_at,
        "burnAfterRead": bool(burn_after_read),
    }

    now = int(time.time())
    existing = [r for r in _load_records(vault) if int(r.get("expiresAt") or 0) > now and r.get("id") != sid]
    existing.insert(0, record)
    _save_records(vault, existing[:100])
    return {"ok": True, "share": {k: v for k, v in record.items() if k != "deleteToken"}}


def _fetch_remote_active_ids(
    share_ids: list[str],
    *,
    base_url: str | None = None,
    upload_token: str | None = None,
) -> set[str] | None:
    if not share_ids:
        return set()
    svc_base, svc_tok = _unseal_share_service()
    eff_base = (base_url or svc_base).rstrip("/")
    eff_tok = upload_token if upload_token is not None else svc_tok
    body = json.dumps({"ids": share_ids[:200]}, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(
        f"{eff_base}/api/v1/shares/status",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {eff_tok}",
            "Content-Type": "application/json",
        },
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
        remote_active = _fetch_remote_active_ids(
            [str(r.get("id") or "") for r in alive],
            base_url=base_url,
            upload_token=upload_token,
        )
        if remote_active is not None:
            alive = [r for r in alive if str(r.get("id") or "") in remote_active]
    if len(alive) != len(raw):
        _save_records(vault, alive)
    nid = str(note_id or "").strip()
    filtered = [r for r in alive if (not nid or str(r.get("noteId") or "") == nid)]
    safe_list = [{k: v for k, v in r.items() if k != "deleteToken"} for r in filtered]
    return {"ok": True, "shares": safe_list}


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
        req = urllib.request.Request(
            f"{eff_base}/api/v1/shares/{sid}",
            method="DELETE",
            headers={"X-Delete-Token": del_tok},
        )
        try:
            with urllib.request.urlopen(req, timeout=15):
                pass
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise ValueError("撤销失败，请稍后重试") from exc
        except Exception as exc:
            raise ValueError("网络连接失败，请检查网络后重试") from exc

    remaining = [r for r in records if str(r.get("id") or "") != sid]
    _save_records(vault, remaining)
    return {"ok": True}


def revoke_all_web_shares(vault: Any, note_id: str | None = None, *, base_url: str | None = None) -> dict[str, Any]:
    nid = str(note_id or "").strip()
    records = _load_records(vault)
    targets = [r for r in records if (not nid or str(r.get("noteId") or "") == nid)]
    revoked = 0
    for rec in targets:
        sid = str(rec.get("id") or "")
        if sid:
            revoke_web_share(vault, sid, base_url=base_url)
            revoked += 1
    return {"ok": True, "revoked": revoked}
