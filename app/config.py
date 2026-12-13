"""Application settings, read from environment variables (.env in development)."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
ENGINE_DIR = BASE_DIR / "engine"

load_dotenv(BASE_DIR / ".env")


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value else default


def _resolve_path(value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (BASE_DIR / path).resolve()


def _database_url(default: str) -> str:
    url = os.environ.get("DATABASE_URL", default)
    prefix = "sqlite:///"
    if url.startswith(prefix) and url != "sqlite://" and not url.startswith(prefix + "/"):
        url = prefix + str(_resolve_path(url[len(prefix) :]))
    return url


class BaseConfig:
    APP_NAME = "Cash Reconciliation"
    SECRET_KEY = os.environ.get("SECRET_KEY", "")

    SQLALCHEMY_DATABASE_URI = _database_url("sqlite:///../Data/recon.db")
    SQLALCHEMY_ENGINE_OPTIONS: dict = {"pool_pre_ping": True}
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    STORAGE_DIR = _resolve_path(os.environ.get("STORAGE_DIR", "../Data/storage"))
    MAX_CONTENT_LENGTH = _env_int("MAX_UPLOAD_MB", 50) * 1024 * 1024
    # Engine settings that are not file locations (fund matrix sheets, bank texts); the locations of the
    # input files are replaced by the run's work folder
    ENGINE_CONFIG = _resolve_path(os.environ.get("ENGINE_CONFIG", "engine/config.ini"))
    ENGINE_TIMEOUT_SECONDS = _env_int("ENGINE_TIMEOUT_SECONDS", 600)

    # Sessions: idle timeout enforced server-side through the signed cookie's max age
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=_env_int("SESSION_TIMEOUT_MINUTES", 30))
    SESSION_REFRESH_EACH_REQUEST = True
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", False)
    REMEMBER_COOKIE_DURATION = timedelta(seconds=0)

    WTF_CSRF_TIME_LIMIT = None  # token lives as long as the session

    LOGIN_MAX_ATTEMPTS = _env_int("LOGIN_MAX_ATTEMPTS", 5)
    LOGIN_LOCK_MINUTES = _env_int("LOGIN_LOCK_MINUTES", 15)
    PASSWORD_MIN_LENGTH = 12

    DISPLAY_TIMEZONE = "Asia/Singapore"

    # Logs: "json" (one JSON object per line, for a log platform) or "text"; one line per request
    LOG_FORMAT = os.environ.get("LOG_FORMAT", "text").strip().lower()
    LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").strip().upper()
    LOG_REQUESTS = _env_bool("LOG_REQUESTS", True)

    CELERY = {
        "broker_url": os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
        "task_always_eager": _env_bool("CELERY_TASK_ALWAYS_EAGER", True),
        "task_eager_propagates": True,
        "task_ignore_result": True,
        "task_acks_late": True,
        "worker_prefetch_multiplier": 1,
        "task_soft_time_limit": 600,
        "task_time_limit": 660,
        "broker_connection_retry_on_startup": True,
        "worker_hijack_root_logger": False,  # the worker writes through the application's log handler
    }

    REQUIRE_SECRET_KEY = True


class DevelopmentConfig(BaseConfig):
    DEBUG = True
    LOG_REQUESTS = _env_bool("LOG_REQUESTS", False)  # the development server prints each request already


class TestingConfig(BaseConfig):
    TESTING = True
    SECRET_KEY = "test-secret-key"  # noqa: S105 - test configuration only
    SQLALCHEMY_DATABASE_URI = os.environ.get("TEST_DATABASE_URL") or "sqlite://"
    WTF_CSRF_ENABLED = False
    CELERY = {**BaseConfig.CELERY, "task_always_eager": True}
    ENGINE_CONFIG = BASE_DIR / "demo_data" / "scenarios" / "engine.ini"
    PASSWORD_HASH_METHOD = "pbkdf2:sha256:1000"  # noqa: S105 - a method name; fast hashing in tests only


class DemoConfig(BaseConfig):
    """Docker demo: PostgreSQL, Redis, gunicorn."""


class ProductionConfig(BaseConfig):
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", True)


CONFIGS: dict[str, type[BaseConfig]] = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "demo": DemoConfig,
    "production": ProductionConfig,
}


def get_config(name: str | None = None) -> type[BaseConfig]:
    key = (name or os.environ.get("APP_ENV", "development")).lower()
    if key not in CONFIGS:
        raise ValueError(f"Unknown APP_ENV '{key}'. Use one of: {', '.join(CONFIGS)}")
    return CONFIGS[key]
