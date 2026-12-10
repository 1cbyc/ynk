from __future__ import annotations

import json
import zipfile
from pathlib import Path

from scripts.build_extensions import EXTENSION_DIR, build_all


def _assert_referenced_files_exist(manifest: dict[str, object], root: Path) -> None:
    icons = manifest.get("icons")
    if isinstance(icons, dict):
        for rel in icons.values():
            assert (root / str(rel)).is_file(), f"Missing icon: {rel}"

    action = manifest.get("action")
    if isinstance(action, dict):
        popup = action.get("default_popup")
        if popup:
            assert (root / str(popup)).is_file(), f"Missing popup: {popup}"
        default_icon = action.get("default_icon")
        if isinstance(default_icon, dict):
            for rel in default_icon.values():
                assert (root / str(rel)).is_file(), f"Missing action icon: {rel}"

    background = manifest.get("background")
    if isinstance(background, dict):
        sw = background.get("service_worker")
        if sw:
            assert (root / str(sw)).is_file(), f"Missing service worker: {sw}"
        scripts = background.get("scripts")
        if isinstance(scripts, list):
            for rel in scripts:
                assert (root / str(rel)).is_file(), f"Missing background script: {rel}"

    content_scripts = manifest.get("content_scripts")
    if isinstance(content_scripts, list):
        for entry in content_scripts:
            if isinstance(entry, dict) and isinstance(entry.get("js"), list):
                for rel in entry["js"]:
                    assert (root / str(rel)).is_file(), f"Missing content script: {rel}"


def test_chrome_and_firefox_manifests_valid_and_aligned() -> None:
    chrome = json.loads((EXTENSION_DIR / "manifest.json").read_text(encoding="utf-8"))
    firefox = json.loads((EXTENSION_DIR / "manifest.firefox.json").read_text(encoding="utf-8"))

    assert chrome["manifest_version"] == 3
    assert firefox["manifest_version"] == 3
    assert chrome["version"] == firefox["version"]

    _assert_referenced_files_exist(chrome, EXTENSION_DIR)
    _assert_referenced_files_exist(firefox, EXTENSION_DIR)

    assert chrome["background"]["service_worker"] == "background.js"
    assert firefox["background"]["scripts"] == ["lib/target.js", "background.js"]
    assert "service_worker" not in firefox["background"]

    gecko = firefox["browser_specific_settings"]["gecko"]
    assert gecko["id"] == "ynk@nsisong.com"
    assert gecko["strict_min_version"] == "140.0"
    assert gecko["data_collection_permissions"]["required"] == ["none"]
    assert firefox["browser_specific_settings"]["gecko_android"]["strict_min_version"] == "142.0"


def test_build_extensions_packages_all_stores(tmp_path: Path) -> None:
    outputs = build_all(ext_dir=EXTENSION_DIR, dist_dir=tmp_path)
    chrome_zip = outputs["chrome"]
    edge_zip = outputs["edge"]
    opera_zip = outputs["opera"]
    firefox_xpi = outputs["firefox"]

    assert chrome_zip.exists() and chrome_zip.suffix == ".zip"
    assert edge_zip.exists() and edge_zip.suffix == ".zip"
    assert opera_zip.exists() and opera_zip.suffix == ".zip"
    assert firefox_xpi.exists() and firefox_xpi.suffix == ".xpi"
    assert (tmp_path / "firefox-amo" / "unpacked" / "manifest.json").is_file()

    for pkg in (chrome_zip, edge_zip, opera_zip):
        with zipfile.ZipFile(pkg) as zc:
            names = set(zc.namelist())
            assert "manifest.json" in names
            assert "manifest.firefox.json" not in names
            assert "background.js" in names
            assert "popup.html" in names
            manifest = json.loads(zc.read("manifest.json").decode("utf-8"))
            assert "service_worker" in manifest["background"]
            assert "browser_specific_settings" not in manifest

    with zipfile.ZipFile(firefox_xpi) as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "manifest.firefox.json" not in names
        assert "background.js" in names
        assert "lib/target.js" in names
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["background"]["scripts"] == ["lib/target.js", "background.js"]
        assert manifest["browser_specific_settings"]["gecko"]["id"] == "ynk@nsisong.com"
        assert manifest["browser_specific_settings"]["gecko_android"]["strict_min_version"] == (
            "142.0"
        )
        bg_source = zf.read("background.js").decode("utf-8")
        assert "if (chrome.contextMenus?.onClicked)" in bg_source
        assert "if (chrome.downloads?.download)" in bg_source
