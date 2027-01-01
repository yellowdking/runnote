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


class TestSharedSpacesMutualUnpairAndWebShare(unittest.TestCase):
    """Tests for Shared Spaces (`runnote.space.v1`), mutual unpair, privacy-lock guard, and Web Share."""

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

    def test_locked_vault_blocks_local_ui_and_silently_burns_legacy_pull_frames(self) -> None:
        self._seed_paired()
        n_open, _ = self.vault.create_note({"type": "text", "title": "普通笔记", "content": {"html": "<p>公开内容</p>", "embeds": []}})
        n_secret, _ = self.vault.create_note({"type": "text", "title": "私密密码本", "content": {"html": "<p>机密</p>", "embeds": []}})
        api = RunNoteApi(self.vault)
        api._sync_engine = self.engine
        self.assertTrue(api.set_note_lock(n_secret["id"], "Secret99!")["ok"])

        # Privacy-locked note is strictly blocked from entering a shared space notebook
        n_secret_full = self.vault.get_note(n_secret["id"])
        n_secret_full["notebookId"] = "space_deadbeef12345678"
        with self.assertRaises(PermissionError):
            self.vault.save_note(n_secret_full)

        # Locking vault blocks all local UI API calls
        lock_res = api.lock_vault()
        self.assertTrue(lock_res["ok"])
        self.assertFalse(self.vault.is_unlocked)
        self.assertFalse(api.list_notes()["ok"])
        self.assertEqual(api.list_notes().get("code"), "VAULT_LOCKED")
        self.assertFalse(api.get_note(n_open["id"])["ok"])

        # Stale legacy `runnote.pull.v1` frames are silently burned and never pollute user inbox
        burned: list[str] = []

        def fake_cli(cmd, **kwargs):
            if "recv" in cmd and "--item" in cmd:
                burned.append(cmd[cmd.index("--item") + 1])
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": {"manifest": {}, "files": []}}) + "\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"type": "result", "data": []}) + "\n", stderr="")

        from runnote.domains.space_sync import process_inbox_entries_on_engine

        stale_entries = [
            {
                "item_id": "itm_legacy_pull_1",
                "manifest": {
                    "schema": "runnote.pull.v1",
                    "sender": {"device_id": "b" * 32, "label": "旧客户端"},
                    "inline_payload": {"op": "catalog_req", "reqId": "old_req_1"},
                },
            },
        ]
        with mock.patch("runnote.sync_engine.subprocess.run", side_effect=fake_cli):
            user_items, _ = process_inbox_entries_on_engine(self.engine, stale_entries, allow_bg=True)

        self.assertEqual(user_items, [])
        self.assertEqual(burned, ["itm_legacy_pull_1"])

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

    def test_two_vault_end_to_end_shared_spaces_invite_consent_auto_sync_trash_reconcile_and_leave(self) -> None:
        """Full 2-vault E2E test for Shared Spaces (`runnote.space.v1`): invite -> consent -> initial sync + image -> edit -> trash -> offline manifest catch-up -> privacy lock block -> leave -> mutual unpair."""
        import shutil
        from runnote.domains.space_sync import poll_inbox_controls_on_engine

        dev_a, dev_b = "a" * 32, "b" * 32
        vault_a = self.vault
        eng_a = self.engine
        self._seed_paired(dev_b, "润记 Android")

        dir_b = Path(self._tmp.name) / "vault_b"
        vault_b = VaultManager(dir_b, kdf_params=FAST_KDF)
        vault_b.init_vault("password", "PassB123!")
        eng_b = SyncEngine(vault_b, bin_path=self.fake_bin)
        cfg_b = eng_b._ensure_hydrated()
        (cfg_b / "keystore.json").write_text(
            json.dumps({
                "device_id": dev_b,
                "local_label": "润记 Android",
                "relays": {"r1": {"endpoint": "https://relay.example:443", "is_default": True}},
                "devices": {dev_a: {"label": "润记 Windows", "platform": "windows", "revoked": False}},
            }),
            encoding="utf-8",
        )
        eng_b._write_sync_meta(cfg_b, {"relayMode": "custom", "deviceId": dev_b, "deviceLabel": "润记 Android"})
        eng_b._persist_state()

        # In-memory encrypted spool relay between A and B
        relay_boxes: dict[str, list[dict]] = {dev_a: [], dev_b: []}
        spool_store = Path(self._tmp.name) / "spool_files"
        spool_store.mkdir()
        seq = [0]

        def make_fake_cli(self_dev: str, self_label: str):
            def _run(sub_args, **_kw):
                if sub_args and sub_args[0] == "send":
                    to_dev = sub_args[sub_args.index("--to") + 1].strip().lower()
                    schema = sub_args[sub_args.index("--schema") + 1]
                    inline = json.loads(Path(sub_args[sub_args.index("--inline-json") + 1]).read_text(encoding="utf-8"))
                    seq[0] += 1
                    iid = f"itm_{seq[0]}"
                    item_dir = spool_store / iid
                    item_dir.mkdir(parents=True, exist_ok=True)
                    stored_files = []
                    for i, tok in enumerate(sub_args):
                        if tok == "--file" and i + 1 < len(sub_args):
                            src = Path(sub_args[i + 1].rsplit(":", 1)[0])
                            dst = item_dir / src.name
                            shutil.copy2(src, dst)
                            stored_files.append(dst)
                    relay_boxes[to_dev].append({
                        "item_id": iid,
                        "manifest": {
                            "schema": schema,
                            "sender": {"device_id": self_dev, "label": self_label, "platform": "windows"},
                            "inline_payload": inline,
                        },
                        "stored_files": stored_files,
                    })
                    return 0, [], {"mode": "spool", "msg_id": f"{seq[0]:032x}", "item_id": iid}, None
                if sub_args[:2] == ["inbox", "list"]:
                    return 0, [], [{"item_id": it["item_id"], "manifest": it["manifest"]} for it in list(relay_boxes[self_dev])], None
                if sub_args and sub_args[0] == "recv":
                    iid = sub_args[sub_args.index("--item") + 1]
                    out_dir = Path(sub_args[sub_args.index("--out") + 1])
                    found = next((x for x in relay_boxes[self_dev] if x["item_id"] == iid), None)
                    if found is None:
                        return 1, [], None, {"code": "ERR_NOT_FOUND"}
                    relay_boxes[self_dev].remove(found)
                    out_files = []
                    for sf in found["stored_files"]:
                        dst = out_dir / sf.name
                        shutil.copy2(sf, dst)
                        out_files.append(str(dst))
                    return 0, [], {"manifest": found["manifest"], "files": out_files}, None
                if sub_args[:2] == ["device", "revoke"]:
                    return 0, [], {"ok": True}, None
                return 0, [], [], None
            return _run

        try:
            with (
                mock.patch.object(eng_a, "_run_cli", side_effect=make_fake_cli(dev_a, "润记 Windows")),
                mock.patch.object(eng_b, "_run_cli", side_effect=make_fake_cli(dev_b, "润记 Android")),
            ):
                # 1. A creates Shared Space and invites B -> B is pending, NOT active yet
                c_res = eng_a.create_space("工作共享", color="jade", device_ids=[dev_b])
                self.assertTrue(c_res["ok"])
                sid = c_res["space"]["id"]
                self.assertTrue(sid.startswith("space_"))
                self.assertEqual(c_res["space"]["members"][0]["status"], "pending")

                # A creates a local note with PNG image + todo, then copy-publishes it to the space
                png_bytes = b"\x89PNG\r\n\x1a\n" + bytes(range(24))
                aid, _ = vault_a.save_asset_bytes(png_bytes, mime="image/png")
                src_n1, _ = vault_a.create_note({
                    "type": "text",
                    "title": "本地原稿笔记",
                    "notebookId": "nb-default",
                    "content": {"html": f'<p>正文<img data-asset-id="{aid}"></p>', "markdown": f"- [ ] 空间待办\n正文 ![img](asset://{aid})", "embeds": []},
                })
                sh_res = eng_a.share_note_to_space(src_n1["id"], sid)
                self.assertTrue(sh_res["ok"])
                self.assertFalse(sh_res["updated"])
                sp_n1_id = sh_res["noteId"]
                self.assertNotEqual(sp_n1_id, src_n1["id"])

                # Isolation check: main list_notes & search_notes strictly exclude space notes; only space filter sees it!
                a_main_ids = [x["id"] for x in vault_a.list_notes({"trashed": False})]
                self.assertIn(src_n1["id"], a_main_ids)
                self.assertNotIn(sp_n1_id, a_main_ids)
                self.assertEqual([x["id"] for x in vault_a.list_notes({"notebookId": sid})], [sp_n1_id])
                self.assertEqual([r["id"] for r in vault_a.search_notes("本地原稿笔记")], [src_n1["id"]])

                # Privacy-locked note MUST be rejected when sharing into a shared space!
                n_lock, _ = vault_a.create_note({"type": "text", "title": "私密笔记", "content": {"html": "<p>secret</p>", "embeds": []}})
                api_a = RunNoteApi(vault_a)
                self.assertTrue(api_a.set_note_lock(n_lock["id"], "LockPass9!")["ok"])
                self.assertFalse(eng_a.share_note_to_space(n_lock["id"], sid)["ok"])

                # 2. B polls inbox -> receives invite cleanly (ZERO items leaked to user inbox!)
                user_b = poll_inbox_controls_on_engine(eng_b)
                self.assertEqual(user_b, [])
                b_list = eng_b.list_spaces()
                self.assertEqual(len(b_list["invites"]), 1)
                self.assertEqual(b_list["invites"][0]["spaceId"], sid)

                # B accepts invite -> B creates space notebook & sends space_accept
                acc = eng_b.respond_space_invite(sid, True)
                self.assertTrue(acc["ok"])
                self.assertTrue(acc["accepted"])

                # A processes space_accept -> marks B active and auto-pushes A's published space note + PNG asset!
                self.assertEqual(poll_inbox_controls_on_engine(eng_a), [])
                a_sp = eng_a.list_spaces()["spaces"][0]
                self.assertEqual(a_sp["members"][0]["status"], "active")

                # B polls inbox -> receives space copy with owner=dev_a; NOT visible in B's main list/search!
                self.assertEqual(poll_inbox_controls_on_engine(eng_b), [])
                b_n1 = vault_b.get_note(sp_n1_id)
                self.assertEqual(b_n1["title"], "本地原稿笔记")
                self.assertEqual(b_n1["notebookId"], sid)
                self.assertEqual(b_n1["spaceOwnerId"], dev_a)
                self.assertEqual(vault_b.get_asset_bytes(aid)[0], png_bytes)
                self.assertNotIn(sp_n1_id, [x["id"] for x in vault_b.list_notes({"trashed": False})])
                self.assertEqual([x["id"] for x in vault_b.list_notes({"notebookId": sid})], [sp_n1_id])
                self.assertEqual(vault_b.search_notes("本地原稿笔记"), [])

                # 3. B (non-owner) CANNOT unshare A's note, but CAN copy it to B's local notebook!
                self.assertFalse(eng_b.unshare_space_note(sp_n1_id)["ok"])
                cp_res = eng_b.copy_space_note_to_local(sp_n1_id)
                self.assertTrue(cp_res["ok"])
                b_local_copy_id = cp_res["note"]["id"]
                self.assertNotEqual(b_local_copy_id, sp_n1_id)
                self.assertIn(b_local_copy_id, [x["id"] for x in vault_b.list_notes({"trashed": False})])

                # 4. A updates local source and re-shares -> updates existing space copy in-place (ZERO conflict copies!)
                src_doc = vault_a.get_note(src_n1["id"])
                src_doc["title"] = "更新后的共享标题"
                vault_a.save_note(src_doc)
                sh_upd = eng_a.share_note_to_space(src_n1["id"], sid)
                self.assertTrue(sh_upd["ok"])
                self.assertTrue(sh_upd["updated"])
                self.assertEqual(sh_upd["noteId"], sp_n1_id)
                self.assertEqual(poll_inbox_controls_on_engine(eng_b), [])
                self.assertEqual(vault_b.get_note(sp_n1_id)["title"], "更新后的共享标题")
                self.assertEqual(len(vault_b.list_notes({"notebookId": sid})), 1)

                # 5. A (owner) unshares sp_n1_id -> removed from A & B spaces, A's original & B's local copy BOTH survive, and reconcile NEVER resurrects it!
                un_res = eng_a.unshare_space_note(sp_n1_id)
                self.assertTrue(un_res["ok"])
                self.assertEqual(vault_a.list_notes({"notebookId": sid}), [])
                self.assertEqual(vault_a.get_note(src_n1["id"])["title"], "更新后的共享标题")
                self.assertEqual(poll_inbox_controls_on_engine(eng_b), [])
                self.assertEqual(vault_b.list_notes({"notebookId": sid}), [])
                self.assertEqual(vault_b.get_note(b_local_copy_id)["title"], "本地原稿笔记")
                self.assertTrue(eng_b.reconcile_spaces(space_id=sid)["ok"])
                self.assertEqual(poll_inbox_controls_on_engine(eng_a), [])
                self.assertEqual(poll_inbox_controls_on_engine(eng_b), [])
                self.assertEqual(vault_a.list_notes({"notebookId": sid}), [])
                self.assertEqual(vault_b.list_notes({"notebookId": sid}), [])

                # 6. Canonical numeric hash equivalence (`1.0 == 1`, `0.0 == 0`) prevents Sketch cross-platform conflict storms!
                from runnote.domains.sync_merge import compute_note_content_hash

                sk_int = {"type": "sketch", "title": "画板", "tags": [], "content": {"strokes": [{"opacity": 1, "points": [[0, 1, 0.5]]}]}}
                sk_flt = {"type": "sketch", "title": "画板", "tags": [], "content": {"strokes": [{"opacity": 1.0, "points": [[0.0, 1.0, 0.5]]}]}}
                self.assertEqual(compute_note_content_hash(sk_int), compute_note_content_hash(sk_flt))

                # 7. Member (B) CANNOT invite or kick in Owner (A)'s space
                self.assertFalse(eng_b.invite_to_space(sid, [dev_a])["ok"])
                self.assertFalse(eng_b.leave_space(sid, target_device_id=dev_a)["ok"])

                # 8. Owner (A) unpairs Member (B) -> B auto-evicts A's space (ZERO zombie space!), A keeps space with empty members
                self.assertTrue(eng_a.revoke_device(dev_b)["ok"])
                self.assertEqual(eng_a.list_spaces()["spaces"][0]["members"], [])
                self.assertEqual(poll_inbox_controls_on_engine(eng_b), [])
                self.assertEqual(eng_b.list_spaces()["spaces"], [])
                self.assertFalse(any(nb["id"] == sid for nb in vault_b.get_public_config()["notebooks"]))
        finally:
            eng_b.close()
            vault_b.force_clear_memory()

    def test_web_share_encrypt_pack_lock_guard_list_and_revoke(self) -> None:
        """Verifies v2 web share: split manifest + dual-track blobs (image & PDF doc), noteLock block, chunked upload, status prune, and revoke."""
        from runnote.domains.web_share import (
            create_web_share,
            decrypt_web_share_blob,
            decrypt_web_share_payload,
            list_web_shares,
            pack_note_for_web_share,
            revoke_web_share,
        )

        png_bytes = b"\x89PNG\r\n\x1a\n" + bytes(range(32))
        pdf_bytes = b"%PDF-1.4\n%RunNoteSamplePDF\n" + (b"A" * 2048)
        aid, _ = self.vault.save_asset_bytes(png_bytes, mime="image/png")
        pdf_aid, _ = self.vault.save_asset_bytes(pdf_bytes, mime="application/pdf")
        n_open, _ = self.vault.create_note({
            "type": "text",
            "title": "网页分享测试",
            "tags": ["测试"],
            "content": {
                "html": f'<p>正文内容</p><img data-asset-id="{aid}" /><div class="rn-doc-block" data-doc-id="doc1"></div>',
                "markdown": f"正文内容\n\n![图](asset://{aid})\n\n![文档](doc://doc1)",
                "docAttachments": [{"id": "doc1", "assetId": pdf_aid, "fileName": "测试文档.pdf", "mime": "application/pdf"}],
                "embeds": [],
            },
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

        # Mock v2 server: init -> PUT blobs -> commit -> status -> delete
        captured: dict[str, Any] = {"blobs": {}}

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
            url = req.full_url
            if method == "POST" and url.endswith("/api/v1/shares/status"):
                req_ids = json.loads(req.data.decode("utf-8"))["ids"]
                alive_set = captured.get("alive_ids")
                active = [x for x in req_ids if alive_set is None or x in alive_set]
                return _FakeResp(json.dumps({"ok": True, "active": active}).encode("utf-8"))
            if method == "POST" and url.endswith("/api/v1/shares/init"):
                captured["init"] = json.loads(req.data.decode("utf-8"))
                captured["blobs"] = {}
                return _FakeResp(json.dumps({
                    "ok": True,
                    "id": "shr_test_1234",
                    "uploadId": "up_tok_999",
                    "expiresAt": int(time.time()) + 3600,
                    "deleteToken": "deltok_abc123",
                    "url": "https://runnote.146315.xyz/s/shr_test_1234",
                }).encode("utf-8"))
            if method == "PUT" and "/blobs/" in url:
                bid = url.split("/blobs/", 1)[1].split("?", 1)[0]
                captured["blobs"][bid] = captured["blobs"].get(bid, b"") + req.data
                return _FakeResp(json.dumps({"ok": True, "received": len(captured["blobs"][bid])}).encode("utf-8"))
            if method == "POST" and url.endswith("/commit"):
                captured["manifest_wire"] = req.data
                return _FakeResp(json.dumps({
                    "ok": True,
                    "id": "shr_test_1234",
                    "expiresAt": int(time.time()) + 3600,
                    "url": "https://runnote.146315.xyz/s/shr_test_1234",
                }).encode("utf-8"))
            if method == "DELETE":
                captured["deleted_url"] = url
                captured["delete_token"] = req.get_header("X-delete-token")
                return _FakeResp(b'{"ok":true}')
            raise AssertionError(f"unexpected {method} {url}")

        with mock.patch("runnote.domains.web_share.urllib.request.urlopen", side_effect=fake_urlopen):
            created = create_web_share(self.vault, n_open["id"], ttl_sec=3600, burn_after_read=True)
            self.assertTrue(created["ok"])
            url = created["share"]["url"]
            self.assertIn("#", url)
            self.assertNotIn("deleteToken", created["share"])
            wire = captured["manifest_wire"]
            self.assertIsInstance(wire, bytes)
            self.assertEqual(wire[0], 2)
            self.assertNotIn("网页分享测试".encode("utf-8"), wire)
            self.assertNotIn("正文内容".encode("utf-8"), wire)

            key_frag = url.split("#", 1)[1]
            decoded = decrypt_web_share_payload(wire, key_frag)
            self.assertEqual(decoded["v"], 2)
            self.assertEqual(decoded["title"], "网页分享测试")
            self.assertIn("正文内容", decoded["markdown"])
            self.assertEqual(len(decoded["blobs"]), 2)

            by_kind = {v["kind"]: (k, v) for k, v in decoded["blobs"].items()}
            img_bid, img_meta = by_kind["image"]
            doc_bid, doc_meta = by_kind["doc"]
            self.assertEqual(img_meta["mode"], "e2ee")
            self.assertEqual(doc_meta["mode"], "e2ee")
            self.assertEqual(doc_meta["name"], "测试文档.pdf")
            self.assertEqual(decrypt_web_share_blob(captured["blobs"][img_bid], key_frag, img_bid), png_bytes)
            self.assertEqual(decrypt_web_share_blob(captured["blobs"][doc_bid], key_frag, doc_bid), pdf_bytes)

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

if __name__ == "__main__":
    unittest.main()
