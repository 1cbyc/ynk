"""SQLite archive for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from ynk.config import get_db_path
from ynk.core.models import ArchivedItem, ItemStatus, JobRecord, JobStatus

SCHEMA_VERSION = 1


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _migrate_v1(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS items (
            shortcode TEXT NOT NULL,
            slide INTEGER NOT NULL DEFAULT 0,
            username TEXT NOT NULL,
            source TEXT NOT NULL,
            path TEXT NOT NULL,
            bytes INTEGER NOT NULL DEFAULT 0,
            taken_at TEXT NOT NULL,
            downloaded_at TEXT NOT NULL,
            status TEXT NOT NULL,
            PRIMARY KEY (shortcode, slide)
        );

        CREATE INDEX IF NOT EXISTS idx_items_username ON items (username);
        CREATE INDEX IF NOT EXISTS idx_items_status ON items (status);

        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY,
            input TEXT NOT NULL,
            options_json TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            finished_at TEXT,
            found INTEGER NOT NULL DEFAULT 0,
            downloaded INTEGER NOT NULL DEFAULT 0,
            skipped INTEGER NOT NULL DEFAULT 0,
            failed INTEGER NOT NULL DEFAULT 0,
            error TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs (created_at DESC);
        """
    )


MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    1: _migrate_v1,
}


class Archive:
    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or get_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self.migrate()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get_schema_version(self) -> int:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_version (
                    version INTEGER NOT NULL,
                    applied_at TEXT NOT NULL
                )
                """
            )
            row = self._conn.execute(
                "SELECT MAX(version) AS version FROM schema_version"
            ).fetchone()
            if row is None or row["version"] is None:
                return 0
            return int(row["version"])

    def migrate(self, target_version: int = SCHEMA_VERSION) -> int:
        current = self.get_schema_version()
        with self._lock:
            for version in sorted(MIGRATIONS):
                if current < version <= target_version:
                    MIGRATIONS[version](self._conn)
                    self._conn.execute(
                        "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
                        (version, _utc_now()),
                    )
                    self._conn.commit()
                    current = version
        return current

    def has_downloaded_item(self, shortcode: str, slide: int = 0) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT status FROM items WHERE shortcode = ? AND slide = ?",
                (shortcode, slide),
            ).fetchone()
            return row is not None and str(row["status"]) == ItemStatus.DOWNLOADED.value

    def has_downloaded(self, shortcode: str, slide: int = 0) -> bool:
        return self.has_downloaded_item(shortcode, slide)

    def is_downloaded(self, shortcode: str, slide: int = 0) -> bool:
        return self.has_downloaded_item(shortcode, slide)

    def get_item(self, shortcode: str, slide: int = 0) -> ArchivedItem | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM items WHERE shortcode = ? AND slide = ?",
                (shortcode, slide),
            ).fetchone()
            if row is None:
                return None
            return ArchivedItem(**dict(row))

    def record_item(
        self,
        *,
        shortcode: str,
        slide: int,
        username: str,
        source: str,
        path: str,
        size_bytes: int = 0,
        num_bytes: int | None = None,
        taken_at: str,
        status: ItemStatus,
        downloaded_at: str | None = None,
    ) -> None:
        ts = downloaded_at or _utc_now()
        byte_count = num_bytes if num_bytes is not None else size_bytes
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO items (
                    shortcode, slide, username, source, path, bytes,
                    taken_at, downloaded_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(shortcode, slide) DO UPDATE SET
                    username = excluded.username,
                    source = excluded.source,
                    path = excluded.path,
                    bytes = excluded.bytes,
                    taken_at = excluded.taken_at,
                    downloaded_at = excluded.downloaded_at,
                    status = excluded.status
                """,
                (
                    shortcode,
                    slide,
                    username,
                    source,
                    path,
                    byte_count,
                    taken_at,
                    ts,
                    status.value,
                ),
            )
            self._conn.commit()

    def list_downloaded_profiles(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT DISTINCT username FROM items
                WHERE status = ?
                ORDER BY username ASC
                """,
                (ItemStatus.DOWNLOADED.value,),
            ).fetchall()
            return [str(row["username"]) for row in rows]

    def list_downloaded_profile_targets(self) -> list[tuple[str, str]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT DISTINCT
                    CASE
                        WHEN source = 'threads' THEN 'threads'
                        WHEN source = 'youtube' THEN 'youtube'
                        WHEN source = 'twitter' THEN 'twitter'
                        ELSE 'instagram'
                    END AS platform,
                    username
                FROM items
                WHERE status = ?
                ORDER BY platform ASC, username ASC
                """,
                (ItemStatus.DOWNLOADED.value,),
            ).fetchall()
            return [(str(row["platform"]), str(row["username"])) for row in rows]

    def create_job(
        self,
        job_or_id: JobRecord | str,
        input_text: str = "",
        options_json: str = "{}",
    ) -> JobRecord:
        if isinstance(job_or_id, JobRecord):
            record = job_or_id
        else:
            now = _utc_now()
            record = JobRecord(
                id=job_or_id,
                input=input_text,
                options_json=options_json,
                status=JobStatus.PENDING,
                created_at=now,
            )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO jobs (
                    id, input, options_json, status, created_at,
                    finished_at, found, downloaded, skipped, failed, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.input,
                    record.options_json,
                    record.status.value,
                    record.created_at,
                    record.finished_at,
                    record.found,
                    record.downloaded,
                    record.skipped,
                    record.failed,
                    record.error,
                ),
            )
            self._conn.commit()
        return record

    def update_job(
        self,
        job_id: str,
        *,
        status: JobStatus | None = None,
        finished_at: str | None = None,
        found: int | None = None,
        downloaded: int | None = None,
        skipped: int | None = None,
        failed: int | None = None,
        error: str | None = None,
    ) -> JobRecord | None:
        fields: list[str] = []
        values: list[object] = []
        if status is not None:
            fields.append("status = ?")
            values.append(status.value)
        if finished_at is not None:
            fields.append("finished_at = ?")
            values.append(finished_at)
        if found is not None:
            fields.append("found = ?")
            values.append(found)
        if downloaded is not None:
            fields.append("downloaded = ?")
            values.append(downloaded)
        if skipped is not None:
            fields.append("skipped = ?")
            values.append(skipped)
        if failed is not None:
            fields.append("failed = ?")
            values.append(failed)
        if error is not None:
            fields.append("error = ?")
            values.append(error)

        if not fields:
            return self.get_job(job_id)

        values.append(job_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE jobs SET {', '.join(fields)} WHERE id = ?",
                values,
            )
            self._conn.commit()
        return self.get_job(job_id)

    def get_job(self, job_id: str) -> JobRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            return JobRecord(**dict(row))

    def list_jobs(self, limit: int = 20) -> list[JobRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [JobRecord(**dict(row)) for row in rows]
