#!/usr/bin/env python3
from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
EXTENSION_DIR = ROOT_DIR / "extension"
DIST_DIR = ROOT_DIR / "dist"
CHROME_MANIFEST = EXTENSION_DIR / "manifest.json"
FIREFOX_MANIFEST = EXTENSION_DIR / "manifest.firefox.json"
EXCLUDED_FILES = {".DS_Store", "manifest.json", "manifest.firefox.json"}


def _iter_shared_files(ext_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(ext_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.name in EXCLUDED_FILES:
            continue
        files.append(path)
    return files


def _write_package(
    *,
    ext_dir: Path,
    manifest_path: Path,
    archive_path: Path,
    unpacked_dir: Path | None = None,
) -> Path:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_bytes = manifest_path.read_bytes()
    shared_files = _iter_shared_files(ext_dir)

    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest_bytes)
        for src in shared_files:
            rel = src.relative_to(ext_dir).as_posix()
            zf.write(src, arcname=rel)

    if unpacked_dir is not None:
        if unpacked_dir.exists():
            shutil.rmtree(unpacked_dir)
        unpacked_dir.mkdir(parents=True, exist_ok=True)
        (unpacked_dir / "manifest.json").write_bytes(manifest_bytes)
        for src in shared_files:
            dest = unpacked_dir / src.relative_to(ext_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)

    return archive_path


def build_all(
    ext_dir: Path = EXTENSION_DIR,
    dist_dir: Path = DIST_DIR,
) -> dict[str, Path]:
    chrome_manifest = ext_dir / "manifest.json"
    firefox_manifest = ext_dir / "manifest.firefox.json"

    chrome_meta = json.loads(chrome_manifest.read_text(encoding="utf-8"))
    firefox_meta = json.loads(firefox_manifest.read_text(encoding="utf-8"))

    chrome_version = str(chrome_meta["version"])
    firefox_version = str(firefox_meta["version"])
    if chrome_version != firefox_version:
        raise ValueError(
            "Extension manifest versions differ: "
            f"Chrome={chrome_version}, Firefox={firefox_version}"
        )

    chrome_zip = _write_package(
        ext_dir=ext_dir,
        manifest_path=chrome_manifest,
        archive_path=dist_dir / "chrome-web-store" / f"ynk-chrome-extension-v{chrome_version}.zip",
    )
    edge_zip = _write_package(
        ext_dir=ext_dir,
        manifest_path=chrome_manifest,
        archive_path=dist_dir / "edge-addons" / f"ynk-edge-extension-v{chrome_version}.zip",
    )
    opera_zip = _write_package(
        ext_dir=ext_dir,
        manifest_path=chrome_manifest,
        archive_path=dist_dir / "opera-addons" / f"ynk-opera-extension-v{chrome_version}.zip",
    )
    firefox_xpi = _write_package(
        ext_dir=ext_dir,
        manifest_path=firefox_manifest,
        archive_path=dist_dir / "firefox-amo" / f"ynk-firefox-extension-v{firefox_version}.xpi",
        unpacked_dir=dist_dir / "firefox-amo" / "unpacked",
    )
    return {
        "chrome": chrome_zip,
        "edge": edge_zip,
        "opera": opera_zip,
        "firefox": firefox_xpi,
    }


def main() -> None:
    outputs = build_all()
    for target, path in outputs.items():
        size_kb = path.stat().st_size / 1024
        print(f"{target}: {path} ({size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
