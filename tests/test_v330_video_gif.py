"""Regression suite for RunNote v3.3.0 video (<60s) -> animated GIF conversion & vault persistence."""

from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path

from runnote.qr_codec import _EXT_TO_MIME, _MIME_TO_EXT, collect_note_asset_ids
from runnote.vault import VaultManager
from runnote.vault_codec import html_to_markdown, markdown_to_html

REPO_ROOT = Path(__file__).resolve().parents[1]


def _encode_gif_lzw_reference(indices: list[int]) -> bytes:
    """Exact mirror of the GIF89a LZW encoder used in video-gif.js and GifTools.kt."""
    out = bytearray([8])
    table = [-1] * (4096 * 256)
    code_size = 9
    next_code = 258
    bit_buf = 0
    bit_count = 0
    sub = bytearray()

    def flush_sub() -> None:
        if sub:
            out.append(len(sub))
            out.extend(sub)
            sub.clear()

    def emit(code: int) -> None:
        nonlocal bit_buf, bit_count
        bit_buf |= code << bit_count
        bit_count += code_size
        while bit_count >= 8:
            sub.append(bit_buf & 0xFF)
            if len(sub) == 255:
                flush_sub()
            bit_buf >>= 8
            bit_count -= 8

    emit(256)
    if indices:
        prefix = indices[0]
        for k in indices[1:]:
            slot = (prefix << 8) | k
            hit = table[slot]
            if hit != -1:
                prefix = hit
            else:
                emit(prefix)
                if next_code < 4096:
                    table[slot] = next_code
                    if next_code == (1 << code_size) and code_size < 12:
                        code_size += 1
                    next_code += 1
                else:
                    emit(256)
                    table = [-1] * (4096 * 256)
                    code_size = 9
                    next_code = 258
                prefix = k
        emit(prefix)
    emit(257)
    if bit_count > 0:
        sub.append(bit_buf & 0xFF)
    flush_sub()
    out.append(0)
    return bytes(out)


def _decode_gif_lzw_reference(lzw_block: bytes) -> list[int]:
    """Standard GIF89a LZW decoder verifying 9->10->11->12 bit & 4096-clear transitions."""
    min_cs = lzw_block[0]
    assert min_cs == 8
    pos = 1
    stream = bytearray()
    while pos < len(lzw_block):
        blen = lzw_block[pos]
        pos += 1
        if blen == 0:
            break
        stream.extend(lzw_block[pos : pos + blen])
        pos += blen

    bit_pos = 0
    total_bits = len(stream) * 8

    def read_code(cs: int) -> int | None:
        nonlocal bit_pos
        if bit_pos + cs > total_bits:
            return None
        val = 0
        for b in range(cs):
            byte_i = (bit_pos + b) >> 3
            bit_i = (bit_pos + b) & 7
            if stream[byte_i] & (1 << bit_i):
                val |= 1 << b
        bit_pos += cs
        return val

    code_size = 9
    dict_entries: list[bytes] = [bytes([i]) for i in range(256)] + [b"", b""]
    out: list[int] = []
    prev_seq: bytes | None = None

    while True:
        code = read_code(code_size)
        if code is None or code == 257:
            break
        if code == 256:
            code_size = 9
            dict_entries = [bytes([i]) for i in range(256)] + [b"", b""]
            prev_seq = None
            continue
        if code < len(dict_entries):
            entry = dict_entries[code]
        elif code == len(dict_entries) and prev_seq is not None:
            entry = prev_seq + prev_seq[:1]
        else:
            raise AssertionError(f"Invalid LZW code {code} at table size {len(dict_entries)}")
        out.extend(entry)
        if prev_seq is not None and len(dict_entries) < 4096:
            dict_entries.append(prev_seq + entry[:1])
            if len(dict_entries) == (1 << code_size) and code_size < 12:
                code_size += 1
        prev_seq = entry
    return out


class V330VideoToGifTests(unittest.TestCase):
    def test_lzw_bit_width_and_4096_clear_roundtrip(self) -> None:
        # Pseudo-random 12,000-pixel sequence that fills >4096 dictionary entries and triggers clear reset
        seq = [((i * 73 + (i >> 3) * 19) % 256) for i in range(12_000)]
        encoded = _encode_gif_lzw_reference(seq)
        decoded = _decode_gif_lzw_reference(encoded)
        self.assertEqual(decoded, seq)

    def test_video_gif_js_and_text_editor_contracts(self) -> None:
        vgif_path = REPO_ROOT / "web" / "js" / "editors" / "video-gif.js"
        self.assertTrue(vgif_path.is_file())
        vgif_src = vgif_path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
        self.assertIn("MAX_VIDEO_GIF_SECONDS = 60", vgif_src)
        self.assertIn("仅支持低于 60 秒的视频", vgif_src)
        self.assertIn("export class Gif89aEncoder", vgif_src)
        self.assertIn("export async function convertVideoFileToGifDataUrl", vgif_src)

        ted_src = (REPO_ROOT / "web" / "js" / "editors" / "text-editor.js").read_text(encoding="utf-8")
        self.assertIn("convertVideoFileToGifDataUrl", ted_src)
        self.assertIn("video/*", ted_src)
        self.assertIn("已插入动图", ted_src)

    def test_vault_gif_asset_roundtrip_and_sync_mime(self) -> None:
        self.assertEqual(_MIME_TO_EXT["image/gif"], ".gif")
        self.assertEqual(_EXT_TO_MIME[".gif"], "image/gif")

        sample_gif = (
            b"GIF89a\x02\x00\x02\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff"
            b"!\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
            b"!\xf9\x04\x04\x08\x00\x00\x00,\x00\x00\x00\x00\x02\x00\x02\x00\x00"
            + _encode_gif_lzw_reference([0, 1, 1, 0])
            + b";"
        )
        b64 = base64.b64encode(sample_gif).decode("ascii")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            v = VaultManager(Path(tmp))
            v.init_vault("local", "")
            aid, mime = v.save_asset(f"data:image/gif;base64,{b64}", "image/gif")
            self.assertEqual(mime, "image/gif")
            raw_out, mime_out = v.get_asset_bytes(aid)
            self.assertEqual(mime_out, "image/gif")
            self.assertEqual(raw_out, sample_gif)

            md = f"演示步骤\n\n![动图](asset://{aid})"
            html = markdown_to_html(md)
            self.assertIn(aid, html)
            self.assertIn(aid, collect_note_asset_ids({"type": "text", "content": {"html": html, "markdown": md}}))
            self.assertIn(f"asset://{aid}", html_to_markdown(html))

    def test_v331_linear_image_resize_contracts(self) -> None:
        tmt_src = (REPO_ROOT / "web" / "js" / "editors" / "text-media-table.js").read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
        self.assertIn("export function computeLinearImageResizePct(startPct, dxPx, hostWidthPx, dir = 1)", tmt_src)
        self.assertIn("rh.setPointerCapture?.(e.pointerId)", tmt_src)
        self.assertIn("rawPct.toFixed(2)}%", tmt_src)

        css_src = (REPO_ROOT / "web" / "styles" / "app.css").read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
        self.assertIn("max-height: none;", css_src)
        self.assertIn("object-fit: initial;", css_src)
        self.assertIn("touch-action: none;", css_src)


if __name__ == "__main__":
    unittest.main()
