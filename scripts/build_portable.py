"""Build RunNote desktop packages:
- Windows (`win32`): single-file `dist/RunNote.exe` + `dist/RunNote-windows-x64.zip` + `dist/RunNote-windows-x64-setup.exe`
- macOS (`darwin`): native `dist/RunNote.app` + ad-hoc signed `dist/RunNote-macos-<arch>.dmg`
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import platform
import plistlib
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
    """Provision Paraformer ASR + Silero VAD + NLLB-600M int8 models into `vendor/offline_models`."""
    if os.environ.get("RUNNOTE_SKIP_OFFLINE_MODELS", "").strip() == "1":
        return None
    from runnote.domains.offline_ai import ensure_offline_models as _provision

    dest = target_dir if target_dir is not None else (VENDOR_DIR / "offline_models")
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


def _make_png_rgba_raw(size: int) -> tuple[int, bytearray]:
    """Render smooth rounded celadon-jade pebble RGBA scanlines (filter byte + RGBA pixels)."""
    w = h = size
    cx = cy = (size - 1) / 2.0
    radius = size * 0.44
    corner = size * 0.24
    rows = bytearray()

    for y in range(h):
        rows.append(0)
        for x in range(w):
            dx = abs(x - cx) - (radius - corner)
            dy = abs(y - cy) - (radius - corner)
            outside = ((max(dx, 0.0) ** 2 + max(dy, 0.0) ** 2) ** 0.5) - corner
            inside = min(max(dx, dy), 0.0)
            dist = outside + inside

            alpha = max(0.0, min(1.0, 0.5 - dist))
            if alpha <= 0.0:
                rows.extend((0, 0, 0, 0))
                continue

            t = (x + y) / (2.0 * size)
            r = int(107 * (1 - t) + 59 * t)
            g = int(179 * (1 - t) + 114 * t)
            b = int(155 * (1 - t) + 98 * t)

            inner_d = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
            if size * 0.16 <= inner_d <= size * 0.24:
                mix = 0.88
                r = int(r * (1 - mix) + 252 * mix)
                g = int(g * (1 - mix) + 251 * mix)
                b = int(b * (1 - mix) + 248 * mix)

            rows.extend((r, g, b, int(alpha * 255)))
    return size, rows


def _upscale_scanlines_2x(src_size: int, src_rows: bytearray) -> tuple[int, bytearray]:
    """Fast 2x pixel upscale from rendered scanlines to avoid slow 1024x1024 Python loops."""
    dst_size = src_size * 2
    stride = 1 + src_size * 4
    out = bytearray()
    for y in range(src_size):
        row_off = y * stride + 1
        doubled_row = bytearray([0])
        for x in range(src_size):
            px = src_rows[row_off + x * 4 : row_off + x * 4 + 4]
            doubled_row.extend(px)
            doubled_row.extend(px)
        out.extend(doubled_row)
        out.extend(doubled_row)
    return dst_size, out


def _make_png_rgba(size: int) -> bytes:
    """Generate a smooth rounded celadon-jade pebble RGBA PNG icon with zero external deps."""
    if size <= 256:
        _, rows = _make_png_rgba_raw(size)
        return _encode_png_rgba(size, size, bytes(rows))
    if size == 512:
        s256, r256 = _make_png_rgba_raw(256)
        _, r512 = _upscale_scanlines_2x(s256, r256)
        return _encode_png_rgba(512, 512, bytes(r512))
    if size == 1024:
        s256, r256 = _make_png_rgba_raw(256)
        s512, r512 = _upscale_scanlines_2x(s256, r256)
        _, r1024 = _upscale_scanlines_2x(s512, r512)
        return _encode_png_rgba(1024, 1024, bytes(r1024))
    _, rows = _make_png_rgba_raw(size)
    return _encode_png_rgba(size, size, bytes(rows))


def generate_ico(dest: Path, sizes: tuple[int, ...] = (16, 32, 48, 64, 256)) -> Path:
    """Generate a crisp multi-resolution Windows `.ico` file (PNG-encoded ICO frames)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    images = [(sz, _make_png_rgba(sz)) for sz in sizes]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = bytearray()
    blobs = bytearray()
    for sz, png_data in images:
        dim = 0 if sz >= 256 else sz
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png_data), offset))
        blobs.extend(png_data)
        offset += len(png_data)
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
    for cand in (
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    ):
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
    file_lines = [
        f'Source: "{exe_path}"; DestDir: "{{app}}"; DestName: "RunNote.exe"; Flags: ignoreversion',
    ]
    has_models = bool(
        models_dir is not None
        and models_dir.is_dir()
        and any(p.is_file() and not p.name.startswith(".") for p in models_dir.rglob("*"))
    )
    if has_models and models_dir is not None:
        file_lines.append(
            f'Source: "{models_dir}\\*"; DestDir: "{{app}}\\models"; Excludes: ".*"; '
            "Flags: ignoreversion recursesubdirs createallsubdirs"
        )

    lines = [
        "[Setup]",
        "AppId={{8E6A52C1-49B2-4F55-9A7D-3C1E8B42D901}",
        "AppName=润记",
        f"AppVersion={version}",
        "AppPublisher=润记",
        r"DefaultDirName={localappdata}\Programs\RunNote",
        "PrivilegesRequired=lowest",
        f"OutputDir={out_dir}",
        "OutputBaseFilename=RunNote-windows-x64-setup",
        f"SetupIconFile={ico_path}",
        r"UninstallDisplayIcon={app}\RunNote.exe",
        "Compression=zip",
        "SolidCompression=no",
        "ArchitecturesAllowed=x64",
        "ArchitecturesInstallIn64BitMode=x64",
        "DisableProgramGroupPage=yes",
        "DisableWelcomePage=no",
        "",
        "[Languages]",
        lang_line,
        "",
        "[Files]",
        *file_lines,
        "",
        "[Icons]",
        r'Name: "{autoprograms}\润记"; Filename: "{app}\RunNote.exe"',
        r'Name: "{autodesktop}\润记"; Filename: "{app}\RunNote.exe"',
        "",
        "[Run]",
        r'Filename: "{app}\RunNote.exe"; Flags: nowait postinstall skipifsilent',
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

    legacy_onedir = DIST_DIR / "RunNote"
    if legacy_onedir.is_dir():
        shutil.rmtree(legacy_onedir, ignore_errors=True)

    win_collect_flags: list[str] = []
    if sys.platform == "win32":
        win_collect_flags.extend(
            [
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
        "--onefile",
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

    for stray in (DIST_DIR / "RunNoteConfig", DIST_DIR / "RunNoteData"):
        if stray.exists():
            shutil.rmtree(stray, ignore_errors=True)

    exe_path = DIST_DIR / "RunNote.exe"
    if not exe_path.is_file():
        print(f"[ERROR] Expected single-file executable missing: {exe_path}", file=sys.stderr)
        return 1

    zip_path = DIST_DIR / "RunNote-windows-x64.zip"
    tmp_zip = DIST_DIR / f".RunNote-windows-x64.{os.getpid()}.zip.tmp"
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        zf.write(exe_path, arcname="RunNote.exe")
        if models_dir is not None and models_dir.is_dir():
            for mfile in sorted(models_dir.rglob("*")):
                if mfile.is_file() and not mfile.name.startswith("."):
                    rel = mfile.relative_to(models_dir).as_posix()
                    zf.write(mfile, arcname=f"models/{rel}")
    _replace_with_retry(tmp_zip, zip_path)

    size_mb = exe_path.stat().st_size / (1024 * 1024)
    print(f"\n[OK] Single-file portable build ready: {exe_path} ({size_mb:.2f} MiB)")
    print(f"[OK] Portable ZIP ready: {zip_path}")
    if sys.platform == "win32":
        setup_exe = build_windows_inno_setup_exe(exe_path, models_dir, ico, read_app_version())
        if setup_exe is not None:
            setup_mb = setup_exe.stat().st_size / (1024 * 1024)
            print(f"[OK] Windows Setup EXE ready: {setup_exe} ({setup_mb:.2f} MiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
