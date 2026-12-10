from __future__ import annotations

import os
import sqlite3
import stat
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from typer.testing import CliRunner
from ynk.cli import app as cli_app
from ynk.config import load_settings
from ynk.core.adapter import AuthenticationError, InstaloaderAdapter
from ynk.core.browser_session import (
    BrowserSessionError,
    detect_browsers,
    extract_instagram_cookies,
    parse_netscape_cookies,
)


def _create_firefox_cookies_db(db_path: Path) -> None:
    future = int(time.time()) + 3600
    past = int(time.time()) - 3600
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE moz_cookies (host TEXT, name TEXT, value TEXT, expiry INTEGER)"
        )
        conn.executemany(
            "INSERT INTO moz_cookies (host, name, value, expiry) VALUES (?, ?, ?, ?)",
            [
                (".instagram.com", "sessionid", "ff-sess-token", future),
                (".instagram.com", "csrftoken", "ff-csrf-token", future),
                (".instagram.com", "ds_user_id", "123456789", future),
                (".instagram.com", "old_cookie", "expired-val", past),
                (".example.com", "sessionid", "wrong-domain", future),
            ],
        )
        conn.commit()
    finally:
        conn.close()


def test_parse_netscape_cookies_filters_domain_httponly_and_expiry(tmp_path: Path) -> None:
    future = int(time.time()) + 3600
    past = int(time.time()) - 3600
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text(
        "\n".join(
            [
                "# Netscape HTTP Cookie File",
                f"#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t{future}\tsessionid\tsess-123",
                f".instagram.com\tTRUE\t/\tTRUE\t{future}\tcsrftoken\tcsrf-456",
                "www.instagram.com\tFALSE\t/\tTRUE\t0\tds_user_id\t98765",
                f".instagram.com\tTRUE\t/\tTRUE\t{past}\texpired_key\tdead",
                f".other.com\tTRUE\t/\tTRUE\t{future}\tsessionid\tother-sess",
            ]
        ),
        encoding="utf-8",
    )

    cookies = parse_netscape_cookies(cookie_file)
    assert cookies == {
        "sessionid": "sess-123",
        "csrftoken": "csrf-456",
        "ds_user_id": "98765",
    }

    source, extracted = extract_instagram_cookies(cookie_file=cookie_file)
    assert source == "cookies-file"
    assert extracted == cookies


def test_extract_from_firefox_sqlite_cookie_file(tmp_path: Path) -> None:
    db_path = tmp_path / "cookies.sqlite"
    _create_firefox_cookies_db(db_path)

    source, cookies = extract_instagram_cookies(cookie_file=db_path)
    assert source == "firefox-sqlite"
    assert cookies == {
        "sessionid": "ff-sess-token",
        "csrftoken": "ff-csrf-token",
        "ds_user_id": "123456789",
    }


def test_extract_from_cookie_file_missing_session_raises(tmp_path: Path) -> None:
    cookie_file = tmp_path / "empty.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    with pytest.raises(BrowserSessionError, match="sessionid"):
        extract_instagram_cookies(cookie_file=cookie_file)


def test_extract_unsupported_browser_raises() -> None:
    with pytest.raises(BrowserSessionError, match="Unsupported browser"):
        extract_instagram_cookies("netscape-navigator")


def test_detect_browsers_checks_paths_without_loading_cookies(tmp_path: Path) -> None:
    chrome_dir = tmp_path / "Chrome"
    chrome_dir.mkdir()
    zen_dir = tmp_path / "Zen"
    zen_dir.mkdir()

    def fake_paths(browser_id: str, platform: str | None = None) -> list[Path]:
        if browser_id == "chrome":
            return [chrome_dir]
        if browser_id == "zen":
            return [zen_dir]
        return [tmp_path / f"missing-{browser_id}"]

    with (
        patch("ynk.core.browser_session._candidate_cookie_paths", side_effect=fake_paths),
        patch("ynk.core.browser_session._load_browser_cookie3") as mock_bc3,
    ):
        browsers = detect_browsers(platform="linux")

    mock_bc3.assert_not_called()
    by_id = {b["id"]: b for b in browsers}
    assert by_id["chrome"]["detected"] is True
    assert by_id["zen"]["detected"] is True
    assert by_id["firefox"]["detected"] is False
    for expected_id in ("librewolf", "floorp", "waterfox", "edge", "opera", "opera_gx"):
        assert expected_id in by_id
    assert "safari" not in by_id


@pytest.mark.parametrize("browser_id", ["zen", "librewolf", "floorp", "waterfox"])
def test_extract_gecko_forks_uses_native_sqlite_fallback(
    tmp_path: Path, browser_id: str
) -> None:
    profile_dir = tmp_path / "default-release"
    profile_dir.mkdir()
    _create_firefox_cookies_db(profile_dir / "cookies.sqlite")

    with (
        patch("ynk.core.browser_session._load_browser_cookie3", return_value=None),
        patch(
            "ynk.core.browser_session._candidate_cookie_paths",
            return_value=[tmp_path],
        ),
    ):
        source, cookies = extract_instagram_cookies(browser_id)

    assert source == browser_id
    assert cookies["sessionid"] == "ff-sess-token"
    assert cookies["csrftoken"] == "ff-csrf-token"


def test_adapter_import_cookies_verifies_and_saves_0600(tmp_path: Path) -> None:
    adapter = InstaloaderAdapter()
    session_file = tmp_path / "session-creator"

    with patch("ynk.core.adapter.instaloader.Instaloader") as mock_cls:
        fake_loader = mock_cls.return_value
        fake_loader.test_login.return_value = "Creator_One"

        def _write_session(filename: str) -> None:
            Path(filename).write_bytes(b"session-bytes")

        fake_loader.save_session_to_file.side_effect = _write_session

        username = adapter.import_cookies(
            {"sessionid": "s1", "csrftoken": "c1", "ds_user_id": "42"},
            session_file=session_file,
        )

    assert username == "creator_one"
    assert adapter.get_logged_in_user() == "creator_one"
    assert session_file.exists()
    if os.name != "nt":
        assert stat.S_IMODE(session_file.stat().st_mode) == 0o600


def test_adapter_import_cookies_rejects_expired_session(tmp_path: Path) -> None:
    adapter = InstaloaderAdapter()
    with patch("ynk.core.adapter.instaloader.Instaloader") as mock_cls:
        mock_cls.return_value.test_login.return_value = None
        with pytest.raises(AuthenticationError, match="rejected"):
            adapter.import_cookies(
                {"sessionid": "expired", "csrftoken": "c1"},
                session_file=tmp_path / "session-x",
            )


def test_cli_login_from_browser_and_missing_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("YNK_CONFIG_DIR", str(tmp_path))
    runner = CliRunner()

    missing = runner.invoke(cli_app, ["login"])
    assert missing.exit_code == 2
    assert "--from-browser" in missing.output

    def fake_extract(
        browser: str = "auto", *, cookie_file: Path | None = None
    ) -> tuple[str, dict[str, str]]:
        assert browser == "chrome"
        assert cookie_file is None
        return "chrome", {"sessionid": "tok", "csrftoken": "csrf", "ds_user_id": "99"}

    def fake_import(
        self: Any,
        cookies: dict[str, str],
        username: str | None = None,
        session_file: Path | None = None,
    ) -> str:
        assert cookies["sessionid"] == "tok"
        return "alice"

    with (
        patch("ynk.cli.extract_instagram_cookies", side_effect=fake_extract),
        patch.object(InstaloaderAdapter, "import_cookies", fake_import),
    ):
        result = runner.invoke(cli_app, ["login", "--from-browser", "chrome"])

    assert result.exit_code == 0
    assert "@alice" in result.output
    assert "tok" not in result.output
    assert load_settings().active_session_user == "alice"
