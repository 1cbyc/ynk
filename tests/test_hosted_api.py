from __future__ import annotations

import base64
import io
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from ynk.config import Settings
from ynk.core.archive import Archive
from ynk.core.models import MediaItem, Source, VideoQuality
from ynk.web.hosted import IpRateLimiter
from ynk.web.server import create_app

from tests.fixtures.fake_adapter import FakeAdapter


def _make_hosted_client(
    tmp_path: Path,
    *,
    download_limiter: IpRateLimiter | None = None,
    docs_password: str | None = None,
    docs_username: str | None = None,
) -> tuple[TestClient, Archive]:
    archive = Archive(tmp_path / "server.db")
    settings = Settings(
        output_dir=tmp_path / "unused",
        request_delay_min=0.5,
        request_delay_max=0.5,
    )
    items = [
        MediaItem(
            shortcode=f"PUB{i:03d}",
            slide=0,
            username="natgeo",
            source=Source.REELS,
            video_url=f"https://cdn.example/pub{i}.mp4",
            taken_at=datetime(2026, 6, 10 + i, 12, 0, tzinfo=timezone.utc),
            duration=15.0,
            caption=f"Clip {i}",
            post_url=f"https://www.instagram.com/p/PUB{i:03d}/",
        )
        for i in range(1, 3)
    ]
    adapter = FakeAdapter(profile_items={"natgeo": items})
    adapter.payloads = {item.video_url: f"video-data-{item.shortcode}".encode() for item in items}
    app = create_app(
        adapter=adapter,
        archive=archive,
        settings=settings,
        hosted_mode=True,
        allowed_origins=["https://ynk.nsisong.com"],
        hosted_tmp_dir=tmp_path / "hosted-jobs",
        hosted_download_limiter=download_limiter,
        docs_password=docs_password,
        docs_username=docs_username,
    )
    return TestClient(app), archive


def test_hosted_blocks_local_only_endpoints_and_bad_origins(tmp_path: Path) -> None:
    client, archive = _make_hosted_client(tmp_path)
    try:
        health = client.get("/api/health")
        assert health.status_code == 200
        health_json = health.json()
        assert health_json["mode"] == "hosted"
        assert "ffmpeg" in health_json
        assert health_json["qualities"] == ["best", "720p", "480p", "360p", "mp3"]

        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404

        for method, path in [
            ("GET", "/api/settings"),
            ("GET", "/api/history"),
            ("GET", "/api/session"),
            ("GET", "/api/session/browsers"),
            ("POST", "/api/login"),
            ("POST", "/api/login/browser"),
            ("POST", "/api/open-folder"),
            ("POST", "/api/jobs"),
        ]:
            resp = client.request(method, path, json={})
            assert resp.status_code == 403, f"Expected 403 for {method} {path}"

        bad_origin = client.post(
            "/api/public/preview",
            json={"inputs": "natgeo"},
            headers={"Origin": "https://evil.example"},
        )
        assert bad_origin.status_code == 403

        ext_origin = "chrome-extension://" + "a" * 32
        ext_ok = client.post(
            "/api/public/preview",
            json={"inputs": "natgeo"},
            headers={"Origin": ext_origin},
        )
        assert ext_ok.status_code == 200

        ext_bad = client.post(
            "/api/public/preview",
            json={"inputs": "natgeo"},
            headers={"Origin": "chrome-extension://not-a-valid-id"},
        )
        assert ext_bad.status_code == 403

        moz_origin = "moz-extension://550e8400-e29b-41d4-a716-446655440000"
        moz_ok = client.post(
            "/api/public/preview",
            json={"inputs": "natgeo"},
            headers={"Origin": moz_origin},
        )
        assert moz_ok.status_code == 200
        assert moz_ok.headers.get("access-control-allow-origin") == moz_origin

        moz_bad = client.post(
            "/api/public/preview",
            json={"inputs": "natgeo"},
            headers={"Origin": "moz-extension://bad.host.name"},
        )
        assert moz_bad.status_code == 403
    finally:
        client.close()
        archive.close()


def test_hosted_preview_download_file_and_zip_flow(tmp_path: Path) -> None:
    client, archive = _make_hosted_client(tmp_path)
    headers = {"Origin": "https://ynk.nsisong.com"}
    try:
        prev = client.post(
            "/api/public/preview",
            json={"inputs": "natgeo", "options": {"limit": 50, "stories": True}},
            headers=headers,
        )
        assert prev.status_code == 200
        data = prev.json()
        assert data["limits"]["max_targets"] == 1
        assert data["limits"]["max_videos"] == 1
        assert data["targets"][0]["total_videos"] == 1

        too_many = client.post(
            "/api/public/preview",
            json={"inputs": "a, b"},
            headers=headers,
        )
        assert too_many.status_code == 400

        created = client.post(
            "/api/public/jobs",
            json={"inputs": "natgeo", "options": {"limit": 5}},
            headers=headers,
        )
        assert created.status_code == 200
        assert created.json()["max_videos"] == 1
        job_id = created.json()["job_id"]
        token = created.json()["token"]

        assert client.get(f"/api/public/jobs/{job_id}").status_code == 401
        assert client.get(f"/api/public/jobs/{job_id}?token=wrong").status_code == 404

        detail: dict[str, object] = {}
        for _ in range(60):
            resp = client.get(f"/api/public/jobs/{job_id}?token={token}")
            assert resp.status_code == 200
            detail = resp.json()
            if detail["status"] == "completed":
                break
            time.sleep(0.05)

        assert detail["status"] == "completed"
        files = detail["files"]
        assert isinstance(files, list)
        assert len(files) == 1

        first_name = files[0]["name"]
        dl = client.get(f"/api/public/jobs/{job_id}/files/{first_name}?token={token}")
        assert dl.status_code == 200
        assert dl.content.startswith(b"video-data-PUB")

        traversal = client.get(f"/api/public/jobs/{job_id}/files/..%2Fjob.db?token={token}")
        assert traversal.status_code in {400, 404}

        bundle = client.get(f"/api/public/jobs/{job_id}/bundle.zip?token={token}")
        assert bundle.status_code == 200
        with zipfile.ZipFile(io.BytesIO(bundle.content)) as zf:
            assert len(zf.namelist()) == 1
    finally:
        client.close()
        archive.close()


def test_hosted_rate_limit(tmp_path: Path) -> None:
    limiter = IpRateLimiter(max_requests=1, window_seconds=60.0)
    client, archive = _make_hosted_client(tmp_path, download_limiter=limiter)
    try:
        r1 = client.post("/api/public/jobs", json={"inputs": "natgeo"})
        assert r1.status_code == 200
        r2 = client.post("/api/public/jobs", json={"inputs": "natgeo"})
        assert r2.status_code == 429
    finally:
        client.close()
        archive.close()


def test_hosted_docs_basic_auth(tmp_path: Path) -> None:
    client, archive = _make_hosted_client(
        tmp_path,
        docs_username="admin",
        docs_password="test-docs-secret",
    )
    try:
        for path in ("/docs", "/redoc", "/openapi.json"):
            unauth = client.get(path)
            assert unauth.status_code == 401
            assert "Basic" in unauth.headers.get("www-authenticate", "")

        bad_creds = base64.b64encode(b"admin:wrong").decode("ascii")
        wrong = client.get("/docs", headers={"Authorization": f"Basic {bad_creds}"})
        assert wrong.status_code == 401

        good_creds = base64.b64encode(b"admin:test-docs-secret").decode("ascii")
        for path in ("/docs", "/redoc", "/openapi.json"):
            ok = client.get(path, headers={"Authorization": f"Basic {good_creds}"})
            assert ok.status_code == 200
    finally:
        client.close()
        archive.close()


def test_hosted_mp3_conversion_download_and_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_transcode(src_path: Path, dest_path: Path, quality: VideoQuality) -> int:
        assert src_path.exists()
        assert quality == VideoQuality.MP3
        payload = b"ID3-hosted-mp3"
        dest_path.write_bytes(payload)
        return len(payload)

    monkeypatch.setattr("ynk.core.downloader.transcode_media", fake_transcode)
    client, archive = _make_hosted_client(tmp_path)
    headers = {"Origin": "https://ynk.nsisong.com"}
    try:
        created = client.post(
            "/api/public/jobs",
            json={"inputs": "natgeo", "options": {"limit": 2, "quality": "mp3"}},
            headers=headers,
        )
        assert created.status_code == 200
        job_id = created.json()["job_id"]
        token = created.json()["token"]

        detail: dict[str, object] = {}
        for _ in range(60):
            resp = client.get(f"/api/public/jobs/{job_id}?token={token}")
            assert resp.status_code == 200
            detail = resp.json()
            if detail["status"] == "completed":
                break
            time.sleep(0.05)

        assert detail["status"] == "completed"
        assert detail["quality"] == "mp3"
        files = detail["files"]
        assert isinstance(files, list)
        assert len(files) == 1
        assert all(f["name"].endswith(".mp3") for f in files)

        dl = client.get(f"/api/public/jobs/{job_id}/files/{files[0]['name']}?token={token}")
        assert dl.status_code == 200
        assert dl.headers["content-type"].startswith("audio/mpeg")
        assert dl.content == b"ID3-hosted-mp3"

        bundle = client.get(f"/api/public/jobs/{job_id}/bundle.zip?token={token}")
        assert bundle.status_code == 200
        with zipfile.ZipFile(io.BytesIO(bundle.content)) as zf:
            names = zf.namelist()
            assert len(names) == 1
            assert all(name.endswith(".mp3") for name in names)
    finally:
        client.close()
        archive.close()
