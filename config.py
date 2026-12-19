"""Configuration and platform paths for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

from platformdirs import user_config_dir
from pydantic import BaseModel, Field, field_validator

DEFAULT_TEMPLATE = "{date}_{shortcode}{slide}"


class Settings(BaseModel):
    output_dir: Path = Field(default_factory=lambda: Path.home() / "ynk-downloads")
    filename_template: str = Field(default=DEFAULT_TEMPLATE)
    request_delay_min: float = Field(default=2.0, ge=0.5, le=60.0)
    request_delay_max: float = Field(default=5.0, ge=0.5, le=120.0)
    write_metadata: bool = False
    download_thumbnails: bool = False
    max_workers: int = Field(default=1, ge=1, le=2)
    active_session_user: str | None = None
    active_threads_session_user: str | None = None
    active_youtube_session_user: str | None = None
    active_twitter_session_user: str | None = None

    @field_validator("output_dir", mode="after")
    @classmethod
    def _expand_output_dir(cls, value: Path) -> Path:
        return value.expanduser()


def get_config_dir() -> Path:
    override = os.environ.get("YNK_CONFIG_DIR")
    path = Path(override).expanduser() if override else Path(user_config_dir("ynk"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_settings_path() -> Path:
    return get_config_dir() / "settings.json"


def get_db_path() -> Path:
    return get_config_dir() / "ynk.db"


def get_log_path() -> Path:
    log_dir = get_config_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / "ynk.log"


def get_sessions_dir() -> Path:
    sessions_dir = get_config_dir() / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    return sessions_dir


def _safe_session_slug(username: str) -> str:
    clean = username.strip().lstrip("@").lower()
    slug = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in clean).strip("._-")
    return slug or "user"


def get_session_file(username: str) -> Path:
    return get_sessions_dir() / f"session-{_safe_session_slug(username)}"


def get_threads_session_file(username: str) -> Path:
    return get_sessions_dir() / f"threads-session-{_safe_session_slug(username)}.json"


def get_youtube_session_file(username: str) -> Path:
    return get_sessions_dir() / f"youtube-session-{_safe_session_slug(username)}.txt"


def get_twitter_session_file(username: str) -> Path:
    return get_sessions_dir() / f"twitter-session-{_safe_session_slug(username)}.json"


def load_settings() -> Settings:
    path = get_settings_path()
    if not path.exists():
        return Settings()
    raw = path.read_text(encoding="utf-8")
    return Settings.model_validate_json(raw)


def save_settings(settings: Settings) -> Path:
    path = get_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(settings.model_dump_json(indent=2), encoding="utf-8")
    return path


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    logger = logging.getLogger("ynk")
    if logger.handlers:
        return logger
    logger.setLevel(level)
    handler = RotatingFileHandler(
        get_log_path(),
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    return logger
