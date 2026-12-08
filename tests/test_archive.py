from __future__ import annotations

from pathlib import Path

from ynk.core.archive import SCHEMA_VERSION, Archive
from ynk.core.models import ItemStatus, JobStatus


def test_archive_migration_and_schema_version(tmp_path: Path) -> None:
    db_path = tmp_path / "ynk.db"
    archive = Archive(db_path)
    assert archive.get_schema_version() == SCHEMA_VERSION
    assert archive.migrate() == SCHEMA_VERSION
    archive.close()


def test_archive_items_crud(tmp_path: Path) -> None:
    archive = Archive(tmp_path / "ynk.db")
    assert not archive.has_downloaded_item("ABC123", 0)

    archive.record_item(
        shortcode="ABC123",
        slide=0,
        username="natgeo",
        source="posts",
        path="/tmp/video.mp4",
        size_bytes=1024,
        taken_at="2025-01-01T00:00:00+00:00",
        status=ItemStatus.DOWNLOADED,
    )
    assert archive.has_downloaded_item("ABC123", 0)
    assert not archive.has_downloaded_item("ABC123", 1)

    item = archive.get_item("ABC123", 0)
    assert item is not None
    assert item.username == "natgeo"
    assert item.bytes == 1024
    assert archive.list_downloaded_profiles() == ["natgeo"]

    archive.record_item(
        shortcode="FAIL1",
        slide=0,
        username="other",
        source="reels",
        path="",
        size_bytes=0,
        taken_at="2025-01-02T00:00:00+00:00",
        status=ItemStatus.FAILED,
    )
    assert not archive.has_downloaded_item("FAIL1", 0)
    assert archive.list_downloaded_profiles() == ["natgeo"]
    archive.close()


def test_archive_jobs_crud(tmp_path: Path) -> None:
    archive = Archive(tmp_path / "ynk.db")
    job = archive.create_job("job-1", "natgeo", "{}")
    assert job.status == JobStatus.PENDING

    updated = archive.update_job(
        "job-1",
        status=JobStatus.COMPLETED,
        found=5,
        downloaded=3,
        skipped=2,
        failed=0,
    )
    assert updated is not None
    assert updated.status == JobStatus.COMPLETED
    assert updated.found == 5
    assert updated.downloaded == 3
    assert len(archive.list_jobs(limit=10)) == 1
    archive.close()
