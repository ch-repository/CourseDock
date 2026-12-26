from __future__ import annotations

import os
import secrets
import shutil
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return int(value)


def env_path(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    if not value or not value.strip():
        return default
    return Path(value).expanduser()


class Config:
    def __init__(self, overrides: dict | None = None):
        self.BASE_DIR = BASE_DIR
        self.DATA_DIR = env_path("DATA_DIR", BASE_DIR / "data")
        self.DATABASE_PATH = env_path("DATABASE_PATH", self.DATA_DIR / "study.sqlite3")
        self.UPLOADS_DIR = env_path("UPLOADS_DIR", BASE_DIR / "uploads")
        self.MEDIA_DIR = env_path("MEDIA_DIR", BASE_DIR / "media")
        self.BACKUP_DIR = env_path("BACKUP_DIR", BASE_DIR / "backups")

        self.APP_BASE_URL = os.environ.get("APP_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
        self.APP_NAME = "自习坞"
        self.TIMEZONE = os.environ.get("APP_TIMEZONE", "Asia/Shanghai")

        secret_key = os.environ.get("SECRET_KEY", "").strip()
        if not secret_key:
            secret_key = self._load_or_create_secret_key()
        self.SECRET_KEY = secret_key

        self.SESSION_COOKIE_NAME = "coursedock_session"
        self.SESSION_COOKIE_HTTPONLY = True
        self.SESSION_COOKIE_SAMESITE = "Lax"
        self.SESSION_COOKIE_SECURE = env_bool(
            "SESSION_COOKIE_SECURE", self.APP_BASE_URL.startswith("https://")
        )
        self.PERMANENT_SESSION_LIFETIME = timedelta(days=env_int("SESSION_DAYS", 30))
        self.SESSION_REFRESH_EACH_REQUEST = True

        self.UPLOAD_CHUNK_SIZE = env_int("UPLOAD_CHUNK_SIZE", 8 * 1024 * 1024)
        self.MAX_UPLOAD_BYTES = env_int("MAX_UPLOAD_BYTES", 20 * 1024 * 1024 * 1024)
        self.MAX_CONTENT_LENGTH = max(self.UPLOAD_CHUNK_SIZE + 2 * 1024 * 1024, 12 * 1024 * 1024)
        self.MAX_COVER_BYTES = 5 * 1024 * 1024
        self.ALLOWED_VIDEO_EXTS = (
            "mp4", "m4v", "mkv", "mov", "webm", "flv", "ts", "avi", "wmv", "mpg", "mpeg",
        )
        self.ALLOWED_COVER_EXTS = ("jpg", "jpeg", "png", "webp")

        self.FFMPEG_BIN = os.environ.get("FFMPEG_BIN", "").strip() or shutil.which("ffmpeg") or "ffmpeg"
        self.FFPROBE_BIN = os.environ.get("FFPROBE_BIN", "").strip() or shutil.which("ffprobe") or "ffprobe"
        self.TRANSCODE_MAX_HEIGHT = env_int("TRANSCODE_MAX_HEIGHT", 1080)
        self.TRANSCODE_MAX_WIDTH = env_int("TRANSCODE_MAX_WIDTH", 1920)
        self.TRANSCODE_CRF = env_int("TRANSCODE_CRF", 23)
        self.TRANSCODE_PRESET = os.environ.get("TRANSCODE_PRESET", "veryfast").strip() or "veryfast"
        self.FFMPEG_TIMEOUT_SECONDS = env_int("FFMPEG_TIMEOUT_SECONDS", 4 * 3600)

        self.TRASH_RETENTION_DAYS = env_int("TRASH_RETENTION_DAYS", 7)

        self.FEISHU_WEBHOOK_URL = os.environ.get("FEISHU_WEBHOOK_URL", "").strip()
        self.FEISHU_WEBHOOK_SECRET = os.environ.get("FEISHU_WEBHOOK_SECRET", "").strip()
        self.REMINDER_ENABLED = env_bool("REMINDER_ENABLED", True)
        self.REMINDER_TIME = os.environ.get("REMINDER_TIME", "20:00").strip() or "20:00"
        self.REMINDER_GRACE_MINUTES = env_int("REMINDER_GRACE_MINUTES", 180)
        self.REMINDER_MAX_ATTEMPTS = max(1, env_int("REMINDER_MAX_ATTEMPTS", 4))
        self.REMINDER_NOTIFY_EMPTY = env_bool("REMINDER_NOTIFY_EMPTY", False)
        self.REMINDER_DONE_MODE = os.environ.get("REMINDER_DONE_MODE", "summary").strip() or "summary"

        self.ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin").strip() or "admin"
        self.ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
        self.SETUP_CODE = os.environ.get("SETUP_CODE", "").strip()

        self.WORKER_POLL_SECONDS = float(os.environ.get("WORKER_POLL_SECONDS", "2"))
        self.REMINDER_RETRY_BACKOFF = (30, 120, 300)

        if overrides:
            for key, value in overrides.items():
                setattr(self, key, value)
            self.PERMANENT_SESSION_LIFETIME = timedelta(
                seconds=self.PERMANENT_SESSION_LIFETIME.total_seconds()
            )

    def _load_or_create_secret_key(self) -> str:
        self.DATA_DIR.mkdir(parents=True, exist_ok=True)
        key_file = self.DATA_DIR / "secret_key"
        if key_file.exists():
            value = key_file.read_text(encoding="utf-8").strip()
            if value:
                return value
        value = secrets.token_hex(32)
        key_file.write_text(value, encoding="utf-8")
        try:
            os.chmod(key_file, 0o600)
        except OSError:
            pass
        return value

    def ensure_directories(self) -> None:
        for path in (self.DATA_DIR, self.UPLOADS_DIR, self.MEDIA_DIR, self.BACKUP_DIR):
            path.mkdir(parents=True, exist_ok=True)
        for sub in ("ready", "posters", "covers", "trash"):
            (self.MEDIA_DIR / sub).mkdir(parents=True, exist_ok=True)
