from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from ynk.config import Settings
from ynk.core.adapter import TwoFactorRequiredError
from ynk.core.archive import Archive
from ynk.core.models import MediaItem, Source
from ynk.web.server import create_app

from tests.fixtures.fake_adapter import FakeAdapter


class TwoFactorFakeAdapter(FakeAdapter):
    def login(self, username: str, password: str, session_file: Path | None = None) -> None:
        if password == "needs2fa":
            raise TwoFactorRequiredError("2FA required")
        super().login(username, password)


def _make_client(
    tmp_path: Path, adapter: FakeAdapter | None = None
) -> tuple[TestClient, str, Archive]:
    archive = Archive(tmp_path / "ynk.db")
    settings = Settings(
        output_dir=tmp_path / "downloads", request_delay_min=0.5, request_delay_max=0.5
    )
    item = MediaItem(
        shortcode="API001",
        slide=0,
        username="natgeo",
        source=Source.REELS,
        video_url="https://cdn.example/api001.mp4",
        taken_at=datetime(2026, 2, 1, 10, 0, 0, tzinfo=timezone.utc),
        duration=22.0,
        caption="Ocean clip",
    )
    adp = adapter or FakeAdapter(profile_items={"natgeo": [item]})
    token = "test-secret-token"
    app = create_app(adapter=adp, archive=archive, settings=settings, csrf_token=token)
    return TestClient(app), token, archive


def test_csrf_and_origin_protection(tmp_path: Path) -> None:
    client, token, archive = _make_client(tmp_path)
    try:
        r_no_tok = client.post("/api/preview", json={"inputs": "natgeo"})
        assert r_no_tok.status_code == 403

        r_bad_origin = client.post(
            "/api/preview",
            json={"inputs": "natgeo"},
            headers={"X-YNK-Token": token, "Origin": "https://evil.example"},
        )
        assert r_bad_origin.status_code == 403

        r_ok = client.post(
            "/api/preview",
            json={"inputs": "natgeo"},
            headers={"X-YNK-Token": token, "Origin": "http://127.0.0.1:8765"},
        )
        assert r_ok.status_code == 200
        data = r_ok.json()
        assert data["targets"][0]["total_videos"] == 1
        assert data["targets"][0]["counts_by_source"] == {"reels": 1}

        ext_origin = "chrome-extension://" + "a" * 32
        r_ext_no_tok = client.post(
            "/api/preview",
            json={"inputs": "natgeo"},
            headers={"Origin": ext_origin},
        )
        assert r_ext_no_tok.status_code == 403

        r_ext_ok = client.post(
            "/api/preview",
            json={"inputs": "natgeo"},
            headers={"X-YNK-Token": token, "Origin": ext_origin},
        )
        assert r_ext_ok.status_code == 200
        assert r_ext_ok.headers.get("access-control-allow-origin") == ext_origin

        moz_origin = "moz-extension://550e8400-e29b-41d4-a716-446655440000"
        r_moz_preflight = client.options(
            "/api/preview",
            headers={
                "Origin": moz_origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type, X-YNK-Token",
            },
        )
        assert r_moz_preflight.status_code == 200
        assert r_moz_preflight.headers.get("access-control-allow-origin") == moz_origin

        r_moz_no_tok = client.post(
            "/api/preview",
            json={"inputs": "natgeo"},
            headers={"Origin": moz_origin},
        )
        assert r_moz_no_tok.status_code == 403

        r_moz_ok = client.post(
            "/api/preview",
            json={"inputs": "natgeo"},
            headers={"X-YNK-Token": token, "Origin": moz_origin},
        )
        assert r_moz_ok.status_code == 200
        assert r_moz_ok.headers.get("access-control-allow-origin") == moz_origin
    finally:
        client.app.state.job_manager.shutdown()  # type: ignore[attr-defined]
        archive.close()


def test_jobs_and_history_flow(tmp_path: Path) -> None:
    client, token, archive = _make_client(tmp_path)
    headers = {"X-YNK-Token": token}
    try:
        r = client.post("/api/jobs", json={"inputs": "natgeo"}, headers=headers)
        assert r.status_code == 200
        job_id = r.json()["job_id"]

        for _ in range(40):
            detail = client.get(f"/api/jobs/{job_id}").json()
            if detail["status"] == "completed":
                break
            time.sleep(0.05)

        assert detail["status"] == "completed"
        assert detail["downloaded"] == 1

        hist = client.get("/api/history").json()
        assert len(hist["jobs"]) == 1
        assert hist["jobs"][0]["id"] == job_id
    finally:
        client.app.state.job_manager.shutdown()  # type: ignore[attr-defined]
        archive.close()


def test_login_2fa_and_logout(tmp_path: Path) -> None:
    adapter = TwoFactorFakeAdapter()
    client, token, archive = _make_client(tmp_path, adapter=adapter)
    headers = {"X-YNK-Token": token}
    try:
        assert client.get("/api/session").json() == {
            "logged_in": False,
            "username": None,
            "threads": {"logged_in": False, "username": None},
            "youtube": {"logged_in": False, "username": None},
            "twitter": {"logged_in": False, "username": None},
        }

        r1 = client.post(
            "/api/login",
            json={"username": "alice", "password": "needs2fa"},
            headers=headers,
        )
        assert r1.status_code == 200
        assert r1.json() == {"ok": False, "needs_2fa": True}
        assert "needs2fa" not in r1.text

        r2 = client.post("/api/login/2fa", json={"code": "123456"}, headers=headers)
        assert r2.status_code == 200
        assert r2.json() == {"ok": True, "username": "alice"}

        assert client.get("/api/session").json() == {
            "logged_in": True,
            "username": "alice",
            "threads": {"logged_in": False, "username": None},
            "youtube": {"logged_in": False, "username": None},
            "twitter": {"logged_in": False, "username": None},
        }

        r3 = client.post("/api/logout", headers=headers)
        assert r3.status_code == 200
        assert client.get("/api/session").json() == {
            "logged_in": False,
            "username": None,
            "threads": {"logged_in": False, "username": None},
            "youtube": {"logged_in": False, "username": None},
            "twitter": {"logged_in": False, "username": None},
        }
    finally:
        client.app.state.job_manager.shutdown()  # type: ignore[attr-defined]
        archive.close()


def test_browser_session_endpoints(tmp_path: Path) -> None:
    client, token, archive = _make_client(tmp_path)
    headers = {"X-YNK-Token": token}
    try:
        r_browsers = client.get("/api/session/browsers")
        assert r_browsers.status_code == 200
        browsers = r_browsers.json()["browsers"]
        assert isinstance(browsers, list)
        assert any(b["id"] == "firefox" for b in browsers)

        r_no_tok = client.post("/api/login/browser", json={"browser": "chrome"})
        assert r_no_tok.status_code == 403

        fake_cookies = {
            "sessionid": "super-secret-session-cookie",
            "csrftoken": "csrf-val",
            "ds_user_id": "777",
        }
        with patch(
            "ynk.web.server.extract_instagram_cookies",
            return_value=("chrome", fake_cookies),
        ):
            r_ok = client.post(
                "/api/login/browser",
                json={"browser": "chrome", "username": "BrowserAlice"},
                headers=headers,
            )

        assert r_ok.status_code == 200
        assert r_ok.json() == {
            "ok": True,
            "platform": "instagram",
            "username": "browseralice",
            "browser": "chrome",
        }
        assert "super-secret-session-cookie" not in r_ok.text
        assert client.get("/api/session").json() == {
            "logged_in": True,
            "username": "browseralice",
            "threads": {"logged_in": False, "username": None},
            "youtube": {"logged_in": False, "username": None},
            "twitter": {"logged_in": False, "username": None},
        }

        from ynk.core.browser_session import BrowserSessionError

        with patch(
            "ynk.web.server.extract_instagram_cookies",
            side_effect=BrowserSessionError("No active Instagram session found in Firefox."),
        ):
            r_err = client.post(
                "/api/login/browser",
                json={"browser": "firefox"},
                headers=headers,
            )
        assert r_err.status_code == 400
        assert "No active Instagram session" in r_err.json()["detail"]
    finally:
        client.app.state.job_manager.shutdown()  # type: ignore[attr-defined]
        archive.close()


def test_settings_and_open_folder_validation(tmp_path: Path) -> None:
    client, token, archive = _make_client(tmp_path)
    headers = {"X-YNK-Token": token}
    try:
        r_get = client.get("/api/settings")
        assert r_get.status_code == 200
        assert r_get.json()["write_metadata"] is False

        r_put = client.put(
            "/api/settings",
            json={"write_metadata": True, "request_delay_min": 3.0},
            headers=headers,
        )
        assert r_put.status_code == 200
        assert r_put.json()["write_metadata"] is True
        assert r_put.json()["request_delay_min"] == 3.0

        r_escape = client.post(
            "/api/open-folder",
            json={"path": "/etc"},
            headers=headers,
        )
        assert r_escape.status_code == 400

        inside = tmp_path / "downloads" / "natgeo"
        with patch("ynk.web.server._open_in_file_manager") as mocked_open:
            r_valid = client.post(
                "/api/open-folder",
                json={"path": str(inside)},
                headers=headers,
            )
            assert r_valid.status_code == 200
            mocked_open.assert_called_once()

        r_bad_delay = client.put(
            "/api/settings",
            json={"request_delay_min": 8.0, "request_delay_max": 2.0},
            headers=headers,
        )
        assert r_bad_delay.status_code == 400
    finally:
        client.app.state.job_manager.shutdown()  # type: ignore[attr-defined]
        archive.close()


def test_index_health_and_clear_finished(tmp_path: Path) -> None:
    client, token, archive = _make_client(tmp_path)
    headers = {"X-YNK-Token": token}
    try:
        r_index = client.get("/")
        assert r_index.status_code == 200
        assert token in r_index.text
        assert r_index.headers.get("cache-control") == "no-store"

        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        r_job = client.post("/api/jobs", json={"inputs": "natgeo"}, headers=headers)
        assert r_job.status_code == 200
        job_id = r_job.json()["job_id"]

        for _ in range(40):
            detail = client.get(f"/api/jobs/{job_id}").json()
            if detail["status"] == "completed":
                break
            time.sleep(0.05)

        assert detail["status"] == "completed"
        assert client.post(f"/api/jobs/{job_id}/pause", headers=headers).status_code == 404
        assert client.post(f"/api/jobs/{job_id}/cancel", headers=headers).status_code == 404

        r_clear = client.post("/api/jobs/clear-finished", headers=headers)
        assert r_clear.status_code == 200
        assert r_clear.json() == {"cleared": 1}
        assert client.get("/api/jobs").json()["jobs"] == []
        assert len(client.get("/api/history").json()["jobs"]) == 1
    finally:
        client.app.state.job_manager.shutdown()  # type: ignore[attr-defined]
        archive.close()


def test_real_adapter_session_endpoint(tmp_path: Path) -> None:
    archive = Archive(tmp_path / "real.db")
    settings = Settings(output_dir=tmp_path / "downloads")
    app = create_app(archive=archive, settings=settings, csrf_token="real-tok")
    client = TestClient(app)
    try:
        r = client.get("/api/session")
        assert r.status_code == 200
        assert r.json() == {
            "logged_in": False,
            "username": None,
            "threads": {"logged_in": False, "username": None},
            "youtube": {"logged_in": False, "username": None},
            "twitter": {"logged_in": False, "username": None},
        }
    finally:
        app.state.job_manager.shutdown()
        archive.close()
