"""Unit & integration tests for runnote.sync_engine (`yellowdking/synctool` integration)."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runnote.api import RunNoteApi
from runnote.sync_engine import (
    SYNCTOOL_APP_ID,
    SYNCTOOL_SCHEMA,
    SyncEngine,
    _unseal_builtin_relay_uri,
    default_device_label,
    detect_pair_input_purpose,
    encode_qr_matrix,
    extract_pair_input,
    extract_relay_uri,
    find_synctool_binary,
    generate_qr_svg,
    parse_ndjson_output,
    redact_secrets,
)
from runnote.vault import VaultManager

FAST_KDF = {"algorithm": "argon2id", "memory_cost": 8192, "iterations": 1, "lanes": 1, "key_len": 32}

# 1x1 transparent PNG
SAMPLE_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
SAMPLE_PNG_DATA_URL = f"data:image/png;base64,{SAMPLE_PNG_B64}"


class _SyncVaultWrapper:
    """Wraps VaultManager and guarantees save_sync_state/load_sync_state/create_note_snapshot for tests."""

    def __init__(self, vault: VaultManager):
        self._v = vault
        self._mem_sync_blob: bytes | None = None
        self.snapshots: list[tuple[str, str]] = []

    def __getattr__(self, name: str):
        return getattr(self._v, name)

    @property
    def is_unlocked(self) -> bool:
        return self._v.is_unlocked

    def save_sync_state(self, blob: bytes) -> None:
        if hasattr(self._v, "save_sync_state"):
            self._v.save_sync_state(blob)
        else:
            self._mem_sync_blob = bytes(blob)

    def load_sync_state(self) -> bytes | None:
        if hasattr(self._v, "load_sync_state"):
            return self._v.load_sync_state()
        return self._mem_sync_blob

    def create_note_snapshot(self, note_id: str, label: str = "") -> dict:
        self.snapshots.append((note_id, label))
        if hasattr(self._v, "create_note_snapshot"):
            return self._v.create_note_snapshot(note_id, label=label)
        return {"id": "snap-1", "label": label}


class TestQRAndHelpers(unittest.TestCase):
    def test_parse_ndjson_output(self) -> None:
        raw = "\n".join(
            [
                "",
                "not json noise",
                json.dumps({"type": "event", "event": "transfer_progress", "bytes_done": 100}),
                json.dumps({"type": "result", "data": {"mode": "spool", "msg_id": "abc"}}),
            ]
        )
        events, result, err = parse_ndjson_output(raw)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"], "transfer_progress")
        self.assertEqual(result, {"mode": "spool", "msg_id": "abc"})
        self.assertIsNone(err)

        raw_err = json.dumps({"type": "error", "error": {"code": "ERR_SAS_MISMATCH", "message": "bad sas"}})
        _, res2, err2 = parse_ndjson_output(raw_err)
        self.assertIsNone(res2)
        self.assertEqual(err2["code"], "ERR_SAS_MISMATCH")

    def test_redact_secrets(self) -> None:
        s1 = "failed connecting synctool://relay?url=https://r.example.com#k=mySuperSecret123 here"
        out1 = redact_secrets(s1)
        self.assertNotIn("mySuperSecret123", out1)
        self.assertIn("#[REDACTED]", out1)

        s2 = "bad pair synctool://pair?r=ABCD1234&m=1#s=topSecretOOB999"
        out2 = redact_secrets(s2)
        self.assertNotIn("topSecretOOB999", out2)
        self.assertIn("#[REDACTED]", out2)

    def test_qr_encoder_and_svg_multiple_versions(self) -> None:
        samples = [
            "ABCD-1234",  # V1
            "synctool://pair?r=7K3M9P2Q&m=1#s=abcdefghijklmnopqrstuvwxyz012345",  # V4..V6
            "synctool://pair?r=7K3M9P2Q&m=1&relay=https%3A%2F%2Frelay.example.com%3A8443&pin=sha256%3A0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef#s=0123456789abcdef0123456789abcdef&k=99887766554433221100aabbccddeeff",  # V10+ (16-bit char count + version info)
        ]
        for text in samples:
            grid = encode_qr_matrix(text)
            n = len(grid)
            self.assertEqual((n - 17) % 4, 0)
            self.assertTrue(all(len(row) == n for row in grid))
            # Top-left finder pattern outer ring is dark, separator is light
            self.assertTrue(grid[0][0] and grid[0][6] and grid[6][0] and grid[3][3])
            self.assertFalse(grid[0][7] or grid[7][0])
            # Timing pattern alternates along row 6
            self.assertTrue(grid[6][8])
            self.assertFalse(grid[6][9])
            # SVG rendering
            svg = generate_qr_svg(text)
            self.assertTrue(svg.startswith("<svg "))
            self.assertTrue(svg.endswith("</svg>"))
            self.assertIn('rx="1.4"', svg)

    def test_qr_reed_solomon_codeword_integrity(self) -> None:
        from runnote.sync_engine import _GF_EXP, _gf_mul, _rs_remainder

        data = [0x40, 0xD2, 0x75, 0x47, 0x76, 0x17, 0x32, 0x06, 0x27, 0x26, 0x96, 0xC6, 0xC6, 0x96, 0x70, 0xEC]
        ec = _rs_remainder(data, 10)
        codeword = data + ec
        # Evaluating the codeword polynomial at alpha^0 .. alpha^9 MUST yield 0 (exact ISO 18004 RS check)
        for root_idx in range(10):
            alpha = _GF_EXP[root_idx]
            val = 0
            for b in codeword:
                val = _gf_mul(val, alpha) ^ b
            self.assertEqual(val, 0, f"RS syndrome non-zero at root {root_idx}")

    def test_builtin_relay_sealed_zero_plaintext(self) -> None:
        from runnote.qr_codec import unseal_cn_builtin_relay_uri
        from runnote.sync_engine import _has_builtin_relay

        self.assertEqual(_unseal_builtin_relay_uri(), "")
        self.assertTrue(_has_builtin_relay())
        cn_uri = unseal_cn_builtin_relay_uri()
        self.assertTrue(cn_uri.startswith("synctool://relay?"), "missing relay scheme")
        self.assertTrue("&pin=" in cn_uri and "#k=" in cn_uri, "missing pin or access key")

        cn_host = ".".join(("62", "234", "66", "51"))
        scrubbed = redact_secrets(f"err connecting {cn_uri} or https://{cn_host}:36125")
        self.assertNotIn(cn_host, scrubbed)

        src = (ROOT / "runnote" / "sync_engine.py").read_text(encoding="utf-8")
        secret_key = cn_uri.split("#k=", 1)[1]
        self.assertFalse(secret_key in src, "access key leaked in source")
        self.assertFalse("synctool://relay?v=" in src, "plaintext relay URI leaked in source")

    def test_extract_relay_uri_and_pair_input_tolerance(self) -> None:
        clean = "synctool://relay?v=1&u=https%3A%2F%2F1.2.3.4%3A54843&pin=abcdef#k=myKey_123"
        variants = [
            f"  {clean}\n",
            f"'{clean}'",
            f'"{clean}"',
            f"`{clean}`",
            f"<{clean}>",
            f"echo '{clean}' | synctool init --stdin",
            f'Relay URI:\n  "{clean}";\n',
        ]
        for raw in variants:
            self.assertEqual(extract_relay_uri(raw), clean, f"failed for {raw!r}")

        self.assertEqual(extract_relay_uri(""), "")
        self.assertEqual(extract_relay_uri("https://example.com:54843"), "")
        self.assertEqual(extract_relay_uri("docker run bbplin/synctool:latest"), "")

        pair_clean = "synctool://pair?r=7K3M9P2Q&m=1#s=secretToken123"
        self.assertEqual(extract_pair_input(f"  '{pair_clean}'  "), pair_clean)
        self.assertEqual(extract_pair_input(f"pair accept \"{pair_clean}\""), pair_clean)
        self.assertEqual(extract_pair_input("  `7K3M-9P2Q` \n"), "7K3M-9P2Q")

        oneshot_uri = "synctool://oneshot?r=7K3M9P2Q&m=1&v=1#s=secretToken123"
        norm_os, purp_os = detect_pair_input_purpose(f"  '{oneshot_uri}' ")
        self.assertEqual(purp_os, "oneshot")
        self.assertTrue(norm_os.startswith("synctool://pair?"))
        self.assertIn("p=oneshot", norm_os)

        pair_p_os = "synctool://pair?r=7K3M9P2Q&m=1&p=oneshot&v=1#s=secretToken123"
        self.assertEqual(detect_pair_input_purpose(pair_p_os), (pair_p_os, "oneshot"))

        pair_p_pair = "synctool://pair?r=7K3M9P2Q&m=1&p=pair&v=1#s=secretToken123"
        self.assertEqual(detect_pair_input_purpose(pair_p_pair), (pair_p_pair, "pair"))
        self.assertEqual(detect_pair_input_purpose("7K3M-9P2Q"), ("7K3M-9P2Q", ""))

    def test_qr_version11_234b_pair_uri_alignment_and_full_decode(self) -> None:
        from runnote.sync_engine import _GF_EXP, _QR_ALIGN_COORDS, _QR_M_SPECS, _gf_mul

        pair_uri_234 = (
            "synctool://pair?r=9PX20WKQ&m=1&p=pair&v=1"
            "&u=https%3A%2F%2F203.0.113.114%3A54843"
            "&pin=f7757f3863cfd16d6f3c92c36d48d12fc500058f42a8946987056f6263335da8"
            "&exp=1796108271"
            "#s=0123456789abcdefghijkl"
            "&k=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopq"
        )
        self.assertEqual(len(pair_uri_234), 234)
        grid = encode_qr_matrix(pair_uri_234)
        n = len(grid)
        version = (n - 17) // 4
        self.assertEqual(version, 11)
        self.assertEqual(n, 61)

        # Verify ALL 6 non-finder alignment patterns (including (6, 30) and (30, 6) on timing lines!)
        coords = _QR_ALIGN_COORDS[version]
        for r0 in coords:
            for c0 in coords:
                if (r0 <= 8 and c0 <= 8) or (r0 <= 8 and c0 >= n - 9) or (r0 >= n - 9 and c0 <= 8):
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        want_dark = max(abs(dr), abs(dc)) != 1
                        self.assertEqual(
                            grid[r0 + dr][c0 + dc],
                            want_dark,
                            f"alignment pattern broken at center=({r0},{c0}) offset=({dr},{dc})",
                        )

        # Extract format bits from top-left around finder -> unmask -> verify RS syndromes & payload
        fmt_bits = 0
        positions = [
            (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
            (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
        ]
        for i, (r, c) in enumerate(positions):
            if grid[r][c]:
                fmt_bits |= 1 << (14 - i)
        unmasked_fmt = fmt_bits ^ 0x5412
        mask_id = (unmasked_fmt >> 10) & 0x07

        # Reconstruct function mask
        is_func = [[False] * n for _ in range(n)]
        for i in range(n):
            is_func[6][i] = True
            is_func[i][6] = True
        for fr, fc in ((0, 0), (0, n - 7), (n - 7, 0)):
            for dr in range(-1, 8):
                for dc in range(-1, 8):
                    if 0 <= fr + dr < n and 0 <= fc + dc < n:
                        is_func[fr + dr][fc + dc] = True
        for r0 in coords:
            for c0 in coords:
                if (r0 <= 8 and c0 <= 8) or (r0 <= 8 and c0 >= n - 9) or (r0 >= n - 9 and c0 <= 8):
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        is_func[r0 + dr][c0 + dc] = True
        for i in range(9):
            is_func[8][i] = True
            is_func[i][8] = True
        for i in range(8):
            is_func[8][n - 1 - i] = True
        for i in range(7):
            is_func[n - 1 - i][8] = True
        is_func[4 * version + 9][8] = True
        for i in range(18):
            a = n - 11 + (i % 3)
            b = i // 3
            is_func[a][b] = True
            is_func[b][a] = True

        def _mask_cond(m: int, r: int, c: int) -> bool:
            return (
                (r + c) % 2 == 0 if m == 0 else
                r % 2 == 0 if m == 1 else
                c % 3 == 0 if m == 2 else
                (r + c) % 3 == 0 if m == 3 else
                (r // 2 + c // 3) % 2 == 0 if m == 4 else
                (r * c) % 2 + (r * c) % 3 == 0 if m == 5 else
                ((r * c) % 2 + (r * c) % 3) % 2 == 0 if m == 6 else
                ((r + c) % 2 + (r * c) % 3) % 2 == 0
            )

        raw_bits: list[int] = []
        upward = True
        col = n - 1
        while col >= 1:
            if col == 6:
                col -= 1
            rows = range(n - 1, -1, -1) if upward else range(n)
            for row in rows:
                for dc in (0, -1):
                    c = col + dc
                    if not is_func[row][c]:
                        val = grid[row][c] ^ _mask_cond(mask_id, row, c)
                        raw_bits.append(1 if val else 0)
            upward = not upward
            col -= 2

        total_cw, ec_len, g1_b, g1_d, g2_b, g2_d = _QR_M_SPECS[version]
        codewords = [
            sum(raw_bits[i + k] << (7 - k) for k in range(8))
            for i in range(0, total_cw * 8, 8)
        ]

        # De-interleave data & EC blocks and verify every RS block syndrome == 0
        num_blocks = g1_b + g2_b
        block_sizes = [g1_d] * g1_b + [g2_d] * g2_b
        data_blocks: list[list[int]] = [[] for _ in range(num_blocks)]
        idx = 0
        for col_i in range(max(block_sizes)):
            for b_i in range(num_blocks):
                if col_i < block_sizes[b_i]:
                    data_blocks[b_i].append(codewords[idx])
                    idx += 1
        ec_blocks: list[list[int]] = [[] for _ in range(num_blocks)]
        for _ in range(ec_len):
            for b_i in range(num_blocks):
                ec_blocks[b_i].append(codewords[idx])
                idx += 1

        for b_i in range(num_blocks):
            full_blk = data_blocks[b_i] + ec_blocks[b_i]
            for root_idx in range(ec_len):
                alpha = _GF_EXP[root_idx]
                syn = 0
                for byte_val in full_blk:
                    syn = _gf_mul(syn, alpha) ^ byte_val
                self.assertEqual(syn, 0, f"RS syndrome non-zero in block {b_i} root {root_idx}")

        stream_bytes = [b for blk in data_blocks for b in blk]
        stream_bits = [(b >> s) & 1 for b in stream_bytes for s in range(7, -1, -1)]
        mode_ind = sum(stream_bits[i] << (3 - i) for i in range(4))
        self.assertEqual(mode_ind, 0b0100)
        char_len = sum(stream_bits[4 + i] << (15 - i) for i in range(16))
        self.assertEqual(char_len, 234)
        decoded_bytes = bytes(
            sum(stream_bits[20 + i * 8 + k] << (7 - k) for k in range(8))
            for i in range(char_len)
        )
        self.assertEqual(decoded_bytes.decode("utf-8"), pair_uri_234)


class TestSyncEngineMocked(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.vault_raw = VaultManager(Path(self._tmp.name) / "RunNoteData", kdf_params=FAST_KDF)
        self.vault_raw.init_vault(mode="password", password="test-password-1234")
        self.vault = _SyncVaultWrapper(self.vault_raw)
        self.fake_bin = Path(self._tmp.name) / "synctool.exe"
        self.fake_bin.write_bytes(b"fake")
        self.engine = SyncEngine(self.vault, bin_path=self.fake_bin)

    def tearDown(self) -> None:
        self.engine.close()
        self._tmp.cleanup()

    def _seed_keystore(
        self,
        *,
        relay_mode: str = "custom",
        label: str = "润记 Windows",
        devices: dict | None = None,
    ) -> Path:
        cfg_dir = self.engine._ensure_hydrated()
        (cfg_dir / "keystore.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "master_seed_b64u": "SEED_TEST",
                    "local_label": label,
                    "relays": {
                        "r1": {
                            "relay_id": "r1",
                            "endpoint": "https://relay.example:443",
                            "is_default": True,
                        }
                    },
                    "devices": devices or {},
                }
            ),
            encoding="utf-8",
        )
        self.engine._write_sync_meta(
            cfg_dir,
            {"relayMode": relay_mode, "deviceLabel": label, "deviceId": "a" * 32},
        )
        self.engine._persist_state()
        return cfg_dir

    def test_builtin_default_relay_lifecycle_and_api(self) -> None:
        from runnote.qr_codec import unseal_cn_builtin_relay_uri

        cn_code = "".join(map(chr, (49, 48, 48, 49, 120, 120, 98, 111, 120)))
        cn_uri = unseal_cn_builtin_relay_uri()

        # 1. Fresh vault: pure local get_status() reports official default relay, disabled by default (默认不通，测试也不通)
        with mock.patch("runnote.sync_engine.subprocess.run") as run_mock:
            st = self.engine.get_status()
            self.assertTrue(st["ok"])
            self.assertTrue(st["available"])
            self.assertTrue(st["configured"])
            self.assertEqual(st["relayMode"], "builtin")
            self.assertTrue(st["hasBuiltinRelay"])
            self.assertEqual(st["deviceLabel"], default_device_label())
            self.assertEqual(st["statusText"], "未配置中继")
            self.assertEqual(st["relayHost"], "")

            chk = self.engine.check_inbox()
            self.assertEqual(chk, {"ok": True, "count": 0, "items": []})
            p_def = self.engine.ping()
            self.assertEqual(p_def, {"ok": False, "code": "RELAY_DISABLED", "error": "连接失败"})
            self.assertEqual(self.engine.pair_offer("qr"), {"ok": False, "code": "RELAY_DISABLED", "error": "连接失败"})
            self.assertEqual(self.engine.pair_accept("ABCD-1234"), {"ok": False, "code": "RELAY_DISABLED", "error": "连接失败"})
            self.assertEqual(self.engine.pull_inbox(), {"ok": False, "code": "RELAY_DISABLED", "error": "连接失败"})
            run_mock.assert_not_called()

        # 2. 7-tap + passcode unlocks builtin_cn and initializes sealed CN relay via stdin
        seen_calls: list[tuple[list[str], str | None]] = []

        def fake_cli(cmd, *, input=None, env=None, **kwargs):
            seen_calls.append((list(cmd), input))
            cfg_dir = Path(env["SYNCTOOL_CONFIG"])
            if "init" in cmd:
                lbl = cmd[cmd.index("--label") + 1] if "--label" in cmd else default_device_label()
                ep = "https://custom.example:8443" if (input and "custom.example" in input) else "https://cn.example:36125"
                (cfg_dir / "keystore.json").write_text(
                    json.dumps(
                        {
                            "version": 1,
                            "master_seed_b64u": "SEED_X",
                            "local_label": lbl,
                            "relays": {"r1": {"relay_id": "r1", "endpoint": ep, "is_default": True}},
                            "devices": {},
                        }
                    ),
                    encoding="utf-8",
                )
                out = json.dumps(
                    {
                        "type": "result",
                        "data": {"device_id": "f" * 32, "label": lbl, "endpoint": ep, "rtt_ms": 55},
                    }
                )
            elif "ping" in cmd:
                out = json.dumps({"type": "result", "data": {"rtt_ms": 39}})
            else:
                out = json.dumps({"type": "result", "data": {}})
            return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli):
            ok_cn = self.engine.use_cn_relay(cn_code, device_label="主力电脑")
            self.assertTrue(ok_cn["ok"])
            self.assertEqual(ok_cn["relayMode"], "builtin_cn")
            self.assertEqual(ok_cn["status"]["statusText"], "官方默认中继")
            self.assertEqual(len(seen_calls), 1)
            self.assertIn("init", seen_calls[0][0])
            self.assertIn("--stdin", seen_calls[0][0])
            self.assertNotIn("synctool://", " ".join(seen_calls[0][0]))
            self.assertEqual(seen_calls[0][1], cn_uri + "\n")

            # Ping in builtin_cn succeeds directly
            p2 = self.engine.ping()
            self.assertTrue(p2["ok"])
            self.assertEqual(p2["latencyMs"], 39)
            self.assertIn("ping", seen_calls[1][0])

            # 3. Switch to custom relay
            custom_uri = "synctool://relay?u=https%3A%2F%2Fcustom.example%3A8443#k=CUSTOMKEY888"
            sw = self.engine.configure_relay(custom_uri, device_label="办公本")
            self.assertTrue(sw["ok"])
            self.assertEqual(sw["relayMode"], "custom")
            self.assertEqual(sw["statusText"], "已连通 55ms")
            self.assertEqual(sw["relayHost"], "")
            self.assertEqual(sw["status"]["relayMode"], "custom")
            self.assertEqual(sw["status"]["statusText"], "自定义中继")
            self.assertEqual(sw["status"]["deviceLabel"], "办公本")
            self.assertEqual(sw["status"]["relayHost"], "")

            # 4. Empty URI only updates local device label, preserving custom relayMode
            rn = self.engine.configure_relay("", device_label="我的主力机")
            self.assertTrue(rn["ok"])
            self.assertEqual(rn["relayMode"], "custom")
            self.assertEqual(rn["deviceLabel"], "我的主力机")
            self.assertEqual(rn["status"]["relayMode"], "custom")
            self.assertEqual(rn["status"]["statusText"], "自定义中继")
            self.assertEqual(rn["status"]["deviceLabel"], "我的主力机")

            # 5. Restore official default relay via use_default_relay() -> disables relay even with existing keystore!
            calls_before_rst = len(seen_calls)
            rst = self.engine.use_default_relay("")
            self.assertTrue(rst["ok"])
            self.assertEqual(rst["relayMode"], "builtin")
            self.assertTrue(rst["hasBuiltinRelay"])
            self.assertEqual(rst["deviceLabel"], "我的主力机")
            self.assertEqual(rst["statusText"], "未配置中继")
            self.assertEqual(rst["status"]["relayMode"], "builtin")
            self.assertEqual(rst["status"]["statusText"], "未配置中继")
            self.assertEqual(self.engine.ping(), {"ok": False, "code": "RELAY_DISABLED", "error": "连接失败"})
            self.assertEqual(len(seen_calls), calls_before_rst)

            # 6. Verify RunNoteApi bridge sync_use_default_relay & sync_configure_relay
            api = RunNoteApi(self.vault_raw)
            api._sync_engine = self.engine
            api_rn = api.sync_configure_relay("", "桌面润记")
            self.assertTrue(api_rn["ok"])
            self.assertEqual(api_rn["status"]["deviceLabel"], "桌面润记")
            self.assertEqual(api_rn["status"]["relayMode"], "builtin")
            api_def = api.sync_use_default_relay("润记 Windows")
            self.assertTrue(api_def["ok"])
            self.assertEqual(api_def["relayMode"], "builtin")
            self.assertEqual(api_def["status"]["statusText"], "未配置中继")

            # 7. Pasted shell command with quoted URI extracts clean URI into stdin
            pasted_cmd = f"echo '{custom_uri}' | synctool init --stdin\n"
            sw2 = self.engine.configure_relay(pasted_cmd, device_label="粘贴本")
            self.assertTrue(sw2["ok"])
            self.assertEqual(sw2["relayMode"], "custom")
            self.assertEqual(seen_calls[-1][1], custom_uri + "\n")

            # 8. Unexpected exception in _run_sync scrubs secret fragments
            with mock.patch.object(
                self.engine,
                "ping",
                side_effect=RuntimeError("boom synctool://relay?u=https://x#k=LEAK_SECRET_777"),
            ):
                err_res = api.sync_ping()
            self.assertFalse(err_res["ok"])
            self.assertNotIn("LEAK_SECRET_777", err_res["error"])

    def test_configure_relay_stdin_only_and_state_cleanup(self) -> None:
        captured: dict[str, object] = {}

        def fake_run(cmd, *, input=None, env=None, **kwargs):
            captured["cmd"] = cmd
            captured["input"] = input
            captured["env"] = env
            cfg_dir = Path(env["SYNCTOOL_CONFIG"])
            (cfg_dir / "keystore.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "master_seed_b64u": "SECRET_SEED",
                        "local_label": "我的电脑",
                        "relays": {
                            "r1": {
                                "relay_id": "r1",
                                "endpoint": "https://sync.example.com:8443",
                                "is_default": True,
                            }
                        },
                        "devices": {},
                    }
                ),
                encoding="utf-8",
            )
            # Also drop a scratch file in tmp/ to verify tmp/ is NOT persisted
            (cfg_dir / "tmp").mkdir(exist_ok=True)
            (cfg_dir / "tmp" / "scratch.bin").write_bytes(b"transient")
            out = json.dumps(
                {
                    "type": "result",
                    "data": {
                        "device_id": "a" * 32,
                        "label": "我的电脑",
                        "endpoint": "https://sync.example.com:8443",
                        "rtt_ms": 42,
                    },
                }
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

        secret_uri = "synctool://relay?url=https://sync.example.com:8443#k=TOPSECRETKEY999"
        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_run):
            res = self.engine.configure_relay(secret_uri, device_label="我的电脑")

        self.assertTrue(res["ok"])
        self.assertEqual(res["relayMode"], "custom")
        self.assertEqual(res["latencyMs"], 42)
        self.assertEqual(res["statusText"], "已连通 42ms")
        self.assertEqual(res["relayHost"], "")
        self.assertEqual(res["status"]["relayMode"], "custom")
        self.assertEqual(res["status"]["statusText"], "自定义中继")
        self.assertEqual(res["status"]["relayHost"], "")

        # Secret URI MUST NEVER appear in argv; MUST be passed via stdin
        cmd_joined = " ".join(captured["cmd"])  # type: ignore[arg-type]
        self.assertNotIn("TOPSECRETKEY999", cmd_joined)
        self.assertNotIn("synctool://", cmd_joined)
        self.assertIn("--stdin", captured["cmd"])  # type: ignore[operator]
        self.assertEqual(captured["input"], secret_uri + "\n")

        # Ephemeral dir exists while unlocked, then wiped on lock()
        eph_dir = self.engine._ephemeral_dir
        self.assertIsNotNone(eph_dir)
        self.assertTrue(eph_dir.exists())
        self.engine.lock()
        self.assertFalse(eph_dir.exists())
        self.assertIsNone(self.engine._ephemeral_dir)

        # Re-hydrating into a new engine restores keystore.json + custom relayMode without tmp/scratch.bin
        engine2 = SyncEngine(self.vault, bin_path=self.fake_bin)
        try:
            new_cfg = engine2._ensure_hydrated()
            self.assertTrue((new_cfg / "keystore.json").is_file())
            self.assertFalse((new_cfg / "tmp" / "scratch.bin").exists())
            st2 = engine2.get_status()
            self.assertEqual(st2["relayMode"], "custom")
            self.assertEqual(st2["statusText"], "自定义中继")
        finally:
            engine2.close()

    def test_async_pair_offer_and_sas_confirm(self) -> None:
        self._seed_keystore()
        # Use a real tiny Python subprocess to exercise streaming NDJSON + stdin SAS confirmation
        helper = Path(self._tmp.name) / "fake_pair.py"
        helper.write_text(
            "\n".join(
                [
                    "import json, sys",
                    "print(json.dumps({'type':'event','event':'offer_ready','room_id':'rm1','display_code':'7K3M-9P2Q','mode':2,'pair_uri':'synctool://pair?r=7K3M9P2Q&m=2#s=abc','expires_at':1999999999}), flush=True)",
                    "print(json.dumps({'type':'event','event':'awaiting_sas','role':'initiator'}), flush=True)",
                    "sas = sys.stdin.readline().strip()",
                    "if sas == '123456':",
                    "    print(json.dumps({'type':'result','data':{'device_id':'b'*32,'label':'我的手机','platform':'android','paired_at':1700000000}}), flush=True)",
                    "    sys.exit(0)",
                    "print(json.dumps({'type':'error','error':{'code':'ERR_SAS_MISMATCH','message':'bad'}}), flush=True)",
                    "sys.exit(4)",
                ]
            ),
            encoding="utf-8",
        )

        orig_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            return orig_popen([sys.executable, str(helper)], **{k: v for k, v in kwargs.items() if k != "creationflags"})

        with mock.patch("runnote.sync_engine.subprocess.Popen", side_effect=fake_popen):
            offer = self.engine.pair_offer(mode="sas")
            self.assertTrue(offer["ok"])
            sid = offer["sessionId"]
            self.assertEqual(offer["code"], "7K3M-9P2Q")
            self.assertIn("<svg ", offer["qrSvg"])

            # Wait briefly for awaiting_sas event
            deadline = time.time() + 3.0
            polled = offer
            while time.time() < deadline and polled.get("state") != "awaiting_sas":
                time.sleep(0.05)
                polled = self.engine.pair_poll(sid)
            self.assertEqual(polled["state"], "awaiting_sas")

            conf = self.engine.pair_confirm_sas(sid, "123456")
            self.assertTrue(conf["ok"])

            deadline = time.time() + 3.0
            final = conf
            while time.time() < deadline and final.get("state") != "paired":
                time.sleep(0.05)
                final = self.engine.pair_poll(sid)
            self.assertEqual(final["state"], "paired")
            self.assertEqual(final["device"]["label"], "我的手机")

    def test_pair_accept_stdin_only(self) -> None:
        self._seed_keystore()
        helper = Path(self._tmp.name) / "fake_accept.py"
        helper.write_text(
            "\n".join(
                [
                    "import json, sys",
                    "uri = sys.stdin.readline().strip()",
                    "assert 'PAIRSECRET888' in uri",
                    "print(json.dumps({'type':'result','data':{'device_id':'c'*32,'label':'平板','platform':'ios','paired_at':1700000001}}), flush=True)",
                ]
            ),
            encoding="utf-8",
        )
        seen_cmds: list[list[str]] = []
        orig_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            seen_cmds.append(list(cmd))
            return orig_popen([sys.executable, str(helper)], **{k: v for k, v in kwargs.items() if k != "creationflags"})

        secret_pair = "synctool://pair?r=7K3M9P2Q&m=1#s=PAIRSECRET888"
        with mock.patch("runnote.sync_engine.subprocess.Popen", side_effect=fake_popen):
            res = self.engine.pair_accept(secret_pair, label="办公电脑")
            self.assertTrue(res["ok"])
            deadline = time.time() + 3.0
            cur = res
            while time.time() < deadline and cur.get("state") != "paired":
                time.sleep(0.05)
                cur = self.engine.pair_poll(res["sessionId"])
            self.assertEqual(cur["state"], "paired")
            self.assertEqual(cur["device"]["label"], "平板")

        self.assertTrue(seen_cmds)
        joined = " ".join(seen_cmds[0])
        self.assertNotIn("PAIRSECRET888", joined)
        self.assertIn("--stdin", seen_cmds[0])

    def test_send_note_and_pull_inbox_with_asset_and_version_snapshot(self) -> None:
        self._seed_keystore()
        # 1. Create a note containing an encrypted PNG asset
        asset_id, mime = self.vault.save_asset(SAMPLE_PNG_DATA_URL, mime="image/png")
        note, _ = self.vault.create_note(
            {
                "type": "text",
                "title": "跨设备笔记",
                "content": {
                    "html": f'<p>测试正文</p><img data-asset-id="{asset_id}" />',
                    "embeds": [],
                },
            }
        )

        captured_stage_files: list[str] = []
        captured_meta: dict = {}
        captured_note_json: dict = {}
        stage_dir_seen: list[Path] = []

        def fake_send_run(cmd, **kwargs):
            # Inspect --inline-json and --file paths while they exist during send!
            for idx, arg in enumerate(cmd):
                if arg == "--inline-json":
                    meta_p = Path(cmd[idx + 1])
                    stage_dir_seen.append(meta_p.parent)
                    captured_meta.update(json.loads(meta_p.read_text(encoding="utf-8")))
                elif arg == "--file":
                    spec = cmd[idx + 1]
                    fpath, role = spec.rsplit(":", 1)
                    p = Path(fpath)
                    self.assertTrue(p.is_file())
                    captured_stage_files.append(f"{p.name}:{role}")
                    if role == "note":
                        captured_note_json.update(json.loads(p.read_text(encoding="utf-8")))
            out = json.dumps(
                {
                    "type": "result",
                    "data": {"mode": "spool", "msg_id": "1" * 32, "item_id": "itm_1", "total_bytes": 2048},
                }
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_send_run):
            send_res = self.engine.send_note("dev_peer_1", note["id"])

        self.assertTrue(send_res["ok"])
        self.assertEqual(send_res["itemId"], "itm_1")
        self.assertEqual(captured_meta["title"], "跨设备笔记")
        self.assertEqual(captured_meta["assetCount"], 1)
        self.assertEqual(captured_note_json["id"], note["id"])
        self.assertTrue(any(s.endswith(":note") for s in captured_stage_files))
        self.assertTrue(any(s.endswith(":asset") for s in captured_stage_files))
        # Staging temp dir MUST be deleted after send_note returns
        self.assertTrue(stage_dir_seen)
        self.assertFalse(stage_dir_seen[0].exists())

        # 2. Test list_inbox mapping
        def fake_inbox_list(cmd, **kwargs):
            out = json.dumps(
                {
                    "type": "result",
                    "data": [
                        {
                            "item_id": "itm_99",
                            "created_at": 1700001000,
                            "total_bytes": 4096,
                            "manifest": {
                                "app_id": SYNCTOOL_APP_ID,
                                "schema": SYNCTOOL_SCHEMA,
                                "sender": {"device_id": "d" * 32, "label": "笔记本"},
                                "inline_payload": {"title": "跨设备笔记（更新）", "noteType": "text"},
                                "blobs": [],
                            },
                        }
                    ],
                }
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_inbox_list):
            inbox = self.engine.list_inbox()
        self.assertTrue(inbox["ok"])
        self.assertEqual(len(inbox["items"]), 1)
        self.assertEqual(inbox["items"][0]["itemId"], "itm_99")
        self.assertEqual(inbox["items"][0]["title"], "跨设备笔记（更新）")
        self.assertEqual(inbox["items"][0]["senderLabel"], "笔记本")

        # 3. Test pull_inbox updates existing note AND snapshots old version first
        updated_note = dict(note)
        updated_note["title"] = "跨设备笔记（更新）"
        updated_note["content"] = {"html": f'<p>远端新内容</p><img data-asset-id="{asset_id}" />', "embeds": []}

        pull_out_seen: list[Path] = []

        def fake_inbox_pull(cmd, **kwargs):
            out_dir = Path(cmd[cmd.index("--out") + 1])
            pull_out_seen.append(out_dir)
            nf = out_dir / "note.json"
            nf.write_text(json.dumps(updated_note, ensure_ascii=False), encoding="utf-8")
            af = out_dir / f"asset_0_{asset_id[:12]}.png"
            af.write_bytes(base64.b64decode(SAMPLE_PNG_B64))
            out = json.dumps(
                {
                    "type": "result",
                    "data": [
                        {
                            "item_id": "itm_99",
                            "manifest": {
                                "inline_payload": {
                                    "assets": [{"assetId": asset_id, "mime": "image/png", "fileName": af.name}]
                                },
                                "blobs": [],
                            },
                            "files": [str(nf), str(af)],
                        }
                    ],
                }
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_inbox_pull):
            pulled = self.engine.pull_inbox(item_id="itm_99")

        self.assertTrue(pulled["ok"])
        self.assertEqual(len(pulled["imported"]), 1)
        self.assertEqual(pulled["imported"][0]["title"], "跨设备笔记（更新）")
        # Must have created a pre-sync version snapshot because note ID already existed!
        self.assertEqual(len(self.vault.snapshots), 1)
        self.assertEqual(self.vault.snapshots[0][0], note["id"])
        self.assertIn("同步前", self.vault.snapshots[0][1])
        # Verify note updated in vault and temp pull dir cleaned up
        loaded = self.vault.get_note(note["id"])
        self.assertIn("远端新内容", loaded["content"]["html"])
        self.assertFalse(pull_out_seen[0].exists())

    def test_v12_share_note_match_first_auto_send_and_push(self) -> None:
        note, _ = self.vault.create_note({"type": "text", "title": "拖到右侧分享", "content": {"html": "<p>正文内容</p>", "embeds": []}})

        # 1. Default builtin relay is disabled (RELAY_DISABLED); without builtin relay -> RELAY_NOT_CONFIGURED
        dis_sh = self.engine.share_note(note["id"])
        self.assertEqual(dis_sh, {"ok": False, "code": "RELAY_DISABLED", "error": "连接失败"})
        with mock.patch("runnote.sync_engine.unseal_cn_builtin_relay_uri", return_value=""):
            unconf = self.engine.share_note(note["id"])
        self.assertFalse(unconf["ok"])
        self.assertEqual(unconf.get("code"), "RELAY_NOT_CONFIGURED")

        # Seed fake keystore with relay + 1 paired Android device
        cfg_dir = self.engine._ensure_hydrated()
        (cfg_dir / "keystore.json").write_text(
            json.dumps(
                {
                    "device_id": "a" * 32,
                    "local_label": "润记 Windows",
                    "relays": {"r1": {"endpoint": "https://relay.example:443", "is_default": True}},
                    "devices": {"dev_android_1": {"label": "Pixel 9", "platform": "android", "revoked": False}},
                }
            ),
            encoding="utf-8",
        )
        self.engine._persist_state()

        # 2. Paired device share_note: ping match -> send_note -> records syncMeta.peers
        def fake_paired_run(cmd, **kwargs):
            if "ping" in cmd:
                out = json.dumps({"type": "result", "data": {"rtt_ms": 38}})
            elif "send" in cmd:
                self.assertIn("runnote.note.v2", cmd)
                out = json.dumps({"type": "result", "data": {"mode": "spool", "msg_id": "2" * 32, "item_id": "itm_2", "total_bytes": 512}})
            else:
                out = json.dumps({"type": "result", "data": []})
            return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_paired_run):
            sh = self.engine.share_note(note["id"], device_id="dev_android_1")
            self.assertTrue(sh["ok"])
            self.assertEqual(sh["phase"], "sent")
            self.assertEqual(sh["peerLabel"], "Pixel 9")
            self.assertEqual(sh["summary"]["syncBadge"], "synced")

            # Push updated revision via push_note
            pushed = self.engine.push_note(note["id"])
            self.assertTrue(pushed["ok"])
            self.assertEqual(pushed["pushedCount"], 1)

            # Quiet check_inbox
            chk = self.engine.check_inbox()
            self.assertTrue(chk["ok"])
            self.assertEqual(chk["count"], 0)

        # 3. Unpaired device share_note: strictly one-shot send (NEVER implicitly pairs!)
        helper = Path(self._tmp.name) / "fake_share_oneshot.py"
        helper.write_text(
            "\n".join(
                [
                    "import json, time",
                    "print(json.dumps({'type':'event','event':'offer_ready','pair_uri':'synctool://pair?r=ABCD1234&p=oneshot#s=XYZ','display_code':'ABCD-1234','expires_at':1999999999}), flush=True)",
                    "time.sleep(0.15)",
                    "print(json.dumps({'type':'result','data':{'mode':'pipe','msg_id':'9'*32,'total_bytes':256}}), flush=True)",
                ]
            ),
            encoding="utf-8",
        )
        orig_popen = subprocess.Popen
        spawned_cmds: list[list[str]] = []

        def fake_popen(cmd, **kwargs):
            spawned_cmds.append(list(cmd))
            return orig_popen([sys.executable, str(helper)], **{k: v for k, v in kwargs.items() if k != "creationflags"})

        with mock.patch("runnote.sync_engine.subprocess.Popen", side_effect=fake_popen):
            started = self.engine.share_note(note["id"], device_id="", mode="qr")
            self.assertTrue(started["ok"])
            self.assertEqual(started["kind"], "oneshot")
            self.assertTrue(any("--oneshot" in c for c in spawned_cmds))
            self.assertFalse(any("pair" in c and "offer" in c for c in spawned_cmds))
            sid = started["sessionId"]
            deadline = time.time() + 4.0
            cur = started
            while time.time() < deadline and cur.get("state") not in ("sent", "failed"):
                time.sleep(0.05)
                cur = self.engine.pair_poll(sid)
            self.assertEqual(cur["state"], "sent")
            self.assertIsNone(cur.get("device"))

    def test_list_revoke_devices_and_oneshot_cancel(self) -> None:
        self._seed_keystore()
        def fake_devices_run(cmd, **kwargs):
            if "list" in cmd:
                out = json.dumps(
                    {
                        "type": "result",
                        "data": [
                            {"device_id": "d1", "label": "笔记本", "platform": "windows", "paired_at": 1700000100},
                            {"device_id": "d2", "label": "手机", "platform": "android", "paired_at": 1700000200},
                        ],
                    }
                )
            else:
                out = json.dumps({"type": "result", "data": {"device_id": "d2", "revoked": True}})
            return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_devices_run):
            listed = self.engine.list_devices()
            self.assertTrue(listed["ok"])
            self.assertEqual(len(listed["devices"]), 2)
            self.assertEqual(listed["devices"][0]["id"], "d1")
            revoked = self.engine.revoke_device("d2")
            self.assertTrue(revoked["ok"])
            self.assertEqual(revoked["deviceId"], "d2")

        # Test send_oneshot + pair_cancel cleans up staging temp dir
        note, _ = self.vault.create_note({"type": "text", "title": "单次分享", "content": {"html": "<p>hi</p>", "embeds": []}})
        helper = Path(self._tmp.name) / "fake_oneshot.py"
        helper.write_text(
            "\n".join(
                [
                    "import json, time",
                    "print(json.dumps({'type':'event','event':'offer_ready','room_id':'os1','display_code':'9P2Q-7K3M','pair_uri':'synctool://pair?r=9P2Q7K3M&m=1#s=oneshotsecret'}), flush=True)",
                    "time.sleep(30)",
                ]
            ),
            encoding="utf-8",
        )
        orig_popen = subprocess.Popen
        stage_dirs: list[Path] = []

        def fake_popen(cmd, **kwargs):
            if "--inline-json" in cmd:
                stage_dirs.append(Path(cmd[cmd.index("--inline-json") + 1]).parent)
            return orig_popen([sys.executable, str(helper)], **{k: v for k, v in kwargs.items() if k != "creationflags"})

        with mock.patch("runnote.sync_engine.subprocess.Popen", side_effect=fake_popen):
            oneshot = self.engine.send_oneshot(note["id"], mode="qr")
            self.assertTrue(oneshot["ok"])
            self.assertEqual(oneshot["code"], "9P2Q-7K3M")
            self.assertIn("<svg ", oneshot["qrSvg"])
            self.assertTrue(stage_dirs and stage_dirs[0].exists())

            cancelled = self.engine.pair_cancel(oneshot["sessionId"])
            self.assertTrue(cancelled["ok"])
            self.assertEqual(cancelled["state"], "cancelled")
            self.assertFalse(stage_dirs[0].exists())

    def test_p0_recv_oneshot_api_and_inline_text_escaping(self) -> None:
        self._seed_keystore()

        # 1. Empty inline.text must not crash with IndexError; HTML in inline.text must be escaped
        res_empty = self.engine._import_pulled_parcel({"inline_payload": {"text": ""}}, [])
        self.assertEqual(len(res_empty), 1)
        self.assertEqual(res_empty[0]["title"], "同步笔记")

        res_xss = self.engine._import_pulled_parcel(
            {"inline_payload": {"text": "<script>alert(1)</script>\n安全正文"}},
            [],
        )
        self.assertEqual(len(res_xss), 1)
        imported_note = self.vault.get_note(res_xss[0]["id"])
        self.assertNotIn("<script>", imported_note["content"]["html"])
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", imported_note["content"]["html"])

        # 2. RunNoteApi.sync_recv_oneshot end-to-end with quoted pair URI via stdin
        helper = Path(self._tmp.name) / "fake_recv_oneshot.py"
        helper.write_text(
            "\n".join(
                [
                    "import json, sys",
                    "line = sys.stdin.readline().strip()",
                    "assert line == '7K3M-9P2Q', f'unexpected stdin: {line!r}'",
                    "print(json.dumps({'type':'result','data':{'manifest':{'inline_payload':{'title':'单次收到的笔记','text':'你好世界'}},'files':[]}}), flush=True)",
                ]
            ),
            encoding="utf-8",
        )
        orig_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            return orig_popen([sys.executable, str(helper)], **{k: v for k, v in kwargs.items() if k != "creationflags"})

        api = RunNoteApi(self.vault_raw)
        api._sync_engine = self.engine
        with mock.patch("runnote.sync_engine.subprocess.Popen", side_effect=fake_popen):
            started = api.sync_recv_oneshot("  `7K3M-9P2Q` \n")
            self.assertTrue(started["ok"])
            deadline = time.time() + 3.0
            cur = started
            while time.time() < deadline and cur.get("state") != "completed":
                time.sleep(0.05)
                cur = api.sync_pair_poll(started["sessionId"])
            self.assertEqual(cur["state"], "completed")
            self.assertEqual(cur["count"], 1)
            self.assertEqual(cur["imported"][0]["title"], "单次收到的笔记")

        # 3. _stage_note_for_send computes contentHash from markdown-populated export_note
        from runnote.vault import compute_note_content_hash

        note, _ = self.vault.create_note(
            {"type": "text", "title": "发送哈希对齐", "content": {"html": "<p>纯HTML原文</p>", "embeds": []}}
        )
        stage_dir, _meta_file, file_specs, inline_meta = self.engine._stage_note_for_send(note["id"])
        try:
            note_file = next(p for p, role in file_specs if role == "note")
            exported = json.loads(note_file.read_text(encoding="utf-8"))
            self.assertTrue(exported["content"].get("markdown"))
            self.assertEqual(inline_meta["contentHash"], compute_note_content_hash(exported))
            self.assertEqual(inline_meta["localContentHash"], compute_note_content_hash(note))
        finally:
            import shutil

            shutil.rmtree(stage_dir, ignore_errors=True)


class TestRealSynctoolBinary(unittest.TestCase):
    """Real binary verification against vendor/synctool (v0.5.0)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.vault_raw = VaultManager(Path(self._tmp.name) / "RunNoteData", kdf_params=FAST_KDF)
        self.vault_raw.init_vault(mode="password", password="real-bin-password")
        self.vault = _SyncVaultWrapper(self.vault_raw)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_real_synctool_version_status_ping_and_redaction(self) -> None:
        from runnote.sync_engine import SYNCTOOL_FALLBACK_TAG, SYNCTOOL_VERSION

        self.assertEqual(SYNCTOOL_VERSION, "v0.5.0")
        self.assertEqual(SYNCTOOL_FALLBACK_TAG, "v0.5.0")
        binary = find_synctool_binary()
        if binary is None:
            self.skipTest("synctool binary not present")

        # 1. Verify --json version matches v0.5.0
        proc = subprocess.run(
            [str(binary), "--json", "version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0)
        _, ver_data, err = parse_ndjson_output(proc.stdout)
        self.assertIsNone(err)
        self.assertEqual(str(ver_data.get("version", "")), "v0.5.0")

        # 2. Verify SyncEngine built-in status + unconfigured fallback error handling (minimalist copy)
        engine = SyncEngine(self.vault, bin_path=binary)
        try:
            st = engine.get_status()
            self.assertTrue(st["ok"])
            self.assertTrue(st["available"])
            self.assertTrue(st["configured"])
            self.assertEqual(st["relayMode"], "builtin")
            self.assertTrue(st["hasBuiltinRelay"])
            self.assertEqual(st["statusText"], "未配置中继")
            self.assertEqual(st["relayHost"], "")

            dis_ping = engine.ping()
            self.assertEqual(dis_ping, {"ok": False, "code": "RELAY_DISABLED", "error": "连接失败"})

            with mock.patch("runnote.sync_engine.unseal_cn_builtin_relay_uri", return_value=""):
                ping_res = engine.ping()
            self.assertFalse(ping_res["ok"])
            self.assertEqual(ping_res.get("code"), "RELAY_NOT_CONFIGURED")
            self.assertTrue(ping_res["error"])
            # Ensure no technical crypto/protocol jargon leaks to UI copy
            for forbidden in ("X25519", "Ed25519", "AES-256", "synctool-v1", "ERR_"):
                self.assertNotIn(forbidden, ping_res["error"])

            # 3. Invalid URI validation
            bad_uri = engine.configure_relay("https://not-synctool.example.com")
            self.assertFalse(bad_uri["ok"])
            self.assertEqual(bad_uri["error"], "请粘贴有效的中继链接")

            # 4. Unreachable relay error does NOT echo secret fragment
            unreachable = engine.configure_relay(
                "synctool://relay?url=https://127.0.0.1:1#k=MUST_NEVER_LEAK_SECRET_42",
                device_label="测试机",
            )
            self.assertFalse(unreachable["ok"])
            self.assertNotIn("MUST_NEVER_LEAK_SECRET_42", json.dumps(unreachable, ensure_ascii=False))
        finally:
            engine.close()

    def test_missing_binary_graceful_status(self) -> None:
        with mock.patch("runnote.sync_engine.find_synctool_binary", return_value=None):
            engine = SyncEngine(self.vault)
            st = engine.get_status()
            self.assertTrue(st["ok"])
            self.assertFalse(st["available"])
            self.assertEqual(st["statusText"], "未检测到同步组件")
            ping = engine.ping()
            self.assertFalse(ping["ok"])
            self.assertEqual(ping["error"], "未检测到同步组件")
            engine.close()

    def test_adaptive_pair_and_oneshot_routing(self) -> None:
        engine = SyncEngine(self.vault, bin_path=Path(self._tmp.name) / "fake_sync.exe")
        try:
            # Strict separation: pair_accept rejects oneshot URIs, recv_oneshot rejects pair URIs!
            res1 = engine.pair_accept("synctool://oneshot?r=ABCD1234&m=1&v=1#s=0123456789abcdefghijkl")
            self.assertFalse(res1["ok"])
            self.assertEqual(res1.get("code"), "PURPOSE_MISMATCH")

            res2 = engine.recv_oneshot("synctool://pair?r=ABCD1234&m=1&p=pair&v=1#s=0123456789abcdefghijkl")
            self.assertFalse(res2["ok"])
            self.assertEqual(res2.get("code"), "PURPOSE_MISMATCH")
        finally:
            engine.close()

    def test_v041_error_map_deploy_cmd_and_stale_binary_refresh(self) -> None:
        import hashlib
        from runnote.qr_codec import _ERROR_CODE_MAP, _map_sync_error
        from scripts import build_portable

        # 1. All 8 newly added v0.4.1 error codes map to clean minimalist Chinese without technical jargon
        new_codes = (
            "ERR_REPLAY_DETECTED",
            "ERR_DOWNLOAD_LIMIT_EXCEEDED",
            "ERR_INVALID_STATE",
            "ERR_CONFLICT",
            "ERR_CHUNK_TOO_LARGE",
            "ERR_STREAM_TRUNCATED",
            "ERR_UNSUPPORTED_VERSION",
            "ERR_INTERRUPTED_RESUMABLE",
        )
        for code in new_codes:
            self.assertIn(code, _ERROR_CODE_MAP)
            msg = _map_sync_error({"code": code})
            self.assertTrue(msg and msg != "同步操作失败")
            for forbidden in ("ERR_", "AES", "X25519", "Ed25519", "HMAC"):
                self.assertNotIn(forbidden, msg)

        # 2. RELAY_DEPLOY_CMD in web/js/sync_modal.js includes SYNCTOOL_SPOOL_EPHEMERAL_WRAP=true
        sync_modal_js = (ROOT / "web" / "js" / "sync_modal.js").read_text(encoding="utf-8")
        self.assertIn("SYNCTOOL_SPOOL_EPHEMERAL_WRAP=true", sync_modal_js)

        # 3. build_portable.ensure_synctool_binary replaces stale binary and keeps matching v0.5.0 binary across OSes
        asset_name, local_name, _ = build_portable.resolve_synctool_target()
        self.assertEqual(build_portable.SYNCTOOL_FALLBACK_TAG, "v0.5.0")
        fake_vendor = Path(self._tmp.name) / "vendor_test"
        fake_vendor.mkdir(parents=True, exist_ok=True)
        stale_exe = fake_vendor / local_name
        stale_exe.write_bytes(b"X" * 150_000)

        new_payload = b"NEW_V050_BIN_" + (b"Z" * 150_000)
        new_sha = hashlib.sha256(new_payload).hexdigest()

        def fake_http_get(url: str, timeout: int = 30) -> bytes:
            if url.endswith("/releases/latest"):
                return json.dumps(
                    {
                        "assets": [
                            {"name": asset_name, "browser_download_url": f"https://example.test/{asset_name}"},
                            {"name": "SHA256SUMS.txt", "browser_download_url": "https://example.test/SHA256SUMS.txt"},
                        ]
                    }
                ).encode("utf-8")
            if url.endswith("SHA256SUMS.txt"):
                return f"{new_sha}  {asset_name}\n".encode("utf-8")
            return new_payload

        with (
            mock.patch.object(build_portable, "VENDOR_DIR", fake_vendor),
            mock.patch.object(build_portable, "_binary_matches_version", return_value=False),
            mock.patch.object(build_portable, "_http_get_bytes", side_effect=fake_http_get) as m_get,
        ):
            refreshed = build_portable.ensure_synctool_binary("v0.5.0")
            self.assertEqual(refreshed, stale_exe)
            self.assertEqual(stale_exe.read_bytes(), new_payload)
            self.assertGreaterEqual(m_get.call_count, 2)

        with (
            mock.patch.object(build_portable, "VENDOR_DIR", fake_vendor),
            mock.patch.object(build_portable, "_binary_matches_version", return_value=True),
            mock.patch.object(build_portable, "_http_get_bytes") as m_get_cached,
        ):
            kept = build_portable.ensure_synctool_binary("v0.5.0")
            self.assertEqual(kept, stale_exe)
            m_get_cached.assert_not_called()

    def test_v140_bad_zip_graceful_recovery_and_darwin_bundle_discovery(self) -> None:
        from runnote.sync_engine import default_device_label, resolve_synctool_asset_name

        # 1. Non-ZIP sync_state.enc (e.g. Android JSON) degrades cleanly without raising BadZipFile
        self.vault_raw.save_sync_state(b'{"deviceId":"android-json-not-a-zip"}')
        engine = SyncEngine(self.vault, bin_path=Path(self._tmp.name) / "fake_sync")
        try:
            cfg_dir = engine._ensure_hydrated()
            self.assertTrue(cfg_dir.is_dir())
            self.assertEqual(list(cfg_dir.iterdir()), [])
        finally:
            engine.close()

        # 2. Platform + CPU asset resolution & macOS device label
        self.assertEqual(resolve_synctool_asset_name("win32", "AMD64"), "synctool_windows_amd64.exe")
        self.assertEqual(resolve_synctool_asset_name("darwin", "arm64"), "synctool_darwin_arm64")
        self.assertEqual(resolve_synctool_asset_name("darwin", "x86_64"), "synctool_darwin_amd64")
        self.assertEqual(default_device_label("darwin"), "润记 macOS")
        self.assertEqual(default_device_label("win32"), "润记 Windows")

        # 3. macOS .app Contents/{Frameworks,Resources,MacOS} bundle discovery
        app_contents = Path(self._tmp.name) / "RunNote.app" / "Contents"
        fw_bin = app_contents / "Frameworks" / "bin" / "synctool"
        fw_bin.parent.mkdir(parents=True, exist_ok=True)
        fw_bin.write_bytes(b"#!/bin/sh\necho v0.5.0\n")
        fake_launcher = app_contents / "MacOS" / "RunNote"
        fake_launcher.parent.mkdir(parents=True, exist_ok=True)
        found = find_synctool_binary(
            plat="darwin",
            machine="arm64",
            root_dir=Path(self._tmp.name) / "empty_root",
            executable_path=fake_launcher,
        )
        self.assertEqual(found, fw_bin.resolve())

    def test_v050_keystore_fields_and_tombstone_revocation_preservation(self) -> None:
        now_ts = int(time.time())
        seen_expected = {"msg_1": now_ts - 20, "msg_2": now_ts - 10}
        engine = SyncEngine(self.vault, bin_path=Path(self._tmp.name) / "fake_sync.exe")
        try:
            cfg_dir = engine._ensure_hydrated()
            ks_initial = {
                "version": 1,
                "master_seed_b64u": "SEED_V050",
                "local_label": "桌面甲",
                "relays": {"r1": {"relay_id": "r1", "endpoint": "https://relay.example:443", "is_default": True}},
                "devices": {
                    "dev_active": {"device_id": "dev_active", "label": "平板", "revoked": False},
                    "dev_tombstone": {
                        "device_id": "dev_tombstone",
                        "label": "旧手机",
                        "revoked": True,
                        "pending_token_delete": True,
                    },
                },
                "seen_msgs": seen_expected,
                "pending_token_deletes": ["tok_revoked_1"],
            }
            (cfg_dir / "keystore.json").write_text(json.dumps(ks_initial), encoding="utf-8")
            engine._update_keystore_local_label(cfg_dir, "桌面乙")
            engine._rename_paired_device_in_keystore(cfg_dir, "dev_active", "新平板")
            engine._persist_state()

            # Active count excludes revoked tombstones
            st = engine.get_status()
            self.assertEqual(st["deviceCount"], 1)
            self.assertEqual(st["deviceLabel"], "桌面乙")

            # Rehydrate in fresh SyncEngine and verify v0.5.0 seen_msgs & pending_token_deletes survive intact
            engine.lock()
            engine2 = SyncEngine(self.vault, bin_path=Path(self._tmp.name) / "fake_sync.exe")
            try:
                cfg2 = engine2._ensure_hydrated()
                reloaded = json.loads((cfg2 / "keystore.json").read_text(encoding="utf-8"))
                self.assertEqual(reloaded["local_label"], "桌面乙")
                self.assertEqual(reloaded["devices"]["dev_active"]["label"], "新平板")
                self.assertTrue(reloaded["devices"]["dev_tombstone"]["revoked"])
                self.assertEqual(reloaded["seen_msgs"], seen_expected)
                self.assertEqual(reloaded["pending_token_deletes"], ["tok_revoked_1"])
            finally:
                engine2.close()
        finally:
            engine.close()

    def test_v300_lts_pair_poll_idempotent_devnull_stderr_tmp_filter_and_darwin_dl(self) -> None:
        import io
        from runnote.qr_codec import pack_state_zip_bytes, unpack_state_zip
        from runnote.sync_engine import download_synctool_binary

        # 1. pack_state_zip_bytes & unpack_state_zip exclude *.tmp and *.lock files
        src_dir = Path(self._tmp.name) / "zip_src"
        dst_dir = Path(self._tmp.name) / "zip_dst"
        src_dir.mkdir(parents=True, exist_ok=True)
        dst_dir.mkdir(parents=True, exist_ok=True)
        (src_dir / "keystore.json").write_text('{"local_label":"ok"}', encoding="utf-8")
        (src_dir / "keystore.abcd.tmp").write_text('{"master_seed_b64u":"LEAK"}', encoding="utf-8")
        (src_dir / ".keystore.lock").write_text("lock", encoding="utf-8")
        packed = pack_state_zip_bytes(src_dir)
        self.assertNotIn(b"LEAK", packed)
        self.assertTrue(unpack_state_zip(packed, dst_dir))
        self.assertTrue((dst_dir / "keystore.json").is_file())
        self.assertFalse((dst_dir / "keystore.abcd.tmp").exists())
        self.assertFalse((dst_dir / ".keystore.lock").exists())

        # 2. _spawn_session binds stderr=DEVNULL & pair_poll keeps terminal state across repeated polls
        seen_stderr = []

        class _DummyProc:
            def __init__(self, stderr_opt):
                seen_stderr.append(stderr_opt)
                self.stdin = io.StringIO()
                self.stdout = io.StringIO(
                    json.dumps({"type": "result", "data": {"device_id": "d1", "label": "Pad", "platform": "ios"}}) + "\n"
                )
                self.stderr = None

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        engine = SyncEngine(self.vault, bin_path=Path(__file__))
        try:
            cfg = engine._ensure_hydrated()
            (cfg / "keystore.json").write_text('{"relays":{"r":{"endpoint":"https://1.2.3.4:443","is_default":true}}}', encoding="utf-8")
            with mock.patch("runnote.sync_engine.subprocess.Popen", side_effect=lambda *a, **kw: _DummyProc(kw.get("stderr"))):
                offer = engine.pair_offer("qr")
            self.assertEqual(seen_stderr, [subprocess.DEVNULL])
            sid = offer["sessionId"]
            for _ in range(20):
                p1 = engine.pair_poll(sid)
                if p1.get("state") == "paired":
                    break
                time.sleep(0.02)
            p2 = engine.pair_poll(sid)
            self.assertTrue(p1["ok"])
            self.assertEqual(p1["state"], "paired")
            self.assertTrue(p2["ok"], f"Second terminal pair_poll unexpectedly popped session: {p2}")
            self.assertEqual(p2["state"], "paired")

            # 3. rename_paired_device invokes `synctool device rename` under _cli_lock
            cli_calls = []

            def fake_rename_cli(cmd, **kw):
                cli_calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout='{"type":"result","data":{"ok":true}}\n', stderr="")

            with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_rename_cli):
                ren = engine.rename_paired_device("dev_peer_1", "书房平板")
            self.assertTrue(ren["ok"])
            self.assertTrue(any("device" in c and "rename" in c and "dev_peer_1" in c for c in cli_calls))
        finally:
            engine.close()

        # 4. Frozen macOS download_synctool_binary writes to ~/Library/Application Support/RunNote/bin & codesigns
        fake_home = Path(self._tmp.name) / "mac_home"
        codesign_cmds = []

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch("runnote.sync_engine._app_root_dir", return_value=Path("/Applications/RunNote.app/Contents/MacOS")),
            mock.patch("runnote.sync_engine.Path.home", return_value=fake_home),
            mock.patch("runnote.sync_engine.urllib.request.urlopen", return_value=_FakeResp(b"M" * 120_000)),
            mock.patch("runnote.sync_engine.subprocess.run", side_effect=lambda cmd, **kw: codesign_cmds.append(cmd)),
        ):
            dl_target = download_synctool_binary(force=True)
        self.assertEqual(dl_target.parts[-5:], ("Library", "Application Support", "RunNote", "bin", "synctool"))
        self.assertTrue(any(cmd[:4] == ["/usr/bin/codesign", "-f", "-s", "-"] for cmd in codesign_cmds))


class TestPeerPullMutualUnpairAndLockedSync(unittest.TestCase):
    """Tests for mutual peer-pull, privacy-lock exclusion, locked silent responder, and mutual unpair."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "vault_data"
        self.vault = VaultManager(self.data_dir, kdf_params=FAST_KDF)
        self.vault.init_vault("password", "MasterPass123!")
        self.fake_bin = Path(self._tmp.name) / "fake_synctool.exe"
        self.fake_bin.write_text("stub", encoding="utf-8")
        self.engine = SyncEngine(self.vault, bin_path=self.fake_bin)

    def tearDown(self) -> None:
        self.engine.close()
        self.vault.force_clear_memory()
        self._tmp.cleanup()

    def _seed_paired(self, peer_id: str = "b" * 32, peer_label: str = "润记 Android") -> None:
        cfg_dir = self.engine._ensure_hydrated()
        (cfg_dir / "keystore.json").write_text(
            json.dumps(
                {
                    "device_id": "a" * 32,
                    "local_label": "润记 Windows",
                    "relays": {"r1": {"endpoint": "https://relay.example:443", "is_default": True}},
                    "devices": {
                        peer_id: {"label": peer_label, "platform": "android", "revoked": False},
                    },
                }
            ),
            encoding="utf-8",
        )
        self.engine._write_sync_meta(cfg_dir, {"relayMode": "custom", "deviceId": "a" * 32, "deviceLabel": "润记 Windows"})
        self.engine._persist_state()

    def test_locked_vault_blocks_local_ui_but_serves_pullable_catalog_and_hides_locked_notes(self) -> None:
        self._seed_paired()
        n_open, _ = self.vault.create_note({"type": "text", "title": "普通笔记", "content": {"html": "<p>公开内容</p>", "embeds": []}})
        n_trash, _ = self.vault.create_note({"type": "text", "title": "已删笔记", "content": {"html": "<p>trash</p>", "embeds": []}})
        self.vault.delete_note(n_trash["id"], permanent=False)
        n_secret, _ = self.vault.create_note({"type": "text", "title": "私密密码本", "content": {"html": "<p>机密</p>", "embeds": []}})
        # Lock vault via RunNoteApi preserving background read-only sync for paired devices
        api = RunNoteApi(self.vault)
        api._sync_engine = self.engine
        self.assertTrue(api.set_note_lock(n_secret["id"], "Secret99!")["ok"])
        lock_res = api.lock_vault()
        self.assertTrue(lock_res["ok"])
        self.assertFalse(self.vault.is_unlocked)
        self.assertTrue(self.vault.has_bg_sync_access)

        # Local UI API MUST remain strictly locked!
        self.assertFalse(api.list_notes()["ok"])
        self.assertEqual(api.list_notes().get("code"), "VAULT_LOCKED")
        self.assertFalse(api.get_note(n_open["id"])["ok"])

        # Background pullable catalog works silently while locked, EXCLUDING trashed & privacy-locked notes!
        cat = self.vault.bg_list_pullable_catalog()
        cat_ids = {item["id"] for item in cat}
        self.assertIn(n_open["id"], cat_ids)
        self.assertNotIn(n_trash["id"], cat_ids)
        self.assertNotIn(n_secret["id"], cat_ids)

        # Direct bg_get_pullable_note succeeds for normal note, HARD-REJECTS privacy-locked & trashed notes!
        got_note, _ = self.vault.bg_get_pullable_note(n_open["id"])
        self.assertEqual(got_note["title"], "普通笔记")
        with self.assertRaises(PermissionError):
            self.vault.bg_get_pullable_note(n_secret["id"])
        with self.assertRaises(PermissionError):
            self.vault.bg_get_pullable_note(n_trash["id"])

        # Process incoming `catalog_req` and `note_req` from paired peer while vault UI is LOCKED
        sent_frames: list[tuple[list[str], dict, Path | None]] = []

        def fake_cli(cmd, **kwargs):
            if "recv" in cmd and "--item" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"manifest": {}, "files": []}}) + "\n", stderr="")
            if "send" in cmd:
                meta_path = Path(cmd[cmd.index("--inline-json") + 1])
                meta_obj = json.loads(meta_path.read_text(encoding="utf-8"))
                cat_blob = None
                for i, tok in enumerate(cmd):
                    if tok == "--file" and i + 1 < len(cmd) and (cmd[i + 1].endswith(":catalog") or cmd[i + 1].endswith(":batch")):
                        cat_blob = json.loads(Path(cmd[i + 1].rsplit(":", 1)[0]).read_text(encoding="utf-8"))
                sent_frames.append((list(cmd), meta_obj, cat_blob))
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"mode": "spool", "msg_id": "1" * 32, "item_id": "itm_resp", "total_bytes": 128}}) + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": []}) + "\n", stderr="")

        from runnote.domains.peer_pull import process_inbox_entries_on_engine

        now_s = int(time.time())
        req_entries = [
            {
                "item_id": "itm_cat_req",
                "manifest": {
                    "schema": "runnote.pull.v1",
                    "sender": {"device_id": "b" * 32, "label": "润记 Android"},
                    "inline_payload": {"op": "catalog_req", "reqId": "req_cat_1", "requestedAt": now_s},
                },
            },
            {
                "item_id": "itm_note_req",
                "manifest": {
                    "schema": "runnote.pull.v1",
                    "sender": {"device_id": "b" * 32, "label": "润记 Android"},
                    "inline_payload": {"op": "note_req", "reqId": "req_note_1", "noteIds": [n_open["id"], n_secret["id"]], "requestedAt": now_s},
                },
            },
        ]
        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli):
            user_items, _ = process_inbox_entries_on_engine(self.engine, req_entries, allow_bg=True)

        self.assertEqual(user_items, [])
        # Verify catalog_resp omitted secret & trashed notes
        cat_resps = [(m, b) for _, m, b in sent_frames if m.get("op") == "catalog_resp"]
        self.assertEqual(len(cat_resps), 1)
        resp_ids = {n["id"] for n in cat_resps[0][1]["notes"]}
        self.assertIn(n_open["id"], resp_ids)
        self.assertNotIn(n_secret["id"], resp_ids)
        self.assertNotIn(n_trash["id"], resp_ids)

        # Verify note_req sent ONLY n_open in a single `note_batch` frame (isFinal=True) and skipped n_secret!
        batch_frames = [(m, b) for _, m, b in sent_frames if m.get("op") == "note_batch" and m.get("reqId") == "req_note_1"]
        self.assertEqual(len(batch_frames), 1)
        self.assertTrue(batch_frames[0][0]["isFinal"])
        self.assertEqual(batch_frames[0][0]["sentCount"], 1)
        self.assertEqual(batch_frames[0][0]["skippedCount"], 1)
        batch_note_ids = [it["note"]["id"] for it in batch_frames[0][1]["items"]]
        self.assertEqual(batch_note_ids, [n_open["id"]])

        # Full shutdown clears bg key immediately
        api.shutdown()
        self.assertFalse(self.vault.has_bg_sync_access)

    def test_mutual_unpair_and_unpaired_oneshot_never_pollutes_peers(self) -> None:
        self._seed_paired("c" * 32, "旧手机")
        cli_ops: list[tuple[list[str], dict | None]] = []

        def fake_unpair_cli(cmd, **kwargs):
            inline_data = None
            if "--inline-json" in cmd:
                inline_data = json.loads(Path(cmd[cmd.index("--inline-json") + 1]).read_text(encoding="utf-8"))
            cli_ops.append((list(cmd), inline_data))
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"ok": True}}) + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_unpair_cli):
            res = self.engine.revoke_device("c" * 32, notify_peer=True)
        self.assertTrue(res["ok"])
        # Must emit `device_unpair` control frame BEFORE calling `device revoke`
        self.assertGreaterEqual(len(cli_ops), 2)
        self.assertEqual(cli_ops[0][1].get("op"), "device_unpair")
        self.assertIn("revoke", cli_ops[1][0])

        # Importing a one-shot note from an unpaired sender MUST NOT pollute syncMeta.peers!
        note_dir = Path(self._tmp.name) / "os_note"
        note_dir.mkdir()
        (note_dir / "note.json").write_text(
            json.dumps({"id": "oneshot-note-1", "type": "text", "title": "临时单次笔记", "content": {"html": "<p>hello</p>", "embeds": []}}),
            encoding="utf-8",
        )
        imported = self.engine._import_pulled_parcel(
            {
                "schema": "runnote.note.v2",
                "sender": {"device_id": "d" * 32, "label": "陌生设备", "platform": "android"},
                "inline_payload": {"noteId": "oneshot-note-1", "title": "临时单次笔记", "noteType": "text"},
            },
            [str(note_dir / "note.json")],
        )
        self.assertEqual(len(imported), 1)
        saved_note = self.vault.get_note("oneshot-note-1")
        self.assertEqual(saved_note["syncMeta"]["peers"], {})

    def test_catalog_sync_state_synced_after_pull_and_updated_after_edit(self) -> None:
        self._seed_paired("b" * 32, "润记 Android")
        note_dir = Path(self._tmp.name) / "peer_pull_note"
        note_dir.mkdir()
        remote_note = {
            "id": "peer-sync-state-1",
            "type": "text",
            "title": "跨端同步状态测试",
            "updatedAt": "2026-12-30T10:00:00Z",
            "content": {"html": "<p>第一版内容</p>", "embeds": []},
        }
        (note_dir / "note.json").write_text(json.dumps(remote_note, ensure_ascii=False), encoding="utf-8")
        imported = self.engine._import_pulled_parcel(
            {
                "schema": "runnote.note.v2",
                "sender": {"device_id": "b" * 32, "label": "润记 Android", "platform": "android"},
                "inline_payload": {
                    "noteId": "peer-sync-state-1",
                    "title": "跨端同步状态测试",
                    "noteType": "text",
                    "rev": 2,
                    "contentHash": "deadbeef" * 8,
                },
            },
            [str(note_dir / "note.json")],
        )
        self.assertEqual(len(imported), 1)

        def _run_catalog_fetch(remote_entries: list[dict]) -> dict:
            cat_file = Path(self._tmp.name) / "remote_catalog.json"
            req_holder: list[str] = []

            def fake_cli(cmd, **kwargs):
                if "send" in cmd and "--inline-json" in cmd:
                    meta = json.loads(Path(cmd[cmd.index("--inline-json") + 1]).read_text(encoding="utf-8"))
                    req_holder.append(meta["reqId"])
                    cat_file.write_text(
                        json.dumps({"version": 1, "reqId": meta["reqId"], "deviceId": "b" * 32, "deviceLabel": "润记 Android", "notes": remote_entries}),
                        encoding="utf-8",
                    )
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"mode": "spool"}}) + "\n", stderr="")
                if "inbox" in cmd and "list" in cmd:
                    rid = req_holder[-1]
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        stdout=json.dumps({
                            "type": "result",
                            "data": [{
                                "item_id": f"itm_cat_{rid}",
                                "manifest": {
                                    "schema": "runnote.pull.v1",
                                    "sender": {"device_id": "b" * 32, "label": "润记 Android"},
                                    "inline_payload": {"op": "catalog_resp", "reqId": rid, "respondedAt": int(time.time())},
                                },
                            }],
                        }) + "\n",
                        stderr="",
                    )
                if "recv" in cmd and "--item" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"manifest": {}, "files": [str(cat_file)]}}) + "\n", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": []}) + "\n", stderr="")

            with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli):
                return self.engine.fetch_peer_catalog("b" * 32, timeout_sec=5.0)

        # Even if updatedAt formatting differs, peerLastHash (`deadbeef` * 8) marks it SYNCED!
        res1 = _run_catalog_fetch([
            {"id": "peer-sync-state-1", "title": "跨端同步状态测试", "type": "text", "updatedAt": "2026-12-30T10:00:00.000Z", "rev": 2, "contentHash": "deadbeef" * 8},
            {"id": "peer-brand-new-2", "title": "远端新笔记", "type": "text", "updatedAt": "2026-12-30T11:00:00Z", "rev": 1, "contentHash": "11111111" * 8},
        ])
        self.assertTrue(res1["ok"])
        by_id = {n["id"]: n["syncState"] for n in res1["notes"]}
        self.assertEqual(by_id["peer-sync-state-1"], "synced")
        self.assertEqual(by_id["peer-brand-new-2"], "new")

        # Once remote edits the note (new hash + rev), syncState flips to UPDATED
        res2 = _run_catalog_fetch([
            {"id": "peer-sync-state-1", "title": "跨端同步状态测试", "type": "text", "updatedAt": "2026-12-30T12:00:00Z", "rev": 3, "contentHash": "cafebabe" * 8},
        ])
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["notes"][0]["syncState"], "updated")

    def test_locked_vault_pull_note_with_encrypted_asset_and_remote_unpair_wipes_bg_key(self) -> None:
        self._seed_paired("b" * 32, "润记 Android")
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        aid, _ = self.vault.save_asset_bytes(png_bytes, mime="image/png")
        n_img, _ = self.vault.create_note({
            "type": "text",
            "title": "含图笔记",
            "content": {"html": f'<figure data-asset-id="{aid}"><img data-asset-id="{aid}" /></figure>', "embeds": []},
        })
        api = RunNoteApi(self.vault)
        api._sync_engine = self.engine
        self.assertTrue(api.lock_vault()["ok"])
        self.assertFalse(self.vault.is_unlocked)
        self.assertTrue(self.vault.has_bg_sync_access)

        # Locked vault bg_get_asset_bytes works and note_req attaches the binary asset file
        raw_asset, mime = self.vault.bg_get_asset_bytes(aid)
        self.assertEqual(raw_asset, png_bytes)
        self.assertEqual(mime, "image/png")

        sent_files: list[str] = []

        def fake_cli(cmd, **kwargs):
            if "recv" in cmd and "--item" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"manifest": {}, "files": []}}) + "\n", stderr="")
            if "send" in cmd:
                for i, tok in enumerate(cmd):
                    if tok == "--file" and i + 1 < len(cmd):
                        sent_files.append(cmd[i + 1])
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"mode": "spool", "msg_id": "2" * 32, "item_id": "itm_1", "total_bytes": 256}}) + "\n", stderr="")
            if "device" in cmd and "revoke" in cmd:
                # Simulate synctool removing device from keystore.json
                cfg_dir = self.engine._ensure_hydrated(allow_bg=True)
                ks = self.engine._read_keystore_dict(cfg_dir)
                ks.get("devices", {}).pop("b" * 32, None)
                (cfg_dir / "keystore.json").write_text(json.dumps(ks), encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"ok": True}}) + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": []}) + "\n", stderr="")

        from runnote.domains.peer_pull import process_inbox_entries_on_engine

        now_s = int(time.time())
        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli):
            process_inbox_entries_on_engine(
                self.engine,
                [{
                    "item_id": "itm_img_req",
                    "manifest": {
                        "schema": "runnote.pull.v1",
                        "sender": {"device_id": "b" * 32, "label": "润记 Android"},
                        "inline_payload": {"op": "note_req", "reqId": "req_img_1", "noteIds": [n_img["id"]], "requestedAt": now_s},
                    },
                }],
                allow_bg=True,
            )
            self.assertTrue(any(aid[:12] in f and f.endswith(":asset") for f in sent_files))

            # Now deliver remote `device_unpair` while vault is LOCKED -> revokes last peer & wipes bg key!
            process_inbox_entries_on_engine(
                self.engine,
                [{
                    "item_id": "itm_unpair_locked",
                    "manifest": {
                        "schema": "runnote.profile.v1",
                        "sender": {"device_id": "b" * 32, "label": "润记 Android"},
                        "inline_payload": {"op": "device_unpair", "deviceId": "b" * 32, "updatedAt": now_s},
                    },
                }],
                allow_bg=True,
            )
        self.assertFalse(self.vault.has_bg_sync_access)

    def test_pull_rejects_spoofed_sender_and_pull_inbox_skips_control_frames(self) -> None:
        cfg_dir = self.engine._ensure_hydrated()
        (cfg_dir / "keystore.json").write_text(
            json.dumps({
                "device_id": "a" * 32,
                "local_label": "润记 Windows",
                "relays": {"r1": {"endpoint": "https://relay.example:443", "is_default": True}},
                "devices": {
                    "b" * 32: {"label": "手机B", "platform": "android", "revoked": False},
                    "e" * 32: {"label": "平板E", "platform": "android", "revoked": False},
                },
            }),
            encoding="utf-8",
        )
        self.engine._write_sync_meta(cfg_dir, {"relayMode": "custom", "deviceId": "a" * 32})
        self.engine._persist_state()

        spoof_cat = Path(self._tmp.name) / "spoof_catalog.json"
        spoof_cat.write_text(json.dumps({"version": 1, "reqId": "req_target_b", "notes": [{"id": "evil", "title": "Spoof"}]}), encoding="utf-8")
        ev = threading.Event()
        with self.engine._pull_lock:
            self.engine._pull_catalog_events["req_target_b"] = ev
            self.engine._pull_catalog_targets["req_target_b"] = "b" * 32

        from runnote.domains.peer_pull import process_inbox_entries_on_engine

        def fake_recv(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"manifest": {}, "files": [str(spoof_cat)]}}) + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_recv):
            process_inbox_entries_on_engine(
                self.engine,
                [{
                    "item_id": "itm_spoof_cat",
                    "manifest": {
                        "schema": "runnote.pull.v1",
                        "sender": {"device_id": "e" * 32, "label": "平板E"},
                        "inline_payload": {"op": "catalog_resp", "reqId": "req_target_b", "respondedAt": int(time.time())},
                    },
                }],
                allow_bg=False,
            )
        self.assertFalse(ev.is_set())
        self.assertNotIn("req_target_b", self.engine._pull_catalogs)

        # pull_inbox_on_engine MUST skip runnote.pull.v1 control frames gracefully
        def fake_pull_all(cmd, **kwargs):
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps({
                    "type": "result",
                    "data": [{
                        "manifest": {"schema": "runnote.pull.v1", "sender": {"device_id": "b" * 32}, "inline_payload": {"op": "pull_done"}},
                        "files": [],
                    }],
                }) + "\n",
                stderr="",
            )

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_pull_all):
            pulled = self.engine.pull_inbox(None)
        self.assertTrue(pulled["ok"])
        self.assertEqual(pulled["count"], 0)

    def test_two_vault_end_to_end_peer_pull_locked_assets_edit_and_mutual_unpair(self) -> None:
        """Full 2-vault E2E test over an in-memory spool relay with zero mocked business logic."""
        import shutil
        from runnote.domains.peer_pull import process_inbox_entries_on_engine

        dev_a, dev_b = "a" * 32, "b" * 32
        vault_b = VaultManager(Path(self._tmp.name) / "vault_b", kdf_params=FAST_KDF)
        vault_b.init_vault("password", "PeerPass456!")
        engine_b = SyncEngine(vault_b, bin_path=self.fake_bin)
        try:
            # Seed mutual pairing in both vaults
            self._seed_paired(dev_b, "润记 Android")
            cfg_b = engine_b._ensure_hydrated()
            (cfg_b / "keystore.json").write_text(
                json.dumps({
                    "device_id": dev_b,
                    "local_label": "润记 Android",
                    "relays": {"r1": {"endpoint": "https://relay.example:443", "is_default": True}},
                    "devices": {dev_a: {"label": "润记 Windows", "platform": "windows", "revoked": False}},
                }),
                encoding="utf-8",
            )
            engine_b._write_sync_meta(cfg_b, {"relayMode": "custom", "deviceId": dev_b, "deviceLabel": "润记 Android"})
            engine_b._persist_state()

            # Create 3 notes on Device A: normal + PNG attachment, privacy-locked, trashed
            png_bytes = b"\x89PNG\r\n\x1a\n" + bytes(range(48))
            aid, _ = self.vault.save_asset_bytes(png_bytes, mime="image/png")
            n_open, _ = self.vault.create_note({
                "type": "text",
                "title": "端到端同步测试",
                "sortOrder": 99999.0,
                "content": {"html": f'<p>初版正文</p><figure data-asset-id="{aid}"><img data-asset-id="{aid}" /></figure>', "embeds": []},
            })
            n_secret, _ = self.vault.create_note({"type": "text", "title": "绝密笔记", "content": {"html": "<p>secret</p>", "embeds": []}})
            n_trash, _ = self.vault.create_note({"type": "text", "title": "已删笔记", "content": {"html": "<p>trash</p>", "embeds": []}})
            self.vault.delete_note(n_trash["id"], permanent=False)

            api_a = RunNoteApi(self.vault)
            api_a._sync_engine = self.engine
            self.assertTrue(api_a.set_note_lock(n_secret["id"], "TopSecret9!")["ok"])
            self.assertTrue(api_a.lock_vault()["ok"])
            self.assertFalse(self.vault.is_unlocked)
            self.assertTrue(self.vault.has_bg_sync_access)
            self.assertEqual(api_a.list_notes().get("code"), "VAULT_LOCKED")

            # In-memory spool relay routing between cfg_dir of A and cfg_dir of B
            spool_root = Path(self._tmp.name) / "inmem_spool"
            spool_root.mkdir()
            mailboxes: dict[str, list[dict]] = {dev_a: [], dev_b: []}
            seq = [0]

            def _owner_of_cfg(cmd: list[str]) -> tuple[str, SyncEngine]:
                cfg_p = Path(cmd[cmd.index("--config") + 1])
                ks = json.loads((cfg_p / "keystore.json").read_text(encoding="utf-8"))
                did = str(ks.get("device_id") or "").lower()
                return (dev_a, self.engine) if did == dev_a else (dev_b, engine_b)

            def relay_cli(cmd: list[str], **kwargs):
                owner_id, owner_eng = _owner_of_cfg(cmd)
                if "send" in cmd:
                    target_id = str(cmd[cmd.index("--to") + 1]).lower()
                    schema = str(cmd[cmd.index("--schema") + 1])
                    inline = json.loads(Path(cmd[cmd.index("--inline-json") + 1]).read_text(encoding="utf-8"))
                    seq[0] += 1
                    iid = f"itm_{seq[0]}"
                    item_dir = spool_root / iid
                    item_dir.mkdir(parents=True, exist_ok=True)
                    stored_files: list[str] = []
                    for i, tok in enumerate(cmd):
                        if tok == "--file" and i + 1 < len(cmd):
                            src = Path(cmd[i + 1].rsplit(":", 1)[0])
                            dst = item_dir / src.name
                            shutil.copy2(src, dst)
                            stored_files.append(str(dst))
                    mailboxes[target_id].append({
                        "item_id": iid,
                        "created_at": int(time.time()),
                        "manifest": {
                            "schema": schema,
                            "sender": {"device_id": owner_id, "label": "润记 Windows" if owner_id == dev_a else "润记 Android", "platform": "windows" if owner_id == dev_a else "android"},
                            "inline_payload": inline,
                        },
                        "files": stored_files,
                    })
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"mode": "spool", "msg_id": f"{seq[0]:032x}", "item_id": iid, "total_bytes": 512}}) + "\n", stderr="")

                if "inbox" in cmd and "list" in cmd:
                    # Before returning B's inbox, let locked A process its pending inbox controls (simulating A's bg SSE watcher)
                    if owner_id == dev_b and mailboxes[dev_a]:
                        pending_a = list(mailboxes[dev_a])
                        process_inbox_entries_on_engine(self.engine, pending_a, allow_bg=True)
                    entries = [{"item_id": it["item_id"], "created_at": it["created_at"], "manifest": it["manifest"]} for it in mailboxes[owner_id]]
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": entries}) + "\n", stderr="")

                if "recv" in cmd and "--item" in cmd:
                    req_iid = cmd[cmd.index("--item") + 1]
                    out_dir = Path(cmd[cmd.index("--out") + 1])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    box = mailboxes[owner_id]
                    found = next((x for x in box if x["item_id"] == req_iid), None)
                    if found is None:
                        return subprocess.CompletedProcess(cmd, 1, stdout=json.dumps({"type": "error", "error": {"code": "ERR_NOT_FOUND"}}) + "\n", stderr="")
                    box.remove(found)
                    copied: list[str] = []
                    for fstr in found["files"]:
                        dst = out_dir / Path(fstr).name
                        shutil.copy2(fstr, dst)
                        copied.append(str(dst))
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"manifest": found["manifest"], "files": copied}}) + "\n", stderr="")

                if "device" in cmd and "revoke" in cmd:
                    target_id = str(cmd[cmd.index("revoke") + 1]).lower()
                    cfg_p = Path(cmd[cmd.index("--config") + 1])
                    ks = json.loads((cfg_p / "keystore.json").read_text(encoding="utf-8"))
                    ks.get("devices", {}).pop(target_id, None)
                    (cfg_p / "keystore.json").write_text(json.dumps(ks), encoding="utf-8")
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"ok": True}}) + "\n", stderr="")

                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": []}) + "\n", stderr="")

            with mock.patch("runnote.sync_engine.subprocess.run", side_effect=relay_cli):
                # 1. B fetches catalog from LOCKED A -> n_open appears as NEW; secret & trashed excluded!
                cat1 = engine_b.fetch_peer_catalog(dev_a, timeout_sec=5.0)
                self.assertTrue(cat1["ok"])
                cat1_by_id = {n["id"]: n for n in cat1["notes"]}
                self.assertIn(n_open["id"], cat1_by_id)
                self.assertNotIn(n_secret["id"], cat1_by_id)
                self.assertNotIn(n_trash["id"], cat1_by_id)
                self.assertEqual(cat1_by_id[n_open["id"]]["syncState"], "new")

                # 2. B pulls [n_open, n_secret, n_trash] from LOCKED A -> gets 1 note + exact PNG bytes, skips 2!
                pull1 = engine_b.pull_peer_notes(dev_a, [n_open["id"], n_secret["id"], n_trash["id"]], timeout_sec=5.0)
                self.assertTrue(pull1["ok"])
                self.assertEqual(pull1["count"], 1)
                self.assertEqual(pull1["skippedCount"], 2)
                b_note = vault_b.get_note(n_open["id"])
                self.assertEqual(b_note["title"], "端到端同步测试")
                b_unpinned = [e for e in vault_b.list_notes() if not e.get("pinned")]
                self.assertEqual(b_unpinned[0]["id"], n_open["id"])
                b_png, b_mime = vault_b.get_asset_bytes(aid)
                self.assertEqual(b_png, png_bytes)
                self.assertEqual(b_mime, "image/png")

                # 3. Re-fetching catalog from LOCKED A now shows SYNCED!
                cat2 = engine_b.fetch_peer_catalog(dev_a, timeout_sec=5.0)
                self.assertTrue(cat2["ok"])
                cat2_by_id = {n["id"]: n for n in cat2["notes"]}
                self.assertEqual(cat2_by_id[n_open["id"]]["syncState"], "synced")

                # 4. A unlocks, edits n_open, locks again -> B sees UPDATED -> pulls -> fast-forward + SYNCED!
                self.assertTrue(api_a.unlock_vault("MasterPass123!")["ok"])
                edited = self.vault.get_note(n_open["id"])
                edited["content"]["html"] = f'<p>更新后的正文</p><figure data-asset-id="{aid}"><img data-asset-id="{aid}" /></figure>'
                self.vault.save_note(edited)
                self.assertTrue(api_a.lock_vault()["ok"])

                cat3 = engine_b.fetch_peer_catalog(dev_a, timeout_sec=5.0)
                self.assertTrue(cat3["ok"])
                cat3_by_id = {n["id"]: n for n in cat3["notes"]}
                self.assertEqual(cat3_by_id[n_open["id"]]["syncState"], "updated")

                pull2 = engine_b.pull_peer_notes(dev_a, [n_open["id"]], timeout_sec=5.0)
                self.assertTrue(pull2["ok"])
                self.assertIn("更新后的正文", vault_b.get_note(n_open["id"])["content"]["html"])

                cat4 = engine_b.fetch_peer_catalog(dev_a, timeout_sec=5.0)
                self.assertTrue(cat4["ok"])
                cat4_by_id = {n["id"]: n for n in cat4["notes"]}
                self.assertEqual(cat4_by_id[n_open["id"]]["syncState"], "synced")

                # 5. B unpairs A -> delivers device_unpair to LOCKED A -> A revokes B & wipes bg key!
                self.assertTrue(engine_b.revoke_device(dev_a, notify_peer=True)["ok"])
                self.assertTrue(len(mailboxes[dev_a]) >= 1)
                process_inbox_entries_on_engine(self.engine, list(mailboxes[dev_a]), allow_bg=True)
                self.assertFalse(self.vault.has_bg_sync_access)
                # Further pull attempt from B is rejected locally as untrusted
                cat5 = engine_b.fetch_peer_catalog(dev_a, timeout_sec=3.0)
                self.assertFalse(cat5["ok"])
                self.assertEqual(cat5.get("code"), "DEVICE_UNTRUSTED")
        finally:
            engine_b.close()
            vault_b.force_clear_memory()

    def test_note_batch_deduplicates_assets_burns_stale_pull_and_retries_transient_send(self) -> None:
        """Verifies P1 fixes: multi-note single-parcel batch with deduped asset, zero inbox leak for stale pullReqId, and transient retry."""
        from runnote.domains.peer_pull import _send_pull_frame, process_inbox_entries_on_engine

        self._seed_paired("b" * 32, "润记 Android")
        png_bytes = b"\x89PNG\r\n\x1a\n" + bytes(range(64))
        aid, _ = self.vault.save_asset_bytes(png_bytes, mime="image/png")
        ids: list[str] = []
        for idx in range(3):
            n, _ = self.vault.create_note({
                "type": "text",
                "title": f"批量共享图笔记 {idx + 1}",
                "content": {"html": f'<p>第{idx + 1}篇</p><img data-asset-id="{aid}" />', "embeds": []},
            })
            ids.append(n["id"])

        sent_sends: list[tuple[dict, list[str], dict | None]] = []

        def fake_batch_cli(cmd, **kwargs):
            if "recv" in cmd and "--item" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"manifest": {}, "files": []}}) + "\n", stderr="")
            if "send" in cmd:
                meta = json.loads(Path(cmd[cmd.index("--inline-json") + 1]).read_text(encoding="utf-8"))
                file_specs: list[str] = []
                batch_doc = None
                for i, tok in enumerate(cmd):
                    if tok == "--file" and i + 1 < len(cmd):
                        file_specs.append(cmd[i + 1])
                        if cmd[i + 1].endswith(":batch"):
                            batch_doc = json.loads(Path(cmd[i + 1].rsplit(":", 1)[0]).read_text(encoding="utf-8"))
                sent_sends.append((meta, file_specs, batch_doc))
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"mode": "spool", "msg_id": "3" * 32, "item_id": "itm_b1", "total_bytes": 512}}) + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": []}) + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_batch_cli):
            process_inbox_entries_on_engine(
                self.engine,
                [{
                    "item_id": "itm_req_3notes",
                    "manifest": {
                        "schema": "runnote.pull.v1",
                        "sender": {"device_id": "b" * 32, "label": "润记 Android"},
                        "inline_payload": {"op": "note_req", "reqId": "req_3notes", "noteIds": ids, "requestedAt": int(time.time())},
                    },
                }],
                allow_bg=False,
            )

        # All 3 notes MUST arrive in ONE `note_batch` parcel with ONLY ONE deduplicated asset file!
        self.assertEqual(len(sent_sends), 1)
        meta, fspecs, bdoc = sent_sends[0]
        self.assertEqual(meta["op"], "note_batch")
        self.assertTrue(meta["isFinal"])
        self.assertEqual(meta["noteCount"], 3)
        self.assertEqual(meta["sentCount"], 3)
        self.assertEqual(len([s for s in fspecs if s.endswith(":asset")]), 1)
        self.assertEqual(len(bdoc["items"]), 3)

        # Stale/timed-out pullReqId parcel & stale note_batch MUST be burned silently and NEVER enter user inbox!
        burned_iids: list[str] = []

        def fake_burn_cli(cmd, **kwargs):
            if "recv" in cmd and "--item" in cmd:
                burned_iids.append(cmd[cmd.index("--item") + 1])
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"manifest": {}, "files": []}}) + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": []}) + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_burn_cli):
            user_items, _ = process_inbox_entries_on_engine(
                self.engine,
                [
                    {
                        "item_id": "itm_stale_legacy_pull",
                        "manifest": {
                            "schema": SYNCTOOL_SCHEMA,
                            "sender": {"device_id": "b" * 32, "label": "润记 Android"},
                            "inline_payload": {"title": "迟到的拉取笔记", "pullReqId": "expired_req_999"},
                        },
                    },
                    {
                        "item_id": "itm_stale_batch_pull",
                        "manifest": {
                            "schema": "runnote.pull.v1",
                            "sender": {"device_id": "b" * 32, "label": "润记 Android"},
                            "inline_payload": {"op": "note_batch", "reqId": "expired_req_999", "isFinal": True},
                        },
                    },
                    {
                        "item_id": "itm_real_user_send",
                        "manifest": {
                            "schema": SYNCTOOL_SCHEMA,
                            "sender": {"device_id": "b" * 32, "label": "润记 Android"},
                            "inline_payload": {"title": "手动发送的笔记", "noteType": "text"},
                        },
                    },
                ],
                allow_bg=False,
            )
        self.assertEqual([u["itemId"] for u in user_items], ["itm_real_user_send"])
        self.assertIn("itm_stale_legacy_pull", burned_iids)
        self.assertIn("itm_stale_batch_pull", burned_iids)

        # Transient ERR_RELAY_UNREACHABLE on 1st send retries once transparently and succeeds!
        attempts = [0]

        def fake_flaky_send(cmd, **kwargs):
            attempts[0] += 1
            if attempts[0] == 1:
                return subprocess.CompletedProcess(
                    cmd, 1,
                    stdout=json.dumps({"type": "error", "error": {"code": "ERR_RELAY_UNREACHABLE", "message": "eof"}}) + "\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"mode": "spool"}}) + "\n", stderr="")

        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_flaky_send), mock.patch("runnote.domains.peer_pull.time.sleep"):
            ok, err = _send_pull_frame(self.engine, "b" * 32, {"op": "catalog_req", "reqId": "req_retry_1"})
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(attempts[0], 2)

    def test_web_share_encrypt_pack_lock_guard_list_and_revoke(self) -> None:
        """Verifies zero-trust web share: AES-256-GCM roundtrip, image asset packing, noteLock hard block, encrypted store, and revoke."""
        from runnote.domains.web_share import (
            create_web_share,
            decrypt_web_share_payload,
            list_web_shares,
            pack_note_for_web_share,
            revoke_web_share,
        )

        png_bytes = b"\x89PNG\r\n\x1a\n" + bytes(range(32))
        aid, _ = self.vault.save_asset_bytes(png_bytes, mime="image/png")
        n_open, _ = self.vault.create_note({
            "type": "text",
            "title": "网页分享测试",
            "tags": ["测试"],
            "content": {"html": f'<p>正文内容</p><img data-asset-id="{aid}" />', "embeds": []},
        })
        n_secret, _ = self.vault.create_note({
            "type": "text",
            "title": "私密笔记",
            "content": {"html": "<p>secret</p>", "embeds": []},
        })
        api = RunNoteApi(self.vault)
        self.assertTrue(api.set_note_lock(n_secret["id"], "LockPass9!")["ok"])

        # Privacy-locked note MUST be rejected unconditionally
        with self.assertRaises(ValueError):
            pack_note_for_web_share(self.vault, n_secret["id"])
        api_locked_res = api.web_share_create(n_secret["id"], 3600, False)
        self.assertFalse(api_locked_res["ok"])

        # Mock HTTP server capturing raw ciphertext (no plaintext title/body sent!)
        captured: dict[str, object] = {}

        class _FakeResp:
            def __init__(self, body: bytes):
                self._body = body

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=25):
            method = req.get_method()
            if method == "POST" and req.full_url.endswith("/api/v1/shares/status"):
                req_ids = json.loads(req.data.decode("utf-8"))["ids"]
                alive_set = captured.get("alive_ids")
                active = [x for x in req_ids if alive_set is None or x in alive_set]
                return _FakeResp(json.dumps({"ok": True, "active": active}).encode("utf-8"))
            if method == "POST":
                captured["wire"] = req.data
                captured["headers"] = dict(req.header_items())
                return _FakeResp(json.dumps({
                    "ok": True,
                    "id": "shr_test_1234",
                    "expiresAt": int(time.time()) + 3600,
                    "maxViews": 1,
                    "deleteToken": "deltok_abc123",
                    "url": "https://runnote.146315.xyz/s/shr_test_1234",
                }).encode("utf-8"))
            if method == "DELETE":
                captured["deleted_url"] = req.full_url
                captured["delete_token"] = req.get_header("X-delete-token")
                return _FakeResp(b'{"ok":true}')
            raise AssertionError(f"unexpected {method}")

        with mock.patch("runnote.domains.web_share.urllib.request.urlopen", side_effect=fake_urlopen):
            created = create_web_share(self.vault, n_open["id"], ttl_sec=3600, burn_after_read=True)
            self.assertTrue(created["ok"])
            url = created["share"]["url"]
            self.assertIn("#", url)
            self.assertNotIn("deleteToken", created["share"])
            wire = captured["wire"]
            self.assertIsInstance(wire, bytes)
            self.assertNotIn("网页分享测试".encode("utf-8"), wire)
            self.assertNotIn("正文内容".encode("utf-8"), wire)

            key_frag = url.split("#", 1)[1]
            decoded = decrypt_web_share_payload(wire, key_frag)
            self.assertEqual(decoded["title"], "网页分享测试")
            self.assertIn("正文内容", decoded["markdown"])
            self.assertIn(aid, decoded["assets"])
            self.assertEqual(base64.b64decode(decoded["assets"][aid]["data"]), png_bytes)

            # Persisted store is encrypted on disk (zero plaintext URL/title!)
            store_raw = (self.vault.data_dir / "web_shares.bin").read_bytes()
            self.assertNotIn(b"shr_test_1234", store_raw)
            self.assertNotIn(b"deltok_abc123", store_raw)

            # While still alive on server, list_web_shares keeps it
            captured["alive_ids"] = {"shr_test_1234"}
            listed = list_web_shares(self.vault, n_open["id"])
            self.assertEqual(len(listed["shares"]), 1)
            self.assertEqual(listed["shares"][0]["id"], "shr_test_1234")

            # Once burned on server, list_web_shares auto-prunes it immediately!
            captured["alive_ids"] = set()
            self.assertEqual(list_web_shares(self.vault, n_open["id"])["shares"], [])

            # Re-create and test explicit revoke
            captured["alive_ids"] = {"shr_test_1234"}
            create_web_share(self.vault, n_open["id"], ttl_sec=3600, burn_after_read=False)
            revoked = revoke_web_share(self.vault, "shr_test_1234")
            self.assertTrue(revoked["ok"])
            self.assertEqual(captured["delete_token"], "deltok_abc123")
            self.assertEqual(list_web_shares(self.vault, n_open["id"])["shares"], [])

    def test_peer_pull_error_frame_fast_abort_and_diag_visibility(self) -> None:
        """Responder send failure emits pull_done(error=...) so requester fails fast instead of timing out."""
        import inspect
        from runnote.domains.diag import diag_logger
        from runnote.domains.peer_pull import process_inbox_entries_on_engine, pull_peer_notes_on_engine
        from runnote.domains.peer_pull_batch import send_note_batch_response

        # 1. SyncEngine defaults match updated 25s / 60s timeouts
        self.assertEqual(inspect.signature(SyncEngine.fetch_peer_catalog).parameters["timeout_sec"].default, 25.0)
        self.assertEqual(inspect.signature(SyncEngine.pull_peer_notes).parameters["timeout_sec"].default, 60.0)

        # 2. Responder chunk failure immediately sends pull_done with error field
        n1, _ = self.vault.create_note({"type": "text", "title": "测试笔记", "content": {"html": "<p>body</p>", "embeds": []}})
        eng = SyncEngine(self.vault, bin_path=Path(self._tmp.name) / "fake_sync.exe")
        sent_frames: list[dict[str, object]] = []
        try:
            def fake_send(_e, _sid, payload, *, extra_files=None, allow_bg=False):
                sent_frames.append(payload)
                if payload.get("op") == "note_batch":
                    return False, {"code": "ERR_RELAY_UNREACHABLE"}
                return True, None

            send_note_batch_response(
                eng,
                "b" * 32,
                "req_fail_1",
                [n1["id"]],
                allow_bg=False,
                send_frame_fn=fake_send,
                is_paired_fn=lambda *_a, **_kw: True,
            )
            self.assertEqual([f.get("op") for f in sent_frames], ["note_batch", "pull_done"])
            self.assertTrue(str(sent_frames[-1].get("error") or "").strip())

            # 3. Requester aborts immediately when pull_done carries an error (does NOT wait full timeout)
            cfg_dir = eng._ensure_hydrated()
            (cfg_dir / "keystore.json").write_text(json.dumps({
                "version": 1,
                "master_seed_b64u": "SEED_ERR_TEST",
                "local_label": "桌面甲",
                "relays": {"r1": {"relay_id": "r1", "endpoint": "https://relay.example:443", "is_default": True}},
                "devices": {"b" * 32: {"device_id": "b" * 32, "label": "手机", "revoked": False}},
            }), encoding="utf-8")

            def fake_cli(sub_args, **_kw):
                if sub_args and sub_args[0] == "send":
                    return 0, [], {"msg_id": "m1"}, None
                if sub_args[:2] == ["inbox", "list"]:
                    req_id = next(iter(eng._active_note_pulls.keys()), "")
                    return 0, [], [{
                        "item_id": "itm_err_1",
                        "manifest": {
                            "schema": "runnote.pull.v1",
                            "sender": {"device_id": "b" * 32, "label": "手机"},
                            "inline_payload": {"op": "pull_done", "reqId": req_id, "sentCount": 0, "skippedCount": 1, "error": "对方上传笔记失败，请重试"},
                        },
                    }], None
                if sub_args and sub_args[0] == "recv":
                    return 0, [], {"manifest": {"sender": {"device_id": "b" * 32}}, "files": []}, None
                return 0, [], [], None

            with mock.patch.object(eng, "_run_cli", side_effect=fake_cli):
                t0 = time.monotonic()
                res = pull_peer_notes_on_engine(eng, "b" * 32, [n1["id"]], timeout_sec=30.0)
                elapsed = time.monotonic() - t0
            self.assertFalse(res["ok"])
            self.assertEqual(res.get("code"), "PEER_SEND_FAILED")
            self.assertIn("上传笔记失败", res.get("error", ""))
            self.assertLess(elapsed, 5.0)

            # 4. Dispatch exceptions are logged to diag_logger instead of silently swallowed
            with (
                mock.patch.object(eng, "_run_cli", return_value=(0, [], {"manifest": {"sender": {"device_id": "b" * 32}}, "files": []}, None)),
                mock.patch("runnote.domains.peer_pull.import_note_batch_into_vault", side_effect=RuntimeError("boom_import")),
            ):
                eng._active_note_pulls["req_boom"] = "b" * 32
                process_inbox_entries_on_engine(eng, [{
                    "item_id": "itm_boom_1",
                    "manifest": {
                        "schema": "runnote.pull.v1",
                        "sender": {"device_id": "b" * 32, "label": "手机"},
                        "inline_payload": {"op": "note_batch", "reqId": "req_boom", "isFinal": True, "sentCount": 1},
                    },
                }])
            diag_codes = [e.get("code") for e in diag_logger.export_report().get("entries", [])]
            self.assertIn("SYNC-PULL-DISPATCH-ERR", diag_codes)
        finally:
            eng.close()


if __name__ == "__main__":
    unittest.main()
