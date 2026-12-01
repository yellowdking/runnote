"""Build a single-file portable Windows executable `dist/RunNote.exe` via PyInstaller."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import urllib.request
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "build"
DIST_DIR = ROOT / "dist"
VENDOR_DIR = ROOT / "vendor"
ICON_PATH = BUILD_DIR / "runnote.ico"

SYNCTOOL_REPO = "yellowdking/synctool"
SYNCTOOL_FALLBACK_TAG = "v0.4.1"
SYNCTOOL_ASSET_NAME = "synctool_windows_amd64.exe"

EXCLUDED_STDLIB_MODULES = [
    "tkinter",
    "unittest",
    "pydoc",
    "doctest",
    "sqlite3",
    "xmlrpc",
    "test",
]


def _make_png_rgba(size: int) -> bytes:
    """Generate a smooth rounded celadon-jade pebble RGBA PNG icon with zero external deps."""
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
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )


def generate_ico(dest: Path, sizes: tuple[int, ...] = (16, 32, 48, 64, 256)) -> Path:
    """Generate a crisp multi-resolution Windows .ico file (PNG-encoded ICO frames)."""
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


def _http_get_bytes(url: str, timeout: int = 30) -> bytes:
    headers = {"User-Agent": "RunNote-Portable-Builder/1.1"}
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
    """Ensure vendor/synctool.exe exists and matches `expected_tag`, auto-downloading if stale or missing."""
    target = VENDOR_DIR / "synctool.exe"
    if target.is_file() and target.stat().st_size > 100_000:
        if _binary_matches_version(target, expected_tag):
            return target
        print(f"[INFO] Cached synctool.exe does not match {expected_tag}; refreshing ...")

    VENDOR_DIR.mkdir(parents=True, exist_ok=True)
    download_url = (
        f"https://github.com/{SYNCTOOL_REPO}/releases/download/"
        f"{SYNCTOOL_FALLBACK_TAG}/{SYNCTOOL_ASSET_NAME}"
    )
    sums_url: str | None = (
        f"https://github.com/{SYNCTOOL_REPO}/releases/download/"
        f"{SYNCTOOL_FALLBACK_TAG}/SHA256SUMS.txt"
    )
    try:
        rel_data = json.loads(
            _http_get_bytes(f"https://api.github.com/repos/{SYNCTOOL_REPO}/releases/latest", timeout=15).decode("utf-8")
        )
        for asset in rel_data.get("assets", []):
            if asset.get("name") == SYNCTOOL_ASSET_NAME:
                download_url = asset["browser_download_url"]
            elif asset.get("name") == "SHA256SUMS.txt":
                sums_url = asset["browser_download_url"]
    except Exception as exc:
        print(f"[WARN] Release lookup failed ({exc}); using fallback {SYNCTOOL_FALLBACK_TAG}")

    print(f"[INFO] Downloading {SYNCTOOL_ASSET_NAME} from {download_url} ...")
    try:
        raw = _http_get_bytes(download_url, timeout=60)
        if sums_url:
            try:
                sums_text = _http_get_bytes(sums_url, timeout=15).decode("utf-8", errors="ignore")
                expected = None
                for line in sums_text.splitlines():
                    parts = line.strip().split()
                    if len(parts) >= 2 and parts[-1].lstrip("*") == SYNCTOOL_ASSET_NAME:
                        expected = parts[0].lower()
                        break
                if expected:
                    actual = hashlib.sha256(raw).hexdigest().lower()
                    if actual != expected:
                        raise RuntimeError(f"SHA-256 mismatch: {actual} != {expected}")
                    print(f"[OK] Verified synctool.exe SHA-256 ({actual[:12]}...)")
            except Exception as exc:
                print(f"[WARN] Could not verify SHA256SUMS.txt: {exc}")

        tmp = target.with_suffix(".exe.tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, target)
        print(f"[OK] Cached synctool.exe ({len(raw)} bytes) -> {target}")
        return target
    except Exception as exc:
        print(f"[WARN] Failed to download synctool.exe: {exc}", file=sys.stderr)
        return None


def build() -> int:
    web_dir = ROOT / "web"
    if not (web_dir / "index.html").is_file():
        print(f"[ERROR] Missing frontend files in {web_dir}", file=sys.stderr)
        return 1

    ico = generate_ico(ICON_PATH)
    synctool_bin = ensure_synctool_binary()
    if not synctool_bin or not synctool_bin.is_file():
        print("[ERROR] Missing synctool.exe; refusing to build incomplete portable package.", file=sys.stderr)
        return 1

    entry_script = BUILD_DIR / "_pyinstaller_entry.py"
    entry_script.write_text("from runnote.app import main\nraise SystemExit(main())\n", encoding="utf-8")

    sep = ";" if sys.platform == "win32" else ":"

    # Python 3.15+ ships abi3t-compat/python3t.dll (needed by cryptography _rust.pyd)
    # and python3.dll; PyInstaller may miss them unless added explicitly.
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

    # Bundle synctool.exe directly INSIDE the single-file executable under bin/
    if synctool_bin and synctool_bin.is_file():
        extra_binaries.extend(["--add-binary", f"{synctool_bin}{sep}bin"])

    exclude_flags: list[str] = []
    for mod in EXCLUDED_STDLIB_MODULES:
        exclude_flags.extend(["--exclude-module", mod])

    # Remove stale legacy onedir folder so dist/ contains clean single-file RunNote.exe
    legacy_onedir = DIST_DIR / "RunNote"
    if legacy_onedir.is_dir():
        shutil.rmtree(legacy_onedir, ignore_errors=True)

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
        "--add-data",
        f"{web_dir}{sep}web",
        "--add-data",
        f"{ico}{sep}.",
        *extra_binaries,
        *exclude_flags,
        "--collect-all",
        "webview",
        "--collect-submodules",
        "clr_loader",
        "--collect-submodules",
        "pythonnet",
        "--hidden-import",
        "cryptography.hazmat.primitives.kdf.argon2",
        "--hidden-import",
        "runnote.lan_scan",
        "--hidden-import",
        "runnote.tray",
        "--hidden-import",
        "runnote.sync_engine",
        "--hidden-import",
        "runnote.qr_codec",
        "--hidden-import",
        "runnote.vault_codec",
        "--hidden-import",
        "runnote.ocr_client",
        str(entry_script),
    ]
    print("Running:", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        return proc.returncode

    # Ensure clean dist/ output (no stray RunNoteConfig or RunNoteData)
    for stray in (DIST_DIR / "RunNoteConfig", DIST_DIR / "RunNoteData"):
        if stray.exists():
            shutil.rmtree(stray, ignore_errors=True)

    exe_path = DIST_DIR / "RunNote.exe"
    if not exe_path.is_file():
        print(f"[ERROR] Expected single-file executable missing: {exe_path}", file=sys.stderr)
        return 1

    # Also produce RunNote-windows-x64.zip containing the single RunNote.exe
    zip_path = DIST_DIR / "RunNote-windows-x64.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(exe_path, arcname="RunNote.exe")

    size_mb = exe_path.stat().st_size / (1024 * 1024)
    print(f"\n[OK] Single-file portable build ready: {exe_path} ({size_mb:.2f} MiB)")
    print(f"[OK] Portable ZIP ready: {zip_path}")
    print("Run RunNote.exe anywhere; encrypted RunNoteConfig/ will auto-create right beside it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
