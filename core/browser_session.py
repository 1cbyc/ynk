from __future__ import annotations

import contextlib
import importlib
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any

from ynk.core.adapter import AdapterError

INSTAGRAM_DOMAIN = "instagram.com"
THREADS_DOMAINS = ("threads.com", "threads.net")
YOUTUBE_DOMAINS = ("youtube.com", "google.com")
TWITTER_DOMAINS = ("x.com", "twitter.com")
REQUIRED_COOKIES = ("sessionid", "csrftoken")
YOUTUBE_ANY_COOKIES = ("SAPISID", "SID", "LOGIN_INFO", "__Secure-3PAPISID")
TWITTER_REQUIRED_COOKIES = ("auth_token", "ct0")


class BrowserSessionError(AdapterError):
    pass


@dataclass(frozen=True)
class BrowserSpec:
    id: str
    label: str


BROWSER_SPECS: tuple[BrowserSpec, ...] = (
    BrowserSpec("firefox", "Firefox"),
    BrowserSpec("zen", "Zen Browser"),
    BrowserSpec("librewolf", "LibreWolf"),
    BrowserSpec("floorp", "Floorp"),
    BrowserSpec("waterfox", "Waterfox"),
    BrowserSpec("chrome", "Google Chrome"),
    BrowserSpec("edge", "Microsoft Edge"),
    BrowserSpec("brave", "Brave"),
    BrowserSpec("arc", "Arc"),
    BrowserSpec("opera", "Opera"),
    BrowserSpec("opera_gx", "Opera GX"),
    BrowserSpec("chromium", "Chromium"),
    BrowserSpec("vivaldi", "Vivaldi"),
    BrowserSpec("safari", "Safari"),
)

GECKO_BROWSERS: frozenset[str] = frozenset(
    {"firefox", "zen", "librewolf", "floorp", "waterfox"}
)

BROWSER_BY_ID: dict[str, BrowserSpec] = {spec.id: spec for spec in BROWSER_SPECS}
SUPPORTED_BROWSERS: tuple[str, ...] = ("auto", *(spec.id for spec in BROWSER_SPECS))


def _home_dir() -> Path:
    return Path.home()


def _candidate_cookie_paths(browser_id: str, platform: str | None = None) -> list[Path]:
    plat = platform or sys.platform
    home = _home_dir()
    local_app_data = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
    app_data = Path(os.environ.get("APPDATA", str(home / "AppData" / "Roaming")))

    if browser_id == "firefox":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "Firefox" / "Profiles"]
        if plat.startswith("win"):
            return [app_data / "Mozilla" / "Firefox" / "Profiles"]
        return [
            home / ".mozilla" / "firefox",
            home / "snap" / "firefox" / "common" / ".mozilla" / "firefox",
            home / ".var" / "app" / "org.mozilla.firefox" / ".mozilla" / "firefox",
        ]

    if browser_id == "zen":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "zen" / "Profiles"]
        if plat.startswith("win"):
            return [app_data / "zen" / "Profiles"]
        return [
            home / ".zen",
            home / ".var" / "app" / "app.zen_browser.zen" / ".zen",
        ]

    if browser_id == "librewolf":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "LibreWolf" / "Profiles"]
        if plat.startswith("win"):
            return [app_data / "LibreWolf" / "Profiles"]
        return [
            home / ".librewolf",
            home / ".var" / "app" / "io.gitlab.librewolf-community" / ".librewolf",
        ]

    if browser_id == "floorp":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "Floorp" / "Profiles"]
        if plat.startswith("win"):
            return [app_data / "Floorp" / "Profiles"]
        return [
            home / ".floorp",
            home / ".var" / "app" / "one.ablaze.floorp" / ".floorp",
        ]

    if browser_id == "waterfox":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "Waterfox" / "Profiles"]
        if plat.startswith("win"):
            return [app_data / "Waterfox" / "Profiles"]
        return [
            home / ".waterfox",
            home / ".var" / "app" / "net.waterfox.waterfox" / ".waterfox",
        ]

    if browser_id == "chrome":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "Google" / "Chrome"]
        if plat.startswith("win"):
            return [local_app_data / "Google" / "Chrome" / "User Data"]
        return [home / ".config" / "google-chrome"]

    if browser_id == "brave":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "BraveSoftware" / "Brave-Browser"]
        if plat.startswith("win"):
            return [local_app_data / "BraveSoftware" / "Brave-Browser" / "User Data"]
        return [home / ".config" / "BraveSoftware" / "Brave-Browser"]

    if browser_id == "edge":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "Microsoft Edge"]
        if plat.startswith("win"):
            return [local_app_data / "Microsoft" / "Edge" / "User Data"]
        return [home / ".config" / "microsoft-edge"]

    if browser_id == "arc":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "Arc" / "User Data"]
        if plat.startswith("win"):
            return [local_app_data / "Packages"]
        return []

    if browser_id == "chromium":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "Chromium"]
        if plat.startswith("win"):
            return [local_app_data / "Chromium" / "User Data"]
        return [home / ".config" / "chromium", home / "snap" / "chromium" / "common" / "chromium"]

    if browser_id == "vivaldi":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "Vivaldi"]
        if plat.startswith("win"):
            return [local_app_data / "Vivaldi" / "User Data"]
        return [home / ".config" / "vivaldi"]

    if browser_id == "opera":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "com.operasoftware.Opera"]
        if plat.startswith("win"):
            return [app_data / "Opera Software" / "Opera Stable"]
        return [home / ".config" / "opera"]

    if browser_id == "opera_gx":
        if plat == "darwin":
            return [home / "Library" / "Application Support" / "com.operasoftware.OperaGX"]
        if plat.startswith("win"):
            return [app_data / "Opera Software" / "Opera GX Stable"]
        return [home / ".config" / "opera-gx"]

    if browser_id == "safari":
        if plat == "darwin":
            return [
                home
                / "Library"
                / "Containers"
                / "com.apple.Safari"
                / "Data"
                / "Library"
                / "Cookies"
                / "Cookies.binarycookies",
                home / "Library" / "Cookies" / "Cookies.binarycookies",
            ]
        return []

    return []


def detect_browsers(platform: str | None = None) -> list[dict[str, Any]]:
    plat = platform or sys.platform
    results: list[dict[str, Any]] = []
    for spec in BROWSER_SPECS:
        if spec.id == "safari" and plat != "darwin":
            continue
        paths = _candidate_cookie_paths(spec.id, plat)
        detected = any(path.exists() for path in paths)
        results.append(
            {
                "id": spec.id,
                "label": spec.label,
                "detected": detected,
            }
        )
    return results


def _matches_domains(host: str, domains: tuple[str, ...]) -> bool:
    clean = host.strip().lower().lstrip(".")
    return any(clean == dom or clean.endswith(f".{dom}") for dom in domains)


def _is_instagram_host(host: str) -> bool:
    return _matches_domains(host, (INSTAGRAM_DOMAIN,))


def _is_threads_host(host: str) -> bool:
    return _matches_domains(host, THREADS_DOMAINS)


def _cookies_from_jar(
    jar: CookieJar,
    domains: tuple[str, ...] = (INSTAGRAM_DOMAIN,),
) -> dict[str, str]:
    now = time.time()
    cookies: dict[str, str] = {}
    for cookie in jar:
        if not _matches_domains(cookie.domain or "", domains):
            continue
        if cookie.expires is not None and cookie.expires > 0 and cookie.expires < now:
            continue
        if cookie.name and cookie.value is not None:
            cookies[str(cookie.name)] = str(cookie.value)
    return cookies


def _read_firefox_sqlite(
    sqlite_path: Path,
    domains: tuple[str, ...] = (INSTAGRAM_DOMAIN,),
) -> dict[str, str]:
    now = int(time.time())
    cookies: dict[str, str] = {}
    where_clause = " OR ".join("host LIKE ?" for _ in domains)
    params = tuple(f"%{dom}" for dom in domains)
    with tempfile.TemporaryDirectory(prefix="ynk-ff-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        with contextlib.suppress(OSError):
            os.chmod(tmp_root, 0o700)
        copied_db = tmp_root / "cookies.sqlite"
        shutil.copy2(sqlite_path, copied_db)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{sqlite_path}{suffix}")
            if sidecar.exists():
                with contextlib.suppress(OSError):
                    shutil.copy2(sidecar, tmp_root / f"cookies.sqlite{suffix}")

        conn = sqlite3.connect(f"file:{copied_db}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                f"SELECT host, name, value, expiry FROM moz_cookies WHERE {where_clause}",
                params,
            ).fetchall()
        finally:
            conn.close()

    for host, name, value, expiry in rows:
        if not _matches_domains(str(host or ""), domains):
            continue
        if expiry and int(expiry) > 0 and int(expiry) < now:
            continue
        if name and value is not None:
            cookies[str(name)] = str(value)
    return cookies


def _find_gecko_cookie_files(browser_id: str, platform: str | None = None) -> list[Path]:
    files: list[Path] = []
    for root in _candidate_cookie_paths(browser_id, platform):
        if not root.exists():
            continue
        for candidate in root.glob("*/cookies.sqlite"):
            if candidate.is_file():
                files.append(candidate)
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files


def _read_gecko_cookies_native(
    browser_id: str,
    platform: str | None = None,
    domains: tuple[str, ...] = (INSTAGRAM_DOMAIN,),
    validator: Callable[[dict[str, str]], bool] | None = None,
) -> dict[str, str]:
    check = validator or _has_session_cookies
    for sqlite_path in _find_gecko_cookie_files(browser_id, platform):
        with contextlib.suppress(OSError, sqlite3.Error):
            cookies = _read_firefox_sqlite(sqlite_path, domains=domains)
            if check(cookies):
                return cookies
    return {}


def parse_netscape_cookies(
    cookie_file: Path,
    domains: tuple[str, ...] = (INSTAGRAM_DOMAIN,),
) -> dict[str, str]:
    now = int(time.time())
    cookies: dict[str, str] = {}
    try:
        lines = cookie_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise BrowserSessionError(f"Could not read cookie file {cookie_file}: {exc}") from exc

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_") :]
        elif line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        host, _include_sub, _path, _secure, expiry_raw, name, value = parts[:7]
        if not _matches_domains(host, domains):
            continue
        with contextlib.suppress(ValueError):
            expiry = int(expiry_raw)
            if expiry > 0 and expiry < now:
                continue
        if name:
            cookies[name] = value
    return cookies


def _has_session_cookies(cookies: dict[str, str]) -> bool:
    return all(bool(cookies.get(key)) for key in REQUIRED_COOKIES)


def _has_youtube_session_cookies(cookies: dict[str, str]) -> bool:
    return any(bool(cookies.get(key)) for key in YOUTUBE_ANY_COOKIES)


def _load_browser_cookie3() -> Any | None:
    try:
        return importlib.import_module("browser_cookie3")
    except ImportError:
        return None


def _extract_from_single_browser(
    browser_id: str,
    *,
    domains: tuple[str, ...] = (INSTAGRAM_DOMAIN,),
    service_label: str = "Instagram",
    site_hint: str = "instagram.com",
    validator: Callable[[dict[str, str]], bool] | None = None,
) -> dict[str, str]:
    check = validator or _has_session_cookies
    spec = BROWSER_BY_ID.get(browser_id)
    if spec is None:
        supported = ", ".join(SUPPORTED_BROWSERS)
        raise BrowserSessionError(f"Unsupported browser '{browser_id}'. Supported: {supported}.")

    bc3 = _load_browser_cookie3()
    bc3_error: Exception | None = None

    if bc3 is not None:
        loader: Callable[..., CookieJar] | None = getattr(bc3, browser_id, None)
        if loader is not None:
            for domain in domains:
                try:
                    jar = loader(domain_name=domain)
                    cookies = _cookies_from_jar(jar, domains=domains)
                    if check(cookies):
                        return cookies
                except Exception as exc:
                    bc3_error = exc

    if browser_id in GECKO_BROWSERS:
        native_cookies = _read_gecko_cookies_native(
            browser_id,
            domains=domains,
            validator=check,
        )
        if check(native_cookies):
            return native_cookies

    if bc3 is None and browser_id not in GECKO_BROWSERS:
        raise BrowserSessionError(
            f"Reading cookies from {spec.label} requires `browser-cookie3`. "
            "Install it with `pip install browser-cookie3` or use a Gecko browser / `--cookies`."
        )

    if bc3_error is not None:
        detail = str(bc3_error).strip()
        if browser_id == "safari" and sys.platform == "darwin":
            raise BrowserSessionError(
                "Could not read Safari cookies (macOS requires Full Disk Access for your "
                "terminal). Try Chrome or Firefox instead."
            ) from bc3_error
        lower_detail = detail.lower()
        if any(tok in lower_detail for tok in ("keychain", "permission", "denied")):
            raise BrowserSessionError(
                f"Permission denied reading {spec.label} cookies. "
                f"Allow OS keychain access when prompted, or try Firefox."
            ) from bc3_error
        raise BrowserSessionError(
            f"Could not read {service_label} session from {spec.label}: {detail}"
        ) from bc3_error

    raise BrowserSessionError(
        f"No active {service_label} session found in {spec.label}. "
        f"Sign in to {site_hint} in {spec.label} and try again."
    )


def _extract_cookies_for_service(
    browser: str = "auto",
    *,
    cookie_file: Path | None = None,
    domains: tuple[str, ...] = (INSTAGRAM_DOMAIN,),
    service_label: str = "Instagram",
    site_hint: str = "instagram.com",
    cookie_hint: str = "`sessionid` and `csrftoken`",
    validator: Callable[[dict[str, str]], bool] | None = None,
) -> tuple[str, dict[str, str]]:
    check = validator or _has_session_cookies
    if cookie_file is not None:
        resolved = cookie_file.expanduser()
        if not resolved.exists() or not resolved.is_file():
            raise BrowserSessionError(f"Cookie file not found: {resolved}")
        header = resolved.read_bytes()[:16]
        if header.startswith(b"SQLite format 3"):
            cookies = _read_firefox_sqlite(resolved, domains=domains)
            source = "firefox-sqlite"
        else:
            cookies = parse_netscape_cookies(resolved, domains=domains)
            source = "cookies-file"
        if not check(cookies):
            raise BrowserSessionError(
                f"No logged-in {service_label} session cookies ({cookie_hint}) "
                f"found in {resolved.name}."
            )
        return source, cookies

    clean_browser = browser.strip().lower() or "auto"
    if clean_browser == "auto":
        candidates = detect_browsers()
        ordered_ids = [entry["id"] for entry in candidates if entry["detected"]]
        if not ordered_ids:
            ordered_ids = [entry["id"] for entry in candidates]
        last_error: BrowserSessionError | None = None
        for browser_id in ordered_ids:
            try:
                cookies = _extract_from_single_browser(
                    browser_id,
                    domains=domains,
                    service_label=service_label,
                    site_hint=site_hint,
                    validator=check,
                )
                if check(cookies):
                    return browser_id, cookies
            except BrowserSessionError as exc:
                last_error = exc
        if last_error is not None:
            raise BrowserSessionError(
                f"No logged-in {service_label} session found in your installed browsers. "
                f"Open {site_hint} in Chrome or Firefox, sign in, and try again."
            ) from last_error
        raise BrowserSessionError(
            "No supported browsers detected on this machine. Use `--cookies` or password login."
        )

    cookies = _extract_from_single_browser(
        clean_browser,
        domains=domains,
        service_label=service_label,
        site_hint=site_hint,
        validator=check,
    )
    return clean_browser, cookies


def extract_instagram_cookies(
    browser: str = "auto",
    *,
    cookie_file: Path | None = None,
) -> tuple[str, dict[str, str]]:
    return _extract_cookies_for_service(
        browser,
        cookie_file=cookie_file,
        domains=(INSTAGRAM_DOMAIN,),
        service_label="Instagram",
        site_hint="instagram.com",
    )


def extract_threads_cookies(
    browser: str = "auto",
    *,
    cookie_file: Path | None = None,
) -> tuple[str, dict[str, str]]:
    return _extract_cookies_for_service(
        browser,
        cookie_file=cookie_file,
        domains=THREADS_DOMAINS,
        service_label="Threads",
        site_hint="threads.com",
    )


def extract_youtube_cookies(
    browser: str = "auto",
    *,
    cookie_file: Path | None = None,
) -> tuple[str, dict[str, str]]:
    return _extract_cookies_for_service(
        browser,
        cookie_file=cookie_file,
        domains=YOUTUBE_DOMAINS,
        service_label="YouTube",
        site_hint="youtube.com",
        cookie_hint="`SAPISID` / `SID` / `LOGIN_INFO`",
        validator=_has_youtube_session_cookies,
    )


def _has_twitter_session_cookies(cookies: dict[str, str]) -> bool:
    return all(bool(cookies.get(k)) for k in TWITTER_REQUIRED_COOKIES)


def extract_twitter_cookies(
    browser: str = "auto",
    *,
    cookie_file: Path | None = None,
) -> tuple[str, dict[str, str]]:
    return _extract_cookies_for_service(
        browser,
        cookie_file=cookie_file,
        domains=TWITTER_DOMAINS,
        service_label="Twitter/X",
        site_hint="x.com",
        cookie_hint="`auth_token` / `ct0`",
        validator=_has_twitter_session_cookies,
    )
