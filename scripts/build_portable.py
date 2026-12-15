"""Build RunNote desktop packages:
- Windows (`win32`): directory-mode `dist/RunNote/RunNote.exe` (`_internal/`) + `dist/RunNote-windows-x64.zip` + `dist/RunNote-windows-x64-setup.exe`
- macOS (`darwin`): native `dist/RunNote.app` + ad-hoc signed `dist/RunNote-macos-<arch>.dmg`
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BUILD_DIR = ROOT / "build"
DIST_DIR = ROOT / "dist"
VENDOR_DIR = ROOT / "vendor"
ICON_ICO_PATH = BUILD_DIR / "runnote.ico"
ICON_ICNS_PATH = BUILD_DIR / "runnote.icns"
TRAY_PNG_PATH = BUILD_DIR / "runnote_tray.png"

BUNDLE_ID = "com.yellowdking.runnote"
SYNCTOOL_REPO = "yellowdking/synctool"
SYNCTOOL_FALLBACK_TAG = "v0.5.0"

EXCLUDED_STDLIB_MODULES = [
    "tkinter",
    "unittest",
    "pydoc",
    "doctest",
    "xmlrpc",
    "test",
]

VISION_OCR_SWIFT_SOURCE = """import Foundation
import Vision
import ImageIO

struct OcrBox: Codable { let text: String; let x: Double; let y: Double; let w: Double; let h: Double }
struct OcrOut: Codable { let ok: Bool; let width: Int; let height: Int; let lines: [String]; let boxes: [OcrBox]; let labels: [String] }
let rawArgs = Array(CommandLine.arguments.dropFirst())
let classifyOnly = rawArgs.contains("--classify")
let pathArgs = rawArgs.filter { !$0.hasPrefix("--") }
guard let imgPath = pathArgs.first else {
    print("{\\"ok\\":false,\\"width\\":0,\\"height\\":0,\\"lines\\":[],\\"boxes\\":[],\\"labels\\":[]}")
    exit(1)
}
let fileURL = URL(fileURLWithPath: imgPath)
guard let src = CGImageSourceCreateWithURL(fileURL as CFURL, nil),
      let cgImg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
    print("{\\"ok\\":false,\\"width\\":0,\\"height\\":0,\\"lines\\":[],\\"boxes\\":[],\\"labels\\":[]}")
    exit(2)
}
let handler = VNImageRequestHandler(cgImage: cgImg, options: [:])
if classifyOnly {
    var clsLabels: [String] = []
    let clsReq = VNClassifyImageRequest { request, _ in
        guard let obs = request.results as? [VNClassificationObservation] else { return }
        for item in obs where item.confidence >= 0.12 {
            clsLabels.append(item.identifier)
            if clsLabels.count >= 16 { break }
        }
    }
    do {
        try handler.perform([clsReq])
        let data = try JSONEncoder().encode(OcrOut(ok: true, width: cgImg.width, height: cgImg.height, lines: [], boxes: [], labels: clsLabels))
        if let jsonStr = String(data: data, encoding: .utf8) { print(jsonStr) }
        exit(0)
    } catch {
        print("{\\"ok\\":false,\\"width\\":0,\\"height\\":0,\\"lines\\":[],\\"boxes\\":[],\\"labels\\":[]}")
        exit(3)
    }
}
var recognized: [String] = []
var outBoxes: [OcrBox] = []
let req = VNRecognizeTextRequest { request, _ in
    guard let obs = request.results as? [VNRecognizedTextObservation] else { return }
    for item in obs {
        if let top = item.topCandidates(1).first?.string.trimmingCharacters(in: .whitespacesAndNewlines), !top.isEmpty {
            recognized.append(top)
            let bb = item.boundingBox
            let topY = max(0.0, min(1.0, Double(1.0 - bb.origin.y - bb.size.height)))
            outBoxes.append(OcrBox(text: top, x: Double(bb.origin.x), y: topY, w: Double(bb.size.width), h: Double(bb.size.height)))
        }
    }
}
req.recognitionLevel = .accurate
req.usesLanguageCorrection = true
req.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US", "ja-JP", "ko-KR"]
do {
    try handler.perform([req])
    let data = try JSONEncoder().encode(OcrOut(ok: true, width: cgImg.width, height: cgImg.height, lines: recognized, boxes: outBoxes, labels: []))
    if let jsonStr = String(data: data, encoding: .utf8) { print(jsonStr) }
} catch {
    print("{\\"ok\\":false,\\"width\\":0,\\"height\\":0,\\"lines\\":[],\\"boxes\\":[],\\"labels\\":[]}")
    exit(3)
}
"""


def _optional_offline_ai_flags() -> list[str]:
    flags: list[str] = []
    for pkg in (
        "sherpa_onnx",
        "ctranslate2",
        "tokenizers",
        "rapidocr",
        "onnxruntime",
        "pyclipper",
        "shapely",
        "omegaconf",
    ):
        if importlib.util.find_spec(pkg) is not None:
            flags.extend(["--collect-all", pkg])
    if importlib.util.find_spec("cv2") is not None:
        flags.extend(["--collect-binaries", "cv2", "--collect-submodules", "cv2"])
    if importlib.util.find_spec("av") is not None:
        flags.extend(["--collect-binaries", "av", "--collect-submodules", "av"])
    if importlib.util.find_spec("PIL") is not None:
        flags.extend(["--collect-submodules", "PIL"])
    return flags


def ensure_offline_models(target_dir: Path | None = None) -> Path | None:
    """Provision SenseVoice ASR + Silero VAD + Diarization + GTCRN + NLLB-600M + PP-OCRv6 models into `vendor/offline_models`."""
    dest = target_dir if target_dir is not None else (VENDOR_DIR / "offline_models")
    shutil.rmtree(dest / "tts", ignore_errors=True)
    if os.environ.get("RUNNOTE_SKIP_OFFLINE_MODELS", "").strip() == "1":
        return None
    from runnote.domains.offline_ai import ensure_offline_models as _provision

    print(f"[INFO] Ensuring offline AI models in {dest} ...")
    return _provision(dest)


def compile_macos_vision_ocr_helper(dest_bin: Path) -> Path | None:
    """Compile native macOS `Vision` framework CLI helper via `xcrun swiftc -O`."""
    if sys.platform != "darwin":
        return None
    swift_src = BUILD_DIR / "runnote_vision_ocr.swift"
    swift_src.parent.mkdir(parents=True, exist_ok=True)
    dest_bin.parent.mkdir(parents=True, exist_ok=True)
    swift_src.write_text(VISION_OCR_SWIFT_SOURCE, encoding="utf-8")
    cmd = ["xcrun", "swiftc", "-O", str(swift_src), "-o", str(dest_bin)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not dest_bin.is_file():
        print(f"[WARN] swiftc Vision helper build failed: {proc.stderr}", file=sys.stderr)
        return None
    os.chmod(dest_bin, 0o755)
    return dest_bin


def read_app_version() -> str:
    ver_file = ROOT / "VERSION"
    if ver_file.is_file():
        val = ver_file.read_text(encoding="utf-8").strip().lstrip("v")
        if val:
            return val
    return "2.0.0"


def resolve_synctool_target(
    plat: str | None = None,
    machine: str | None = None,
) -> tuple[str, str, str]:
    """Return `(release_asset_name, local_binary_name, arch_label)` for the target OS/CPU."""
    eff_plat = plat or sys.platform
    eff_mach = (machine or platform.machine() or "").strip().lower()
    if eff_plat == "win32":
        return ("synctool_windows_amd64.exe", "synctool.exe", "x64")
    if eff_plat == "darwin":
        if eff_mach in ("arm64", "aarch64"):
            return ("synctool_darwin_arm64", "synctool", "arm64")
        return ("synctool_darwin_amd64", "synctool", "x64")
    if eff_mach in ("arm64", "aarch64"):
        return ("synctool_linux_arm64", "synctool", "arm64")
    return ("synctool_linux_amd64", "synctool", "x64")


# Backward-compatible constant for callers expecting SYNCTOOL_ASSET_NAME
SYNCTOOL_ASSET_NAME = resolve_synctool_target()[0]


def _encode_png_rgba(w: int, h: int, rows: bytes) -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )


_ICON_MASTER_CACHE: dict[tuple[bool, int], Any] = {}


def _render_runnote_icon_master(*, compact: bool = False, master_size: int = 1024):
    """Render supersampled glacial-jade squircle + beautified RunNote monogram RGBA master."""
    key = (bool(compact), int(master_size))
    cached = _ICON_MASTER_CACHE.get(key)
    if cached is not None:
        return cached

    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    S = int(master_size)
    yy, xx = np.mgrid[0:S, 0:S].astype(np.float32)
    cx = cy = (S - 1) * 0.5

    half = S * (0.456 if compact else 0.432)
    rad = S * (0.225 if compact else 0.216)
    ax = np.abs(xx - cx) - (half - rad)
    ay = np.abs(yy - cy) - (half - rad)
    dx = np.maximum(ax, 0.0)
    dy = np.maximum(ay, 0.0)
    inside = np.minimum(np.maximum(ax, ay), 0.0)
    p = 2.35
    sdf_bg = ((dx ** p + dy ** p) ** (1.0 / p)) - rad + inside

    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    if not compact:
        sh_dy = S * 0.018
        ays = np.abs((yy - sh_dy) - cy) - (half - rad)
        dys = np.maximum(ays, 0.0)
        ins = np.minimum(np.maximum(ax, ays), 0.0)
        sdf_sh = ((dx ** p + dys ** p) ** (1.0 / p)) - rad + ins
        sh_a = (np.clip(1.0 - np.maximum(sdf_sh, 0.0) / (S * 0.032), 0.0, 1.0) ** 2.2) * np.where(
            sdf_bg > -1.0, 0.22, 0.0
        )
        canvas = Image.fromarray(
            np.dstack(
                [
                    np.full((S, S), 8, dtype=np.uint8),
                    np.full((S, S), 26, dtype=np.uint8),
                    np.full((S, S), 30, dtype=np.uint8),
                    (sh_a * 255).astype(np.uint8),
                ]
            ),
            mode="RGBA",
        )

    aa_w = max(1.0, S / 256.0)
    bg_alpha = np.clip(0.5 - sdf_bg / aa_w, 0.0, 1.0)
    t_diag = np.clip(((xx - (cx - half)) + (yy - (cy - half)) * 1.08) / (2.08 * 2.0 * half), 0.0, 1.0)
    glow_d = np.sqrt(((xx - S * 0.28) / (S * 0.62)) ** 2 + ((yy - S * 0.22) / (S * 0.56)) ** 2)
    glow = np.clip(1.0 - glow_d, 0.0, 1.0) ** 1.9

    # Glacial-jade gradient ("冰玉底釉"): #7DD0CE -> #2E8B8A -> #154752
    r_bg = 96.0 * (1.0 - t_diag) + 21.0 * t_diag + 34.0 * glow
    g_bg = 192.0 * (1.0 - t_diag) + 76.0 * t_diag + 32.0 * glow
    b_bg = 190.0 * (1.0 - t_diag) + 86.0 * t_diag + 30.0 * glow

    # Translucent glacial facet sheen across upper-left diagonal
    sheen = np.clip(1.0 - ((xx + yy * 0.85) / (S * 1.15)), 0.0, 1.0) ** 2.4 * 0.14
    r_bg = r_bg * (1.0 - sheen) + 230.0 * sheen
    g_bg = g_bg * (1.0 - sheen) + 252.0 * sheen
    b_bg = b_bg * (1.0 - sheen) + 252.0 * sheen

    inner_gate = np.clip((-sdf_bg - S * 0.004) / (S * 0.008), 0.0, 1.0)
    rim_band = np.clip(1.0 - np.abs(sdf_bg + S * 0.011) / (S * 0.008), 0.0, 1.0) * inner_gate
    top_w = np.clip(1.0 - (yy - (cy - half)) / (half * 1.30), 0.0, 1.0)
    rim = rim_band * top_w * 0.34
    r_bg = np.clip(r_bg * (1.0 - rim) + 226.0 * rim, 0, 255)
    g_bg = np.clip(g_bg * (1.0 - rim) + 252.0 * rim, 0, 255)
    b_bg = np.clip(b_bg * (1.0 - rim) + 252.0 * rim, 0, 255)

    bg_img = Image.fromarray(
        np.dstack(
            [
                r_bg.astype(np.uint8),
                g_bg.astype(np.uint8),
                b_bg.astype(np.uint8),
                (bg_alpha * 255).astype(np.uint8),
            ]
        ),
        mode="RGBA",
    )
    canvas = Image.alpha_composite(canvas, bg_img)

    # Canonical 108-unit monogram coordinates mapped onto S x S
    scale = S / 108.0
    if compact:
        # Slightly bolder & wider proportions for <=32px taskbar/tray legibility
        lx, rx = 43.0 * scale, 65.0 * scale
        ty, by = 24.5 * scale, 83.5 * scale
        hx0, hx1, hy = 24.5 * scale, 83.5 * scale, 54.0 * scale
        c1 = (75.2 * scale, 37.8 * scale)
        c2 = (32.8 * scale, 70.2 * scale)
        stroke_w = max(2, int(round(6.6 * scale)))
    else:
        lx, rx = 44.5 * scale, 63.5 * scale
        ty, by = 26.5 * scale, 81.5 * scale
        hx0, hx1, hy = 27.5 * scale, 80.5 * scale, 54.0 * scale
        c1 = (73.8 * scale, 38.8 * scale)
        c2 = (34.2 * scale, 69.2 * scale)
        stroke_w = max(3, int(round(5.4 * scale)))

    def _qbez(p0: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float], n: int = 48):
        pts = []
        for i in range(n + 1):
            t = i / n
            mt = 1.0 - t
            pts.append(
                (
                    mt * mt * p0[0] + 2.0 * mt * t * p1[0] + t * t * p2[0],
                    mt * mt * p0[1] + 2.0 * mt * t * p1[1] + t * t * p2[1],
                )
            )
        return pts

    top_right_curve = _qbez((rx, ty), c1, (hx1, hy), n=240)
    bottom_left_curve = _qbez((hx0, hy), c2, (lx, by), n=240)

    # Translucent crystalline facet fills inside symmetric wings
    facets = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    df = ImageDraw.Draw(facets)
    df.polygon(top_right_curve + [(rx, hy)], fill=(230, 253, 253, 74))
    df.polygon(bottom_left_curve + [(lx, hy)], fill=(208, 248, 250, 58))
    canvas = Image.alpha_composite(canvas, facets)

    strokes_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ds = ImageDraw.Draw(strokes_layer)
    stroke_col = (244, 254, 254, 255)
    r = stroke_w * 0.5
    ds.rounded_rectangle([lx - r, ty - r, lx + r, by + r], radius=r, fill=stroke_col)
    ds.rounded_rectangle([rx - r, ty - r, rx + r, by + r], radius=r, fill=stroke_col)
    ds.rounded_rectangle([hx0 - r, hy - r, hx1 + r, hy + r], radius=r, fill=stroke_col)
    for px, py in top_right_curve:
        ds.ellipse([px - r, py - r, px + r, py + r], fill=stroke_col)
    for px, py in bottom_left_curve:
        ds.ellipse([px - r, py - r, px + r, py + r], fill=stroke_col)

    # Subtle cool drop shadow beneath monogram strokes
    if not compact:
        sh_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        sh_alpha = strokes_layer.getchannel("A").point(lambda a: int(a * 0.34))
        sh_tinted = Image.merge(
            "RGBA",
            (
                Image.new("L", (S, S), 7),
                Image.new("L", (S, S), 30),
                Image.new("L", (S, S), 36),
                sh_alpha,
            ),
        )
        sh_layer.paste(sh_tinted, (0, int(round(1.6 * scale))))
        sh_layer = sh_layer.filter(ImageFilter.GaussianBlur(radius=S * 0.012))
        sh_arr = np.array(sh_layer)
        sh_arr[..., 3] = (sh_arr[..., 3].astype(np.float32) * bg_alpha).astype(np.uint8)
        canvas = Image.alpha_composite(canvas, Image.fromarray(sh_arr, mode="RGBA"))

    result = Image.alpha_composite(canvas, strokes_layer)
    _ICON_MASTER_CACHE[key] = result
    return result


def _render_icon_image_at_size(size: int):
    from PIL import Image

    sz = max(16, int(size))
    master = _render_runnote_icon_master(compact=(sz <= 32), master_size=512 if sz <= 32 else 1024)
    if master.size == (sz, sz):
        return master.copy()
    return master.resize((sz, sz), Image.Resampling.LANCZOS)


def _encode_ico_bmp_dib(img_rgba) -> bytes:
    """Encode 32-bit BGRA bottom-up BITMAPINFOHEADER + XOR + 1-bit AND mask for Win32 GDI ICO frames."""
    import numpy as np

    w, h = img_rgba.size
    arr = np.array(img_rgba.convert("RGBA"), dtype=np.uint8)
    bgra = arr[::-1, :, [2, 1, 0, 3]].tobytes()
    row_bytes = ((w + 31) // 32) * 4
    and_mask = bytearray(row_bytes * h)
    alpha_bu = arr[::-1, :, 3]
    for y in range(h):
        for x in range(w):
            if alpha_bu[y, x] == 0:
                and_mask[y * row_bytes + (x >> 3)] |= 0x80 >> (x & 7)
    bih = struct.pack("<IIIHHIIIIII", 40, w, h * 2, 1, 32, 0, len(bgra) + len(and_mask), 0, 0, 0, 0)
    return bih + bgra + bytes(and_mask)


def _make_png_rgba(size: int) -> bytes:
    """Generate supersampled RGBA PNG icon bytes at `size x size`."""
    import io

    im = _render_icon_image_at_size(size)
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def generate_ico(dest: Path, sizes: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)) -> Path:
    """Generate a crisp multi-DPI Windows `.ico` file (32-bit BMP DIB for <256, PNG for 256)."""
    import io

    dest.parent.mkdir(parents=True, exist_ok=True)
    images: list[tuple[int, bytes]] = []
    for sz in sizes:
        im = _render_icon_image_at_size(sz)
        if sz >= 256:
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
            images.append((sz, buf.getvalue()))
        else:
            images.append((sz, _encode_ico_bmp_dib(im)))
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = bytearray()
    blobs = bytearray()
    for sz, frame_data in images:
        dim = 0 if sz >= 256 else sz
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(frame_data), offset))
        blobs.extend(frame_data)
        offset += len(frame_data)
    dest.write_bytes(header + bytes(entries) + bytes(blobs))
    return dest


def _pack_icns_binary(png_by_size: dict[int, bytes]) -> bytes:
    """Pack PNG frames directly into Apple ICNS container (`icns` magic + big-endian chunks)."""
    tag_map = (
        (16, b"icp4"),
        (32, b"icp5"),
        (64, b"icp6"),
        (128, b"ic07"),
        (256, b"ic08"),
        (512, b"ic09"),
        (1024, b"ic10"),
    )
    chunks = bytearray()
    for sz, tag in tag_map:
        png = png_by_size.get(sz)
        if not png:
            continue
        chunks.extend(tag)
        chunks.extend(struct.pack(">I", 8 + len(png)))
        chunks.extend(png)
    return b"icns" + struct.pack(">I", 8 + len(chunks)) + bytes(chunks)


def generate_icns(dest: Path) -> Path:
    """Generate macOS `.icns` via `iconutil -c icns` (with pure-Python ICNS container fallback)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    needed_sizes = (16, 32, 64, 128, 256, 512, 1024)
    png_cache = {sz: _make_png_rgba(sz) for sz in needed_sizes}

    if sys.platform == "darwin" and shutil.which("iconutil"):
        iconset_dir = dest.parent / "runnote.iconset"
        if iconset_dir.exists():
            shutil.rmtree(iconset_dir, ignore_errors=True)
        iconset_dir.mkdir(parents=True, exist_ok=True)
        iconset_files = {
            "icon_16x16.png": 16,
            "icon_16x16@2x.png": 32,
            "icon_32x32.png": 32,
            "icon_32x32@2x.png": 64,
            "icon_128x128.png": 128,
            "icon_128x128@2x.png": 256,
            "icon_256x256.png": 256,
            "icon_256x256@2x.png": 512,
            "icon_512x512.png": 512,
            "icon_512x512@2x.png": 1024,
        }
        for fname, sz in iconset_files.items():
            (iconset_dir / fname).write_bytes(png_cache[sz])
        proc = subprocess.run(
            ["iconutil", "-c", "icns", "-o", str(dest), str(iconset_dir)],
            capture_output=True,
            text=True,
        )
        shutil.rmtree(iconset_dir, ignore_errors=True)
        if proc.returncode == 0 and dest.is_file() and dest.stat().st_size > 256:
            return dest

    dest.write_bytes(_pack_icns_binary(png_cache))
    return dest


def _http_get_bytes(url: str, timeout: int = 30) -> bytes:
    headers = {"User-Agent": "RunNote-Portable-Builder/1.4"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and "github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _binary_matches_version(path: Path, expected_tag: str = SYNCTOOL_FALLBACK_TAG) -> bool:
    """Return True iff `path` runs `version` cleanly and reports `expected_tag`."""
    want = (expected_tag or "").strip().lstrip("v")
    if not want or not path.is_file():
        return False
    try:
        if sys.platform != "win32":
            os.chmod(path, 0o755)
        proc = subprocess.run(
            [str(path), "version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=5,
        )
        out = f"{proc.stdout or ''} {proc.stderr or ''}"
        return proc.returncode == 0 and want in out
    except Exception:
        return False


def ensure_synctool_binary(expected_tag: str = SYNCTOOL_FALLBACK_TAG) -> Path | None:
    """Ensure `vendor/synctool(.exe)` exists for the current OS/arch, downloading if needed."""
    asset_name, local_name, _arch = resolve_synctool_target()
    target = VENDOR_DIR / local_name
    if target.is_file() and target.stat().st_size > 100_000:
        if _binary_matches_version(target, expected_tag):
            return target
        print(f"[INFO] Cached {local_name} does not match {expected_tag}; refreshing ...")

    VENDOR_DIR.mkdir(parents=True, exist_ok=True)
    tag_clean = (expected_tag or SYNCTOOL_FALLBACK_TAG).strip()
    if not tag_clean.startswith("v"):
        tag_clean = f"v{tag_clean}"

    candidates: list[tuple[str, str | None]] = [
        (
            f"https://github.com/{SYNCTOOL_REPO}/releases/download/{tag_clean}/{asset_name}",
            f"https://github.com/{SYNCTOOL_REPO}/releases/download/{tag_clean}/SHA256SUMS.txt",
        )
    ]

    try:
        rel_data = json.loads(
            _http_get_bytes(f"https://api.github.com/repos/{SYNCTOOL_REPO}/releases/latest", timeout=15).decode("utf-8")
        )
        latest_dl = None
        latest_sums = None
        for asset in rel_data.get("assets", []):
            if asset.get("name") == asset_name:
                latest_dl = asset["browser_download_url"]
            elif asset.get("name") == "SHA256SUMS.txt":
                latest_sums = asset["browser_download_url"]
        if latest_dl and all(latest_dl != u for u, _ in candidates):
            candidates.append((latest_dl, latest_sums))
    except Exception as exc:
        print(f"[WARN] Latest release lookup skipped ({exc})")

    for download_url, sums_url in candidates:
        print(f"[INFO] Downloading {asset_name} from {download_url} ...")
        try:
            raw = _http_get_bytes(download_url, timeout=60)
            if sums_url:
                try:
                    sums_text = _http_get_bytes(sums_url, timeout=15).decode("utf-8", errors="ignore")
                    expected = None
                    for line in sums_text.splitlines():
                        parts = line.strip().split()
                        if len(parts) >= 2 and parts[-1].lstrip("*") == asset_name:
                            expected = parts[0].lower()
                            break
                    if expected:
                        actual = hashlib.sha256(raw).hexdigest().lower()
                        if actual != expected:
                            raise RuntimeError(f"SHA-256 mismatch: {actual} != {expected}")
                        print(f"[OK] Verified {asset_name} SHA-256 ({actual[:12]}...)")
                except RuntimeError:
                    raise
                except Exception as exc:
                    print(f"[WARN] Could not verify SHA256SUMS.txt: {exc}")

            tmp = target.with_name(f".{local_name}.{os.getpid()}.tmp")
            tmp.write_bytes(raw)
            if sys.platform != "win32":
                os.chmod(tmp, 0o755)
            _replace_with_retry(tmp, target)
            if sys.platform != "win32":
                os.chmod(target, 0o755)
            print(f"[OK] Cached {local_name} ({len(raw)} bytes) -> {target}")
            return target
        except urllib.error.HTTPError as exc:
            print(f"[WARN] Candidate {download_url} returned HTTP {exc.code}; trying fallback ...")
            continue
        except Exception as exc:
            print(f"[WARN] Failed downloading from {download_url}: {exc}", file=sys.stderr)
            continue

    return None


MACOS_ENTITLEMENTS: dict[str, bool] = {
    "com.apple.security.cs.allow-unsigned-executable-memory": True,
    "com.apple.security.cs.disable-library-validation": True,
    "com.apple.security.device.audio-input": True,
}


def _replace_with_retry(src: Path, dst: Path, retries: int = 6) -> None:
    """Replace `dst` with `src`, retrying transient Windows AV/Indexer sharing violations."""
    last_err: OSError | None = None
    try:
        for attempt in range(max(1, retries)):
            try:
                os.replace(src, dst)
                return
            except OSError as exc:
                last_err = exc
                winerr = getattr(exc, "winerror", None)
                if sys.platform == "win32" and (isinstance(exc, PermissionError) or winerr in (5, 32)):
                    if attempt + 1 < retries:
                        time.sleep(0.05 * (2**attempt))
                        continue
                raise
        if last_err is not None:
            raise last_err
    finally:
        if src.exists():
            try:
                src.unlink(missing_ok=True)
            except OSError:
                pass


def write_macos_entitlements(entitlements_path: Path) -> Path:
    """Write minimal macOS hardened/ad-hoc entitlements required for Python ctypes/libffi & PyObjC."""
    entitlements_path.parent.mkdir(parents=True, exist_ok=True)
    with open(entitlements_path, "wb") as f:
        plistlib.dump(MACOS_ENTITLEMENTS, f)
    return entitlements_path


def sign_macos_app_bundle(app_bundle: Path, entitlements_path: Path) -> list[list[str]]:
    """Sign `RunNote.app` strictly inside-out without deprecated `--deep` signing.

    Order:
    1. `.dylib` / `.so` / `synctool` / extensionless framework binaries (`Python.framework/Versions/*/Python`)
    2. `*.framework` bundles (deepest first)
    3. `Contents/MacOS/RunNote` (with minimal `libffi` entitlements)
    4. `RunNote.app` (with minimal `libffi` entitlements) + `codesign --verify --deep --strict`
    """
    contents_dir = app_bundle / "Contents"
    main_bin = contents_dir / "MacOS" / "RunNote"
    executed: list[list[str]] = []

    def _run_checked(cmd: list[str], *, check: bool = True) -> None:
        executed.append(cmd)
        subprocess.run(cmd, check=check)

    _run_checked(["xattr", "-cr", str(app_bundle)], check=False)

    leaf_machos: list[Path] = []
    framework_dirs: list[Path] = []
    seen_leafs: set[Path] = set()

    for dirpath, dirnames, filenames in os.walk(contents_dir):
        cur_dir = Path(dirpath)
        for dname in dirnames:
            if dname.endswith(".framework"):
                fw_path = cur_dir / dname
                if not fw_path.is_symlink():
                    framework_dirs.append(fw_path)

        enclosing_fw_stem: str | None = None
        for part in cur_dir.parts:
            if part.endswith(".framework"):
                enclosing_fw_stem = part[: -len(".framework")]

        for fn in filenames:
            p = cur_dir / fn
            if p.is_symlink() or p == main_bin:
                continue
            is_shared_ext = fn.endswith(".dylib") or fn.endswith(".so")
            is_synctool = fn in ("synctool", "runnote_vision_ocr")
            is_fw_binary = enclosing_fw_stem is not None and fn == enclosing_fw_stem and "." not in fn
            if is_shared_ext or is_synctool or is_fw_binary:
                if p not in seen_leafs:
                    seen_leafs.add(p)
                    leaf_machos.append(p)

    leaf_machos.sort(key=lambda p: (-len(p.parts), str(p)))
    framework_dirs.sort(key=lambda p: (-len(p.parts), str(p)))

    for leaf in leaf_machos:
        _run_checked(["codesign", "--force", "--sign", "-", str(leaf)])

    for fw_dir in framework_dirs:
        _run_checked(["codesign", "--force", "--sign", "-", str(fw_dir)])

    if main_bin.is_file():
        _run_checked(
            [
                "codesign",
                "--force",
                "--entitlements",
                str(entitlements_path),
                "--sign",
                "-",
                str(main_bin),
            ]
        )

    _run_checked(
        [
            "codesign",
            "--force",
            "--entitlements",
            str(entitlements_path),
            "--sign",
            "-",
            str(app_bundle),
        ]
    )
    _run_checked(["codesign", "--verify", "--deep", "--strict", str(app_bundle)])
    return executed


def patch_macos_info_plist(plist_path: Path, version: str) -> dict[str, Any]:
    """Update macOS `Contents/Info.plist` with Retina, Dark Mode, Local Network & ATS keys."""
    info: dict[str, Any] = {}
    if plist_path.is_file():
        with open(plist_path, "rb") as f:
            loaded = plistlib.load(f)
            if isinstance(loaded, dict):
                info.update(loaded)

    info.update(
        {
            "CFBundleName": "RunNote",
            "CFBundleDisplayName": "润记",
            "CFBundleIdentifier": BUNDLE_ID,
            "CFBundleShortVersionString": version,
            "CFBundleVersion": version,
            "CFBundleLocalizations": ["zh_CN", "zh-Hans"],
            "LSMinimumSystemVersion": "12.0",
            "LSMultipleInstancesProhibited": True,
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,
            "NSLocalNetworkUsageDescription": "用于局域网设备扫描与同步服务连接",
            "NSMicrophoneUsageDescription": "用于录制语音笔记",
            "NSAppTransportSecurity": {
                "NSAllowsArbitraryLoads": True,
            },
        }
    )
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    with open(plist_path, "wb") as f:
        plistlib.dump(info, f)
    return info


def _build_macos(
    web_dir: Path,
    synctool_bin: Path,
    entry_script: Path,
    exclude_flags: list[str],
    models_dir: Path | None = None,
) -> int:
    from runnote.tray import make_template_tray_png

    version = read_app_version()
    _asset_name, _local_name, arch_label = resolve_synctool_target("darwin")
    icns = generate_icns(ICON_ICNS_PATH)
    TRAY_PNG_PATH.parent.mkdir(parents=True, exist_ok=True)
    TRAY_PNG_PATH.write_bytes(make_template_tray_png(36))
    os.chmod(synctool_bin, 0o755)

    app_bundle = DIST_DIR / "RunNote.app"
    if app_bundle.exists():
        shutil.rmtree(app_bundle, ignore_errors=True)
    legacy_onedir = DIST_DIR / "RunNote"
    if legacy_onedir.exists():
        shutil.rmtree(legacy_onedir, ignore_errors=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--noupx",
        "--onedir",
        "--windowed",
        "--name",
        "RunNote",
        "--osx-bundle-identifier",
        BUNDLE_ID,
        "--icon",
        str(icns),
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR / "pyinstaller"),
        "--specpath",
        str(BUILD_DIR),
        "--paths",
        str(ROOT),
        "--add-data",
        f"{web_dir}:web",
        "--add-data",
        f"{TRAY_PNG_PATH}:.",
        "--add-binary",
        f"{synctool_bin}:bin",
        *exclude_flags,
        "--collect-all",
        "webview",
        "--collect-all",
        "pypdfium2_raw",
        "--collect-all",
        "pypdfium2",
        "--collect-submodules",
        "runnote",
        *_optional_offline_ai_flags(),
        "--hidden-import",
        "objc",
        "--hidden-import",
        "AppKit",
        "--hidden-import",
        "Foundation",
        "--hidden-import",
        "WebKit",
        "--hidden-import",
        "UniformTypeIdentifiers",
        "--hidden-import",
        "PyObjCTools.AppHelper",
        "--hidden-import",
        "cryptography.hazmat.primitives.kdf.argon2",
        "--hidden-import",
        "runnote.mac_window",
        "--hidden-import",
        "runnote.win_dwm",
        "--hidden-import",
        "runnote.lan_scan",
        "--hidden-import",
        "runnote.tray",
        "--hidden-import",
        "runnote.sync_engine",
        "--hidden-import",
        "runnote.sync_room_bridge",
        "--hidden-import",
        "runnote.qr_codec",
        "--hidden-import",
        "runnote.vault_codec",
        "--hidden-import",
        "runnote.ocr_client",
        "--hidden-import",
        "runnote.voice_client",
        "--hidden-import",
        "runnote.office_codec",
        "--hidden-import",
        "runnote.office_legacy",
        "--hidden-import",
        "runnote.pdf_tools",
        str(entry_script),
    ]
    print("Running:", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        return proc.returncode

    if not app_bundle.is_dir():
        print(f"[ERROR] Expected macOS app bundle missing: {app_bundle}", file=sys.stderr)
        return 1

    # Compile native Vision OCR helper & bundle offline models into Contents/Resources/models
    compile_macos_vision_ocr_helper(app_bundle / "Contents" / "MacOS" / "runnote_vision_ocr")
    if models_dir is not None and models_dir.is_dir():
        res_models = app_bundle / "Contents" / "Resources" / "models"
        if res_models.exists():
            shutil.rmtree(res_models, ignore_errors=True)
        shutil.copytree(models_dir, res_models)
        shutil.rmtree(res_models / "tts", ignore_errors=True)

    # Ensure executable permissions on main launcher & bundled helper binaries
    main_bin = app_bundle / "Contents" / "MacOS" / "RunNote"
    if main_bin.is_file():
        os.chmod(main_bin, 0o755)
    for dirpath, _dirnames, filenames in os.walk(app_bundle / "Contents"):
        for fn in filenames:
            if fn in ("synctool", "runnote_vision_ocr"):
                p = Path(dirpath) / fn
                if not p.is_symlink():
                    os.chmod(p, 0o755)

    patch_macos_info_plist(app_bundle / "Contents" / "Info.plist", version)

    # Strip extended attributes & apply mandatory inside-out ad-hoc signature + libffi entitlements
    entitlements_path = write_macos_entitlements(BUILD_DIR / "entitlements.macos.plist")
    sign_macos_app_bundle(app_bundle, entitlements_path)

    # Package compressed UDZO .dmg with /Applications drag-install symlink
    dmg_root = BUILD_DIR / f"dmg-root-{arch_label}"
    if dmg_root.exists():
        shutil.rmtree(dmg_root, ignore_errors=True)
    dmg_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(app_bundle, dmg_root / "RunNote.app", symlinks=True)
    os.symlink("/Applications", dmg_root / "Applications")

    dmg_path = DIST_DIR / f"RunNote-macos-{arch_label}.dmg"
    if dmg_path.exists():
        dmg_path.unlink()

    dmg_cmd = [
        "hdiutil",
        "create",
        "-volname",
        "RunNote",
        "-srcfolder",
        str(dmg_root),
        "-ov",
        "-format",
        "UDZO",
        str(dmg_path),
    ]
    rc = subprocess.run(dmg_cmd).returncode
    if rc != 0:
        time.sleep(2.0)
        rc = subprocess.run(dmg_cmd).returncode
    shutil.rmtree(dmg_root, ignore_errors=True)
    if rc != 0 or not dmg_path.is_file():
        print(f"[ERROR] Failed creating DMG archive: {dmg_path}", file=sys.stderr)
        return 1

    size_mb = dmg_path.stat().st_size / (1024 * 1024)
    print(f"\n[OK] macOS app bundle ready: {app_bundle}")
    print(f"[OK] macOS DMG ready: {dmg_path} ({size_mb:.2f} MiB)")
    return 0


def _find_inno_setup_iscc() -> Path | None:
    """Locate Inno Setup 6 compiler `ISCC.exe` on Windows."""
    which_iscc = shutil.which("ISCC") or shutil.which("ISCC.exe")
    if which_iscc:
        p = Path(which_iscc)
        if p.is_file():
            return p
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    candidates = [
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    ]
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "Inno Setup 6" / "ISCC.exe")
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def render_windows_inno_setup_iss(
    exe_path: Path,
    models_dir: Path | None,
    ico_path: Path,
    version: str,
    *,
    output_dir: Path | None = None,
    iscc_path: Path | None = None,
) -> str:
    """Render Inno Setup `.iss` script text (pure LF; caller writes UTF-8 with BOM)."""
    out_dir = output_dir if output_dir is not None else DIST_DIR
    has_zh_isl = bool(
        iscc_path is not None and (iscc_path.parent / "Languages" / "ChineseSimplified.isl").is_file()
    )
    lang_line = (
        r'Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"'
        if has_zh_isl
        else r'Name: "default"; MessagesFile: "compiler:Default.isl"'
    )
    ver_slug = re.sub(r"[^0-9A-Za-z._-]", "_", str(version).strip()) or "latest"
    _vtup, vstr = _parse_windows_4part_version(version)
    icon_dest_name = f"runnote_icon_{ver_slug}.ico"
    file_lines = [
        f'Source: "{exe_path}"; DestDir: "{{app}}"; DestName: "RunNote.exe"; Flags: ignoreversion',
        f'Source: "{ico_path}"; DestDir: "{{app}}"; DestName: "{icon_dest_name}"; Flags: ignoreversion',
        f'Source: "{ico_path}"; DestDir: "{{app}}"; DestName: "runnote.ico"; Flags: ignoreversion',
    ]
    internal_dir = exe_path.parent / "_internal"
    if internal_dir.is_dir():
        file_lines.append(
            f'Source: "{internal_dir}\\*"; DestDir: "{{app}}\\_internal"; '
            "Flags: ignoreversion recursesubdirs createallsubdirs"
        )
    has_models = bool(
        models_dir is not None
        and models_dir.is_dir()
        and any(p.is_file() and not p.name.startswith(".") for p in models_dir.rglob("*"))
    )
    if has_models and models_dir is not None:
        file_lines.append(
            f'Source: "{models_dir}\\*"; DestDir: "{{app}}\\models"; Excludes: ".*,tts,tts\\*"; '
            "Flags: ignoreversion recursesubdirs createallsubdirs"
        )

    lines = [
        "[Setup]",
        "AppId={{8E6A52C1-49B2-4F55-9A7D-3C1E8B42D901}",
        "AppName=润记",
        f"AppVersion={version}",
        "AppPublisher=RunNote Project",
        f"VersionInfoVersion={vstr}",
        "VersionInfoCompany=RunNote Project",
        "VersionInfoDescription=RunNote Desktop Setup",
        "VersionInfoProductName=润记",
        f"VersionInfoProductVersion={vstr}",
        "VersionInfoCopyright=Copyright (C) 2026 RunNote. All rights reserved.",
        r"DefaultDirName={localappdata}\Programs\RunNote",
        "PrivilegesRequired=lowest",
        f"OutputDir={out_dir}",
        "OutputBaseFilename=RunNote-windows-x64-setup",
        f"SetupIconFile={ico_path}",
        f"UninstallDisplayIcon={{app}}\\{icon_dest_name}",
        "ChangesAssociations=yes",
        "Compression=zip",
        "SolidCompression=no",
        "ArchitecturesAllowed=x64",
        "ArchitecturesInstallIn64BitMode=x64",
        "CloseApplications=yes",
        "RestartApplications=no",
        "UsePreviousAppDir=yes",
        "DisableDirPage=auto",
        "DisableProgramGroupPage=yes",
        "DisableWelcomePage=no",
        "",
        "[Languages]",
        lang_line,
        "",
        "[InstallDelete]",
        r'Type: files; Name: "{app}\runnote_icon_*.ico"',
        r'Type: filesandordirs; Name: "{app}\_internal"',
        "",
        "[Files]",
        *file_lines,
        "",
        "[Icons]",
        f'Name: "{{autoprograms}}\\润记"; Filename: "{{app}}\\RunNote.exe"; WorkingDir: "{{app}}"; IconFilename: "{{app}}\\{icon_dest_name}"',
        f'Name: "{{autodesktop}}\\润记"; Filename: "{{app}}\\RunNote.exe"; WorkingDir: "{{app}}"; IconFilename: "{{app}}\\{icon_dest_name}"',
        "",
        "[Run]",
        r'Filename: "{app}\RunNote.exe"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent',
        "",
        "[Code]",
        "procedure SHChangeNotify(wEventId: Longint; uFlags: Cardinal; dwItem1, dwItem2: Longint); external 'SHChangeNotify@shell32.dll stdcall';",
        "",
        "function GetPreviousUninstaller(): String;",
        "var",
        "  RegKey: String;",
        "  UninstStr: String;",
        "begin",
        r"  RegKey := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{8E6A52C1-49B2-4F55-9A7D-3C1E8B42D901}_is1';",
        "  UninstStr := '';",
        "  if not RegQueryStringValue(HKCU, RegKey, 'UninstallString', UninstStr) then",
        "    if not RegQueryStringValue(HKLM, RegKey, 'UninstallString', UninstStr) then",
        "      RegQueryStringValue(HKLM32, RegKey, 'UninstallString', UninstStr);",
        "  Result := RemoveQuotes(UninstStr);",
        "end;",
        "",
        "procedure CurStepChanged(CurStep: TSetupStep);",
        "var",
        "  Uninstaller: String;",
        "  ResultCode: Integer;",
        "begin",
        "  if CurStep = ssInstall then",
        "  begin",
        r"    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM RunNote.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);",
        "    Uninstaller := GetPreviousUninstaller();",
        "    if (Uninstaller <> '') and FileExists(Uninstaller) then",
        "    begin",
        "      Exec(Uninstaller, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);",
        "    end;",
        "  end;",
        "  if CurStep = ssPostInstall then",
        "  begin",
        "    SHChangeNotify($08000000, $0000, 0, 0);",
        "  end;",
        "end;",
        "",
    ]
    return "\n".join(lines)


def build_windows_inno_setup_exe(
    exe_path: Path,
    models_dir: Path | None,
    ico_path: Path,
    version: str,
) -> Path | None:
    """Compile `dist/RunNote-windows-x64-setup.exe` via Inno Setup (`ISCC.exe`) when available."""
    skip = os.environ.get("RUNNOTE_SKIP_INNO_SETUP", "").strip() == "1"
    iscc = None if skip else _find_inno_setup_iscc()
    iss_path = BUILD_DIR / "runnote_setup.iss"
    iss_path.parent.mkdir(parents=True, exist_ok=True)
    iss_text = render_windows_inno_setup_iss(
        exe_path,
        models_dir,
        ico_path,
        version,
        output_dir=DIST_DIR,
        iscc_path=iscc,
    )
    iss_path.write_bytes(("\ufeff" + iss_text).encode("utf-8"))

    if skip or iscc is None:
        print("[INFO] Inno Setup (ISCC.exe) not found; skipping RunNote-windows-x64-setup.exe")
        return None

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    setup_path = DIST_DIR / "RunNote-windows-x64-setup.exe"
    if setup_path.exists():
        setup_path.unlink()
    proc = subprocess.run(
        [str(iscc), "/Q", str(iss_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0 or not setup_path.is_file():
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Inno Setup compilation failed ({proc.returncode}): {detail}")
    return setup_path


def _parse_windows_4part_version(version: str) -> tuple[tuple[int, int, int, int], str]:
    parts = [int(x) if x.isdigit() else 0 for x in (version.strip().lstrip("v").split(".") + ["0", "0", "0", "0"])[:4]]
    vtup = (parts[0], parts[1], parts[2], parts[3])
    vstr = f"{parts[0]}.{parts[1]}.{parts[2]}.{parts[3]}"
    return vtup, vstr


def write_windows_version_info(dest: Path, version: str) -> Path:
    """Write PyInstaller VSVersionInfo resource file with dual-locale Windows metadata."""
    vtup, vstr = _parse_windows_4part_version(version)
    vtup_str = f"({vtup[0]}, {vtup[1]}, {vtup[2]}, {vtup[3]})"
    content = "\n".join(
        [
            "VSVersionInfo(",
            "  ffi=FixedFileInfo(",
            f"    filevers={vtup_str},",
            f"    prodvers={vtup_str},",
            "    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)",
            "  ),",
            "  kids=[",
            "    StringFileInfo([",
            "      StringTable('080404B0', [",
            "        StringStruct('CompanyName', '润记 (RunNote)'),",
            "        StringStruct('FileDescription', '润记桌面笔记本'),",
            f"        StringStruct('FileVersion', '{vstr}'),",
            "        StringStruct('InternalName', 'RunNote'),",
            "        StringStruct('LegalCopyright', 'Copyright (C) 2026 RunNote. All rights reserved.'),",
            "        StringStruct('OriginalFilename', 'RunNote.exe'),",
            "        StringStruct('ProductName', '润记'),",
            f"        StringStruct('ProductVersion', '{vstr}'),",
            "      ]),",
            "      StringTable('040904B0', [",
            "        StringStruct('CompanyName', 'RunNote Project'),",
            "        StringStruct('FileDescription', 'RunNote Desktop Notebook'),",
            f"        StringStruct('FileVersion', '{vstr}'),",
            "        StringStruct('InternalName', 'RunNote'),",
            "        StringStruct('LegalCopyright', 'Copyright (C) 2026 RunNote. All rights reserved.'),",
            "        StringStruct('OriginalFilename', 'RunNote.exe'),",
            "        StringStruct('ProductName', 'RunNote'),",
            f"        StringStruct('ProductVersion', '{vstr}'),",
            "      ])",
            "    ]),",
            "    VarFileInfo([VarStruct('Translation', [2052, 1200, 1033, 1200])])",
            "  ]",
            ")",
            "",
        ]
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content, encoding="utf-8")
    return dest


def write_windows_manifest(dest: Path, version: str) -> Path:
    """Write standard Windows application manifest (asInvoker, OS compatibility, DPI, Common-Controls)."""
    _vtup, vstr = _parse_windows_4part_version(version)
    xml_text = "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">',
            f'  <assemblyIdentity type="win32" name="RunNote.Desktop.App" version="{vstr}" processorArchitecture="amd64"/>',
            "  <description>RunNote Desktop Notebook</description>",
            '  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">',
            "    <security>",
            "      <requestedPrivileges>",
            '        <requestedExecutionLevel level="asInvoker" uiAccess="false"/>',
            "      </requestedPrivileges>",
            "    </security>",
            "  </trustInfo>",
            '  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">',
            "    <application>",
            '      <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>',
            '      <supportedOS Id="{1f676c76-80e1-4239-95bb-83d0f6d0da78}"/>',
            '      <supportedOS Id="{4a2f28e3-53b9-4441-ba9c-d69d4a4a6e38}"/>',
            '      <supportedOS Id="{35138b9a-5d96-4fbd-8e2d-a2440225f93a}"/>',
            '      <supportedOS Id="{e2011457-1546-43c5-a5fe-008deee3d3f0}"/>',
            "    </application>",
            "  </compatibility>",
            '  <application xmlns="urn:schemas-microsoft-com:asm.v3">',
            "    <windowsSettings>",
            '      <dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true</dpiAware>',
            '      <dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">System</dpiAwareness>',
            '      <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>',
            "    </windowsSettings>",
            "  </application>",
            "  <dependency>",
            "    <dependentAssembly>",
            '      <assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0" processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/>',
            "    </dependentAssembly>",
            "  </dependency>",
            "</assembly>",
            "",
        ]
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(xml_text, encoding="utf-8")
    return dest


def build() -> int:
    web_dir = ROOT / "web"
    if not (web_dir / "index.html").is_file():
        print(f"[ERROR] Missing frontend files in {web_dir}", file=sys.stderr)
        return 1

    synctool_bin = ensure_synctool_binary()
    if not synctool_bin or not synctool_bin.is_file():
        print("[ERROR] Missing synctool binary; refusing to build incomplete package.", file=sys.stderr)
        return 1

    models_dir = ensure_offline_models()

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    entry_script = BUILD_DIR / "_pyinstaller_entry.py"
    entry_script.write_text("from runnote.app import main\nraise SystemExit(main())\n", encoding="utf-8")

    exclude_flags: list[str] = []
    for mod in EXCLUDED_STDLIB_MODULES:
        exclude_flags.extend(["--exclude-module", mod])

    if sys.platform == "darwin":
        return _build_macos(web_dir, synctool_bin, entry_script, exclude_flags, models_dir=models_dir)

    ico = generate_ico(ICON_ICO_PATH)
    sep = ";" if sys.platform == "win32" else ":"

    extra_binaries: list[str] = []
    if sys.platform == "win32":
        py_roots = {Path(sys.executable).resolve().parent, Path(sys.base_prefix).resolve()}
        seen_names: set[str] = set()
        for py_root in py_roots:
            for candidate in (
                py_root / "abi3t-compat" / "python3t.dll",
                py_root / "python3t.dll",
                py_root / "python3.dll",
            ):
                if candidate.is_file() and candidate.name.lower() not in seen_names:
                    extra_binaries.extend(["--add-binary", f"{candidate}{sep}."])
                    seen_names.add(candidate.name.lower())

    extra_binaries.extend(["--add-binary", f"{synctool_bin}{sep}bin"])

    stale_onefile_exe = DIST_DIR / "RunNote.exe"
    if stale_onefile_exe.is_file():
        stale_onefile_exe.unlink()
    onedir_dir = DIST_DIR / "RunNote"
    if onedir_dir.exists():
        shutil.rmtree(onedir_dir, ignore_errors=True)

    app_ver = read_app_version()
    win_collect_flags: list[str] = []
    if sys.platform == "win32":
        ver_info_path = write_windows_version_info(BUILD_DIR / "file_version_info.txt", app_ver)
        manifest_path = write_windows_manifest(BUILD_DIR / "runnote.exe.manifest", app_ver)
        win_collect_flags.extend(
            [
                "--version-file",
                str(ver_info_path),
                "--manifest",
                str(manifest_path),
                "--collect-submodules",
                "clr_loader",
                "--collect-submodules",
                "pythonnet",
            ]
        )

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--noupx",
        "--onedir",
        "--contents-directory",
        "_internal",
        "--windowed",
        "--name",
        "RunNote",
        "--icon",
        str(ico),
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR / "pyinstaller"),
        "--specpath",
        str(BUILD_DIR),
        "--paths",
        str(ROOT),
        "--add-data",
        f"{web_dir}{sep}web",
        "--add-data",
        f"{ico}{sep}.",
        *extra_binaries,
        *exclude_flags,
        "--collect-all",
        "webview",
        "--collect-all",
        "pypdfium2_raw",
        "--collect-all",
        "pypdfium2",
        "--collect-submodules",
        "runnote",
        *_optional_offline_ai_flags(),
        *win_collect_flags,
        "--hidden-import",
        "cryptography.hazmat.primitives.kdf.argon2",
        "--hidden-import",
        "runnote.mac_window",
        "--hidden-import",
        "runnote.win_dwm",
        "--hidden-import",
        "runnote.lan_scan",
        "--hidden-import",
        "runnote.tray",
        "--hidden-import",
        "runnote.sync_engine",
        "--hidden-import",
        "runnote.sync_room_bridge",
        "--hidden-import",
        "runnote.qr_codec",
        "--hidden-import",
        "runnote.vault_codec",
        "--hidden-import",
        "runnote.ocr_client",
        "--hidden-import",
        "runnote.voice_client",
        "--hidden-import",
        "runnote.office_codec",
        "--hidden-import",
        "runnote.office_legacy",
        "--hidden-import",
        "runnote.pdf_tools",
        str(entry_script),
    ]
    print("Running:", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        return proc.returncode

    for stray in (
        DIST_DIR / "RunNoteConfig",
        DIST_DIR / "RunNoteData",
        onedir_dir / "RunNoteConfig",
        onedir_dir / "RunNoteData",
    ):
        if stray.exists():
            shutil.rmtree(stray, ignore_errors=True)

    exe_path = onedir_dir / "RunNote.exe"
    internal_dir = onedir_dir / "_internal"
    if not onedir_dir.is_dir() or not exe_path.is_file() or not internal_dir.is_dir():
        print(f"[ERROR] Expected onedir bundle missing: {exe_path}", file=sys.stderr)
        return 1

    zip_path = DIST_DIR / "RunNote-windows-x64.zip"
    tmp_zip = DIST_DIR / f".RunNote-windows-x64.{os.getpid()}.zip.tmp"
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        for bfile in sorted(onedir_dir.rglob("*")):
            if not bfile.is_file():
                continue
            rel = bfile.relative_to(onedir_dir).as_posix()
            top = rel.split("/", 1)[0]
            if top in ("RunNoteConfig", "RunNoteData"):
                continue
            zf.write(bfile, arcname=rel)
        if models_dir is not None and models_dir.is_dir():
            for mfile in sorted(models_dir.rglob("*")):
                if mfile.is_file() and not mfile.name.startswith("."):
                    rel = mfile.relative_to(models_dir).as_posix()
                    if rel == "tts" or rel.startswith("tts/"):
                        continue
                    zf.write(mfile, arcname=f"models/{rel}")
    _replace_with_retry(tmp_zip, zip_path)

    size_mb = exe_path.stat().st_size / (1024 * 1024)
    print(f"\n[OK] Portable onedir build ready: {exe_path} ({size_mb:.2f} MiB)")
    print(f"[OK] Portable ZIP ready: {zip_path}")
    if sys.platform == "win32":
        setup_exe = build_windows_inno_setup_exe(exe_path, models_dir, ico, app_ver)
        if setup_exe is not None:
            setup_mb = setup_exe.stat().st_size / (1024 * 1024)
            print(f"[OK] Windows Setup EXE ready: {setup_exe} ({setup_mb:.2f} MiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
