"""Regression suite for v3.0.1 sync room-code routing and linked-diagram separation."""

from __future__ import annotations

import http.server
import json
import secrets
import socketserver
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path

from runnote.sync_engine import SyncEngine
from runnote.sync_room_bridge import sanitize_text_note_embeds_and_body
from runnote.vault import VaultManager
from runnote.vault_codec import extract_search_and_excerpt


class _ThreadedRelayServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class _MiniSynctoolRelay:
    """In-memory `synctool-v1` relay supporting rooms, pipes, mailboxes, and spool."""

    def __init__(self) -> None:
        self.lock = threading.Condition()
        self.rooms: dict[str, dict] = {}
        self.pipes: dict[str, dict[tuple[int, int], bytes]] = {}
        self.mailboxes: dict[str, dict] = {}
        self.spool_items: dict[str, dict] = {}
        relay_ref = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:
                return

            def _read_body(self) -> bytes:
                clen = int(self.headers.get("Content-Length") or "0")
                return self.rfile.read(clen) if clen > 0 else b""

            def _send_json(self, status: int, obj: dict) -> None:
                raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def _send_bytes(self, status: int, data: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                qs = dict(urllib.parse.parse_qsl(parsed.query))
                now_ts = int(time.time())

                if path == "/v1/ping":
                    return self._send_json(
                        200,
                        {
                            "proto_v": 1,
                            "min_proto_v": 1,
                            "max_proto_v": 1,
                            "server_version": "0.5.0",
                            "server_ts": now_ts,
                            "spool_backend": "memory",
                        },
                    )
                if path == "/v1/caps":
                    return self._send_json(
                        200,
                        {
                            "proto_v": 1,
                            "min_proto_v": 1,
                            "max_proto_v": 1,
                            "server_version": "0.5.0",
                            "server_ts": now_ts,
                            "streaming": {"enabled": True, "blocks_per_chunk": 16, "max_transport_chunk_bytes": 1_048_832},
                            "spool": {
                                "enabled": True,
                                "backend": "memory",
                                "max_item_bytes": 64 * 1024 * 1024,
                                "max_mailbox_bytes": 128 * 1024 * 1024,
                                "default_ttl_sec": 3600,
                                "max_ttl_sec": 86400,
                                "max_deposit_tokens_per_mailbox": 16,
                            },
                        },
                    )
                if path.startswith("/v1/rooms/") and path.endswith("/events"):
                    room_id = path.split("/")[3]
                    since = int(qs.get("since") or "0")
                    mode = qs.get("mode") or "poll"
                    tok = self.headers.get("X-Sync-Room-Token") or ""
                    if mode == "sse":
                        # Force client fallback to poll for deterministic local test speed
                        return self._send_json(501, {"error": {"code": "ERR_BAD_REQUEST", "message": "use poll", "retryable": True}})
                    deadline = time.monotonic() + min(1.5, float(qs.get("wait_sec") or "1"))
                    with relay_ref.lock:
                        while True:
                            room = relay_ref.rooms.get(room_id)
                            if not room:
                                return self._send_json(404, {"error": {"code": "ERR_NOT_FOUND", "message": "no room"}})
                            if tok not in (room["sender_token"], room["receiver_token"]):
                                return self._send_json(401, {"error": {"code": "ERR_AUTH_FAILED", "message": "bad token"}})
                            msgs = [m for m in room["messages"] if m["seq"] > since]
                            if msgs or room["state"] in ("closed", "burned") or time.monotonic() >= deadline:
                                return self._send_json(
                                    200,
                                    {
                                        "state": room["state"],
                                        "seq": room["seq"],
                                        "messages": msgs,
                                        "reason": room["reason"],
                                    },
                                )
                            relay_ref.lock.wait(timeout=0.1)

                if (path.startswith("/v1/pipe/") or path.startswith("/v1/pipes/")) and "/parts/" in path and "/chunks/" in path:
                    parts = path.split("/")
                    pipe_id, part_id, chunk_idx = parts[3], int(parts[5]), int(parts[7])
                    deadline = time.monotonic() + 5.0
                    with relay_ref.lock:
                        while True:
                            chunk = relay_ref.pipes.get(pipe_id, {}).get((part_id, chunk_idx))
                            if chunk is not None:
                                return self._send_bytes(200, chunk)
                            if time.monotonic() >= deadline:
                                return self._send_json(404, {"error": {"code": "ERR_NOT_FOUND", "message": "chunk timeout"}})
                            relay_ref.lock.wait(timeout=0.05)

                if path.startswith("/v1/mailboxes/") and path.endswith("/items"):
                    mb_id = path.split("/")[3]
                    with relay_ref.lock:
                        mb = relay_ref.mailboxes.get(mb_id, {"items": []})
                        items = [
                            {
                                "item_id": it["item_id"],
                                "created_at": it["created_at"],
                                "expires_at": it["expires_at"],
                                "total_bytes": it["total_bytes"],
                                "sealed_header": it["sealed_header"],
                                "parts": it["parts"],
                            }
                            for it in mb.get("items", [])
                            if it.get("committed")
                        ]
                    return self._send_json(200, {"items": items})

                if path.startswith("/v1/spool/") and "/parts/" in path and "/chunks/" in path:
                    segs = path.split("/")
                    item_id, part_id, chunk_idx = segs[3], int(segs[5]), int(segs[7])
                    with relay_ref.lock:
                        it = relay_ref.spool_items.get(item_id)
                        chunk = (it or {}).get("chunks", {}).get((part_id, chunk_idx))
                    if chunk is None:
                        return self._send_json(404, {"error": {"code": "ERR_NOT_FOUND", "message": "no spool chunk"}})
                    return self._send_bytes(200, chunk)

                return self._send_json(404, {"error": {"code": "ERR_NOT_FOUND", "message": path}})

            def do_PUT(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                body = self._read_body()

                if (path.startswith("/v1/pipe/") or path.startswith("/v1/pipes/")) and "/parts/" in path and "/chunks/" in path:
                    segs = path.split("/")
                    pipe_id, part_id, chunk_idx = segs[3], int(segs[5]), int(segs[7])
                    with relay_ref.lock:
                        relay_ref.pipes.setdefault(pipe_id, {})[(part_id, chunk_idx)] = body
                        relay_ref.lock.notify_all()
                    return self._send_json(200, {"ok": True})

                if path.startswith("/v1/mailboxes/") and len(path.split("/")) == 4:
                    mb_id = path.split("/")[3]
                    req = json.loads(body.decode("utf-8")) if body else {}
                    with relay_ref.lock:
                        mb = relay_ref.mailboxes.setdefault(mb_id, {"auth_pk": "", "tokens": {}, "items": []})
                        mb["auth_pk"] = req.get("auth_pk_b64") or ""
                        for sp in req.get("deposit_tokens") or []:
                            mb["tokens"][sp["token_id"]] = sp["token_hash_hex"]
                        cnt = len(mb["tokens"])
                    return self._send_json(200, {"mailbox_id": mb_id, "registered": True, "deposit_token_count": cnt})

                if path.startswith("/v1/spool/") and "/parts/" in path and "/chunks/" in path:
                    segs = path.split("/")
                    item_id, part_id, chunk_idx = segs[3], int(segs[5]), int(segs[7])
                    with relay_ref.lock:
                        it = relay_ref.spool_items.get(item_id)
                        if not it:
                            return self._send_json(404, {"error": {"code": "ERR_NOT_FOUND", "message": "no item"}})
                        it["chunks"][(part_id, chunk_idx)] = body
                    return self._send_json(200, {"ok": True})

                return self._send_json(404, {"error": {"code": "ERR_NOT_FOUND", "message": path}})

            def do_POST(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                body = self._read_body()
                req = json.loads(body.decode("utf-8")) if body else {}
                now_ts = int(time.time())

                if path == "/v1/rooms":
                    room_id = req["room_id"]
                    pipe_id = f"pipe_{secrets.token_hex(8)}"
                    s_tok = f"st_{secrets.token_hex(12)}"
                    msgs = []
                    seq = 0
                    if req.get("initial_msg_b64"):
                        seq = 1
                        msgs.append({"seq": 1, "from": "sender", "kind": "handshake", "msg_b64": req["initial_msg_b64"]})
                    with relay_ref.lock:
                        relay_ref.rooms[room_id] = {
                            "room_id": room_id,
                            "pipe_id": pipe_id,
                            "sender_token": s_tok,
                            "receiver_token": "",
                            "joined": False,
                            "expires_at": now_ts + int(req.get("ttl_sec") or 300),
                            "seq": seq,
                            "state": "open",
                            "reason": "",
                            "messages": msgs,
                        }
                        relay_ref.pipes[pipe_id] = {}
                        relay_ref.lock.notify_all()
                    return self._send_json(
                        200,
                        {
                            "room_id": room_id,
                            "pipe_id": pipe_id,
                            "sender_token": s_tok,
                            "expires_at": now_ts + 300,
                            "seq": seq,
                        },
                    )

                if path.startswith("/v1/rooms/") and path.endswith("/join"):
                    room_id = path.split("/")[3]
                    with relay_ref.lock:
                        room = relay_ref.rooms.get(room_id)
                        if not room:
                            return self._send_json(404, {"error": {"code": "ERR_NOT_FOUND", "message": "room not found"}})
                        if room["joined"] or room["state"] != "open":
                            return self._send_json(410, {"error": {"code": "ERR_ROOM_BURNED", "message": "already joined"}})
                        room["joined"] = True
                        r_tok = f"rt_{secrets.token_hex(12)}"
                        room["receiver_token"] = r_tok
                        resp = {
                            "room_id": room_id,
                            "pipe_id": room["pipe_id"],
                            "receiver_token": r_tok,
                            "expires_at": room["expires_at"],
                            "seq": room["seq"],
                            "messages": list(room["messages"]),
                        }
                        relay_ref.lock.notify_all()
                    return self._send_json(200, resp)

                if path.startswith("/v1/rooms/") and path.endswith("/messages"):
                    room_id = path.split("/")[3]
                    tok = self.headers.get("X-Sync-Room-Token") or ""
                    with relay_ref.lock:
                        room = relay_ref.rooms.get(room_id)
                        if not room or room["state"] != "open":
                            return self._send_json(410, {"error": {"code": "ERR_ROOM_BURNED", "message": "closed"}})
                        role = "sender" if tok == room["sender_token"] else ("receiver" if tok == room["receiver_token"] else "")
                        if not role:
                            return self._send_json(401, {"error": {"code": "ERR_AUTH_FAILED", "message": "bad token"}})
                        room["seq"] += 1
                        seq = room["seq"]
                        room["messages"].append(
                            {"seq": seq, "from": role, "kind": req.get("kind") or "handshake", "msg_b64": req["msg_b64"]}
                        )
                        relay_ref.lock.notify_all()
                    return self._send_json(200, {"seq": seq})

                if path.startswith("/v1/rooms/") and path.endswith("/close"):
                    room_id = path.split("/")[3]
                    with relay_ref.lock:
                        room = relay_ref.rooms.get(room_id)
                        if room:
                            reason = str(req.get("reason") or "closed")
                            room["reason"] = reason
                            room["state"] = "burned" if reason in ("verify_failed", "rejected") else "closed"
                            relay_ref.lock.notify_all()
                    return self._send_json(200, {"ok": True})

                if path.startswith("/v1/mailboxes/") and path.endswith("/deposit-tokens"):
                    mb_id = path.split("/")[3]
                    with relay_ref.lock:
                        mb = relay_ref.mailboxes.setdefault(mb_id, {"auth_pk": "", "tokens": {}, "items": []})
                        mb["tokens"][req["token_id"]] = req["token_hash_hex"]
                    return self._send_json(200, {"ok": True})

                if path in ("/v1/spool/init", "/v1/spool/items"):
                    item_id = f"it_{secrets.token_hex(8)}"
                    up_tok = f"ut_{secrets.token_hex(12)}"
                    mb_id = req["mailbox_id"]
                    with relay_ref.lock:
                        it = {
                            "item_id": item_id,
                            "mailbox_id": mb_id,
                            "upload_token": up_tok,
                            "created_at": now_ts,
                            "expires_at": now_ts + 3600,
                            "total_bytes": int(req.get("declared_total_bytes") or 0),
                            "sealed_header": req["sealed_header"],
                            "parts": req.get("parts") or [],
                            "chunks": {},
                            "committed": False,
                        }
                        relay_ref.spool_items[item_id] = it
                        relay_ref.mailboxes.setdefault(mb_id, {"auth_pk": "", "tokens": {}, "items": []})["items"].append(it)
                    return self._send_json(200, {"item_id": item_id, "upload_token": up_tok, "expires_at": now_ts + 3600})

                if path.startswith("/v1/spool/") and path.endswith("/commit"):
                    item_id = path.split("/")[3]
                    with relay_ref.lock:
                        if item_id in relay_ref.spool_items:
                            relay_ref.spool_items[item_id]["committed"] = True
                    return self._send_json(200, {"expires_at": now_ts + 3600})

                if path.startswith("/v1/spool/") and path.endswith("/ack"):
                    item_id = path.split("/")[3]
                    with relay_ref.lock:
                        it = relay_ref.spool_items.pop(item_id, None)
                        if it:
                            mb = relay_ref.mailboxes.get(it["mailbox_id"])
                            if mb:
                                mb["items"] = [x for x in mb["items"] if x["item_id"] != item_id]
                    return self._send_json(200, {"ok": True})

                return self._send_json(404, {"error": {"code": "ERR_NOT_FOUND", "message": path}})

            def do_DELETE(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                if path.startswith("/v1/spool/") and len(path.split("/")) == 4:
                    item_id = path.split("/")[3]
                    with relay_ref.lock:
                        it = relay_ref.spool_items.pop(item_id, None)
                        if it:
                            mb = relay_ref.mailboxes.get(it["mailbox_id"])
                            if mb:
                                mb["items"] = [x for x in mb["items"] if x["item_id"] != item_id]
                    return self._send_json(200, {"ok": True})
                if path.startswith("/v1/mailboxes/") and "/items/" in path:
                    segs = path.split("/")
                    mb_id, item_id = segs[3], segs[5]
                    with relay_ref.lock:
                        relay_ref.spool_items.pop(item_id, None)
                        mb = relay_ref.mailboxes.get(mb_id)
                        if mb:
                            mb["items"] = [x for x in mb["items"] if x["item_id"] != item_id]
                    return self._send_json(200, {"ok": True})
                if path.startswith("/v1/mailboxes/") and "/deposit-tokens/" in path:
                    segs = path.split("/")
                    mb_id, tok_id = segs[3], segs[5]
                    with relay_ref.lock:
                        mb = relay_ref.mailboxes.get(mb_id)
                        if mb:
                            mb["tokens"].pop(tok_id, None)
                    return self._send_json(200, {"ok": True})
                return self._send_json(200, {"ok": True})

        self.server = _ThreadedRelayServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        self.access_key = "K" * 36
        origin_esc = urllib.parse.quote(f"http://127.0.0.1:{self.port}", safe="")
        self.relay_uri = f"synctool://relay?v=1&u={origin_esc}#k={self.access_key}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class V301FixesTests(unittest.TestCase):
    def test_sanitize_legacy_photo_embed_and_polluted_diagram_footer(self) -> None:
        aid = "7bbe294136a0c06097d5a518d976c9db29170617f0ea7643f10a56d2286017bb"
        polluted_content = {
            "html": (
                f'<p><br></p><figure class="rn-image-block" data-asset-id="{aid}">'
                f'<img data-asset-id="{aid}" alt="图片" /></figure>'
                "<hr /><h2>关联图示</h2><ul><li>[未命名图示](runnote://note/undefined) (undefined)</li></ul>"
            ),
            "markdown": (
                f"![图片](asset://{aid})\n\n---\n\n## 关联图示\n\n"
                "- [未命名图示](runnote://note/undefined) (undefined)\n"
            ),
            "embeds": [{"assetId": aid, "mime": "image/jpeg", "name": "image"}],
        }
        cleaned = sanitize_text_note_embeds_and_body(polluted_content)
        self.assertEqual(cleaned["embeds"], [])
        self.assertNotIn("runnote://note/undefined", cleaned["markdown"])
        self.assertNotIn("关联图示", cleaned["markdown"])
        self.assertNotIn("runnote://note/undefined", cleaned["html"])
        self.assertIn(f"asset://{aid}", cleaned["markdown"])

        # Excerpt for an image-only note shows clean `[图片 · 1张]` instead of raw markdown
        _, excerpt = extract_search_and_excerpt({"type": "text", "content": cleaned})
        self.assertEqual(excerpt, "[图片 · 1张]")

        # Real linked diagram embeds (`sourceNoteId`) remain intact
        diagram_content = {
            "html": "<p>正文</p>",
            "markdown": "正文",
            "embeds": [
                {
                    "id": "emb-1",
                    "sourceNoteId": "topo-note-01",
                    "type": "topology",
                    "title": "核心机房拓扑",
                    "assetId": aid,
                }
            ],
        }
        kept = sanitize_text_note_embeds_and_body(diagram_content)
        self.assertEqual(len(kept["embeds"]), 1)
        self.assertEqual(kept["embeds"][0]["sourceNoteId"], "topo-note-01")
        self.assertEqual(kept["embeds"][0]["type"], "topology")

    def test_live_bare_room_code_cross_routing_pair_and_oneshot(self) -> None:
        relay = _MiniSynctoolRelay()
        tmp_a = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        tmp_b = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        vault_a = VaultManager(tmp_a.name)
        vault_b = VaultManager(tmp_b.name)
        vault_a.init_vault("local")
        vault_b.init_vault("local")
        eng_a = SyncEngine(vault_a)
        eng_b = SyncEngine(vault_b)
        if eng_a.bin_path is None or not eng_a.bin_path.is_file():
            eng_a.close()
            eng_b.close()
            tmp_a.cleanup()
            tmp_b.cleanup()
            relay.close()
            self.skipTest("synctool binary not present in vendor/")
        try:
            self.assertTrue(eng_a._init_with_relay_uri(relay.relay_uri, "办公台式机", relay_mode="custom")["ok"])
            self.assertTrue(eng_b._init_with_relay_uri(relay.relay_uri, "随身笔记本", relay_mode="custom")["ok"])

            # 1a. Strict separation: bare `pair` code rejected by `recv_oneshot` (never silently pairs!)
            offer_reject = eng_a.pair_offer(mode="sas")
            self.assertTrue(offer_reject["ok"])
            rej_recv = eng_b.recv_oneshot(offer_reject["code"])
            self.assertFalse(rej_recv["ok"])
            self.assertEqual(rej_recv.get("code"), "PURPOSE_MISMATCH")
            eng_a.pair_cancel(offer_reject["sessionId"])

            # 1b. Explicit mutual pairing: Peer A `pair_offer(sas)` + Peer B `pair_accept(code)`
            offer = eng_a.pair_offer(mode="sas")
            self.assertTrue(offer["ok"], f"pair_offer failed: {offer}")
            pair_code = offer["code"]
            self.assertEqual(len(pair_code.replace("-", "")), 8)

            recv_started = eng_b.pair_accept(pair_code)
            self.assertTrue(recv_started["ok"], f"pair_accept rejected pair code: {recv_started}")
            self.assertEqual(recv_started["kind"], "pair_accept")

            # Wait for both sides to reach `awaiting_sas` with identical 6-digit SAS
            sas_b = ""
            for _ in range(80):
                pb = eng_b.pair_poll(recv_started["sessionId"])
                pa = eng_a.pair_poll(offer["sessionId"])
                if pb.get("sas") and pa.get("state") == "awaiting_sas":
                    sas_b = pb["sas"]
                    break
                time.sleep(0.05)
            self.assertEqual(len(sas_b), 6, f"Responder SAS never arrived: pb={pb}, pa={pa}")

            # Peer A confirms the 6-digit SAS shown on Peer B (Peer B requires zero extra clicks!)
            confirm_res = eng_a.pair_confirm_sas(offer["sessionId"], sas_b)
            self.assertTrue(confirm_res["ok"], f"pair_confirm_sas failed: {confirm_res}")

            for _ in range(80):
                pa = eng_a.pair_poll(offer["sessionId"])
                pb = eng_b.pair_poll(recv_started["sessionId"])
                if pa.get("state") == "paired" and pb.get("state") == "paired":
                    break
                time.sleep(0.05)
            self.assertEqual(pa.get("state"), "paired", f"Initiator did not pair: {pa}")
            self.assertEqual(pb.get("state"), "paired", f"Responder did not pair: {pb}")

            # Verify post-pair direct spool `send_note` (`send --to`) works end-to-end against Peer B's registered mailbox!
            note1, _ = vault_a.create_note(
                {"type": "text", "title": "直连同步验证", "content": {"html": "<p>配对后免输码直推</p>", "markdown": "配对后免输码直推", "embeds": []}}
            )
            devs_a = eng_a.list_devices()["devices"]
            self.assertEqual(len(devs_a), 1)
            direct_res = eng_a.send_note(devs_a[0]["id"], note1["id"])
            self.assertTrue(direct_res["ok"], f"Post-pair direct send failed: {direct_res}")

            pulled = eng_b.pull_inbox()
            self.assertTrue(pulled["ok"], f"pull_inbox failed: {pulled}")
            self.assertEqual(pulled["count"], 1)
            self.assertEqual(vault_b.get_note(note1["id"])["title"], "直连同步验证")

            # 2. Strict separation for `send_oneshot(mode="sas")`: rejected by `pair_accept`, accepted by `recv_oneshot`!
            note2, _ = vault_a.create_note(
                {"type": "text", "title": "单次配对码笔记", "content": {"html": "<p>输匹配码也能发</p>", "markdown": "输匹配码也能发", "embeds": []}}
            )
            os_rej_offer = eng_a.send_oneshot(note2["id"], mode="sas")
            self.assertTrue(os_rej_offer["ok"])
            rej_pair = eng_b.pair_accept(os_rej_offer["code"])
            self.assertFalse(rej_pair["ok"])
            self.assertEqual(rej_pair.get("code"), "PURPOSE_MISMATCH")
            eng_a.pair_cancel(os_rej_offer["sessionId"])

            os_offer = eng_a.send_oneshot(note2["id"], mode="sas")
            self.assertTrue(os_offer["ok"], f"send_oneshot failed: {os_offer}")
            os_code = os_offer["code"]

            os_accept = eng_b.recv_oneshot(os_code)
            self.assertTrue(os_accept["ok"], f"recv_oneshot rejected oneshot code: {os_accept}")
            self.assertEqual(os_accept["kind"], "recv")

            os_sas = ""
            for _ in range(80):
                pb2 = eng_b.pair_poll(os_accept["sessionId"])
                pa2 = eng_a.pair_poll(os_offer["sessionId"])
                if pb2.get("sas") and pa2.get("state") == "awaiting_sas":
                    os_sas = pb2["sas"]
                    break
                time.sleep(0.05)
            self.assertEqual(len(os_sas), 6, f"Oneshot SAS never arrived: pb2={pb2}, pa2={pa2}")

            self.assertTrue(eng_a.pair_confirm_sas(os_offer["sessionId"], os_sas)["ok"])
            for _ in range(100):
                pa2 = eng_a.pair_poll(os_offer["sessionId"])
                pb2 = eng_b.pair_poll(os_accept["sessionId"])
                if pa2.get("state") == "sent" and pb2.get("state") == "received":
                    break
                time.sleep(0.05)
            self.assertEqual(pa2.get("state"), "sent", f"Oneshot sender state: {pa2}")
            self.assertEqual(pb2.get("state"), "received", f"Oneshot receiver state: {pb2}")
            self.assertEqual(vault_b.get_note(note2["id"])["title"], "单次配对码笔记")
        finally:
            eng_a.close()
            eng_b.close()
            tmp_a.cleanup()
            tmp_b.cleanup()
            relay.close()


if __name__ == "__main__":
    unittest.main()
