"""Application configuration.

Configuration is read from the process environment merged over the repository-root
``.env`` file. Explicitly set environment variables always take precedence over
values in ``.env``. Loading does not mutate ``os.environ``.

All problems are collected and reported together in a single
:class:`~ingestion.src.exceptions.ConfigurationError`. The API key is never
included in error messages, ``repr`` output or logs.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import dotenv_values

from ingestion.src.exceptions import ConfigurationError

DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[2]
VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
SUPPORTED_STORAGE_MODES = ("local",)
SERVER_REQUESTS_PER_MINUTE_LIMIT = 100  # verified BBS limit


@dataclass(frozen=True)
class Settings:
    """Validated, immutable application settings."""

    api_key: str = field(repr=False)
    base_url: str
    requests_per_minute: int
    daily_request_limit: int
    daily_request_budget: int
    timeout_seconds: float
    max_retries: int
    page_size: int
    backoff_base_seconds: float
    max_backoff_seconds: float
    include_sport_param: bool
    season: int
    lookback_days: int
    app_env: str
    log_level: str
    timezone_name: str
    storage_mode: str
    project_root: Path
    raw_dir: Path
    normalized_dir: Path
    quarantine_dir: Path
    metadata_db_path: Path
    log_dir: Path
    retry_base_minutes: float
    retry_max_hours: float
    run_lock_stale_minutes: float
    excluded_season_types: tuple[str, ...] = ()
    aws_region: str | None = None
    s3_bucket_name: str | None = None

    @property
    def timezone(self) -> ZoneInfo:
        """The application scheduling timezone."""
        return ZoneInfo(self.timezone_name)

    def __str__(self) -> str:  # pragma: no cover - convenience only
        return f"Settings(env={self.app_env}, base_url={self.base_url}, season={self.season})"


class _Reader:
    """Collects typed values and validation errors from a merged environment mapping."""

    def __init__(self, env: Mapping[str, str | None]) -> None:
        self._env = env
        self.errors: list[str] = []

    def raw(self, name: str) -> str | None:
        value = self._env.get(name)
        if value is None:
            return None
        value = value.strip()
        return value or None

    def string(self, name: str, default: str | None = None, *, required: bool = False) -> str | None:
        value = self.raw(name)
        if value is None:
            if required:
                self.errors.append(f"{name} is required but missing or empty")
            return default
        return value

    def integer(
        self,
        name: str,
        default: int | None,
        *,
        minimum: int | None = None,
        maximum: int | None = None,
        required: bool = False,
    ) -> int:
        value = self.raw(name)
        if value is None:
            if required or default is None:
                self.errors.append(f"{name} is required but missing or empty")
                return 0
            return default
        try:
            parsed = int(value)
        except ValueError:
            self.errors.append(f"{name} must be an integer (got {value!r})")
            return default if default is not None else 0
        self._check_range(name, parsed, minimum, maximum)
        return parsed

    def number(
        self,
        name: str,
        default: float,
        *,
        minimum: float | None = None,
        maximum: float | None = None,
    ) -> float:
        value = self.raw(name)
        if value is None:
            return default
        try:
            parsed = float(value)
        except ValueError:
            self.errors.append(f"{name} must be a number (got {value!r})")
            return default
        self._check_range(name, parsed, minimum, maximum)
        return parsed

    def boolean(self, name: str, default: bool) -> bool:
        value = self.raw(name)
        if value is None:
            return default
        lowered = value.lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
        self.errors.append(f"{name} must be a boolean (true/false), got {value!r}")
        return default

    def _check_range(self, name: str, value: float, minimum: float | None, maximum: float | None) -> None:
        if minimum is not None and value < minimum:
            self.errors.append(f"{name} must be >= {minimum} (got {value})")
        if maximum is not None and value > maximum:
            self.errors.append(f"{name} must be <= {maximum} (got {value})")


def _resolve_path(root: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (root / path)


def load_settings(
    environ: Mapping[str, str] | None = None,
    env_file: Path | None | bool = True,
    *,
    require_api_key: bool = True,
) -> Settings:
    """Load and validate settings.

    Args:
        environ: Explicit environment mapping. Defaults to ``os.environ``.
        env_file: ``True`` loads ``<project_root>/.env``; a path loads that file;
            ``False``/``None`` disables ``.env`` loading (used by tests).
        require_api_key: ``False`` for read-only tools (the report CLI) that never
            call the API. The key is then not read at all and ``api_key`` is ``""``.

    Raises:
        ConfigurationError: if any setting is missing or invalid.
    """
    process_env: Mapping[str, str] = os.environ if environ is None else environ
    project_root = Path(process_env.get("PROJECT_ROOT") or DEFAULT_PROJECT_ROOT).resolve()

    file_values: dict[str, str | None] = {}
    if env_file is True:
        env_path = project_root / ".env"
        if env_path.is_file():
            file_values = dict(dotenv_values(env_path))
    elif isinstance(env_file, Path):
        if not env_file.is_file():
            raise ConfigurationError(f"Configured env file does not exist: {env_file}")
        file_values = dict(dotenv_values(env_file))

    merged: dict[str, str | None] = {**file_values, **process_env}
    r = _Reader(merged)

    api_key = (r.string("BBS_API_KEY", required=True) or "") if require_api_key else ""
    base_url = (r.string("BBS_BASE_URL", "https://api.bigballsdata.com") or "").rstrip("/")
    parsed_url = urlparse(base_url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
        r.errors.append(f"BBS_BASE_URL must be an absolute http(s) URL (got {base_url!r})")

    requests_per_minute = r.integer("BBS_REQUESTS_PER_MINUTE", 60, minimum=1, maximum=SERVER_REQUESTS_PER_MINUTE_LIMIT)
    daily_limit = r.integer("BBS_DAILY_REQUEST_LIMIT", 1000, minimum=1)
    daily_budget = r.integer("BBS_DAILY_REQUEST_BUDGET", 900, minimum=1)
    if daily_budget > daily_limit:
        r.errors.append(
            f"BBS_DAILY_REQUEST_BUDGET ({daily_budget}) must not exceed BBS_DAILY_REQUEST_LIMIT ({daily_limit})"
        )

    timeout_seconds = r.number("BBS_TIMEOUT_SECONDS", 30.0, minimum=1.0, maximum=300.0)
    max_retries = r.integer("BBS_MAX_RETRIES", 3, minimum=0, maximum=10)
    page_size = r.integer("BBS_PAGE_SIZE", 100, minimum=1, maximum=100)
    backoff_base = r.number("BBS_BACKOFF_BASE_SECONDS", 2.0, minimum=0.0, maximum=60.0)
    max_backoff = r.number("BBS_MAX_BACKOFF_SECONDS", 120.0, minimum=1.0, maximum=3600.0)
    include_sport = r.boolean("BBS_INCLUDE_SPORT_PARAM", True)

    season = r.integer("NBA_SEASON", None, minimum=2000, maximum=2100, required=True)
    lookback_days = r.integer("NBA_LOOKBACK_DAYS", 7, minimum=1, maximum=60)

    app_env = r.string("APP_ENV", "local") or "local"
    log_level = (r.string("LOG_LEVEL", "INFO") or "INFO").upper()
    if log_level not in VALID_LOG_LEVELS:
        r.errors.append(f"LOG_LEVEL must be one of {', '.join(VALID_LOG_LEVELS)} (got {log_level!r})")

    timezone_name = r.string("APP_TIMEZONE", "America/Chicago") or "America/Chicago"
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        r.errors.append(
            f"APP_TIMEZONE {timezone_name!r} is not a known IANA timezone "
            "(on Windows, ensure the 'tzdata' package is installed)"
        )

    storage_mode = (r.string("STORAGE_MODE", "local") or "local").lower()
    if storage_mode not in SUPPORTED_STORAGE_MODES:
        r.errors.append(
            f"STORAGE_MODE={storage_mode!r} is not supported in Phase 1 "
            f"(supported: {', '.join(SUPPORTED_STORAGE_MODES)})"
        )

    retry_base_minutes = r.number("RETRY_BASE_MINUTES", 60.0, minimum=0.0, maximum=10080.0)
    retry_max_hours = r.number("RETRY_MAX_HOURS", 20.0, minimum=0.0, maximum=720.0)
    lock_stale_minutes = r.number("RUN_LOCK_STALE_MINUTES", 120.0, minimum=1.0, maximum=10080.0)
    excluded_raw = r.string("BOX_SCORE_EXCLUDED_SEASON_TYPES", "") or ""
    excluded_season_types = tuple(sorted({s.strip() for s in excluded_raw.split(",") if s.strip()}))

    if r.errors:
        raise ConfigurationError("Invalid configuration:\n  - " + "\n  - ".join(r.errors))

    return Settings(
        api_key=api_key,
        base_url=base_url,
        requests_per_minute=requests_per_minute,
        daily_request_limit=daily_limit,
        daily_request_budget=daily_budget,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        page_size=page_size,
        backoff_base_seconds=backoff_base,
        max_backoff_seconds=max_backoff,
        include_sport_param=include_sport,
        season=season,
        lookback_days=lookback_days,
        app_env=app_env,
        log_level=log_level,
        timezone_name=timezone_name,
        storage_mode=storage_mode,
        project_root=project_root,
        raw_dir=_resolve_path(project_root, r.string("LOCAL_DATA_DIR", "data/raw") or "data/raw"),
        normalized_dir=_resolve_path(
            project_root, r.string("NORMALIZED_DATA_DIR", "data/normalized") or "data/normalized"
        ),
        quarantine_dir=_resolve_path(project_root, r.string("QUARANTINE_DIR", "data/quarantine") or "data/quarantine"),
        metadata_db_path=_resolve_path(
            project_root,
            r.string("METADATA_DB_PATH", "data/metadata/ingestion.db") or "data/metadata/ingestion.db",
        ),
        log_dir=_resolve_path(project_root, r.string("LOG_DIR", "logs") or "logs"),
        retry_base_minutes=retry_base_minutes,
        retry_max_hours=retry_max_hours,
        run_lock_stale_minutes=lock_stale_minutes,
        excluded_season_types=excluded_season_types,
        aws_region=r.string("AWS_REGION"),
        s3_bucket_name=r.string("S3_BUCKET_NAME"),
    )
