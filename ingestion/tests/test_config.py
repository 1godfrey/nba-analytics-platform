from __future__ import annotations

from pathlib import Path

import pytest

from ingestion.src.config import load_settings
from ingestion.src.exceptions import ConfigurationError

SECRET = "super-secret-config-key-123"


def base_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {"BBS_API_KEY": SECRET, "NBA_SEASON": "2026", "PROJECT_ROOT": str(tmp_path)}
    env.update(extra)
    return env


def test_defaults_and_path_resolution(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path), env_file=False)
    assert settings.base_url == "https://api.bigballsdata.com"
    assert settings.requests_per_minute == 60
    assert settings.daily_request_budget == 900
    assert settings.max_retries == 3
    assert settings.page_size == 100
    assert settings.timezone.key == "America/Chicago"
    assert settings.raw_dir == tmp_path / "data" / "raw"
    assert settings.normalized_dir == tmp_path / "data" / "normalized"
    assert settings.metadata_db_path == tmp_path / "data" / "metadata" / "ingestion.db"
    assert settings.log_dir == tmp_path / "logs"
    assert settings.s3_bucket_name is None


def test_api_key_not_in_repr(tmp_path: Path) -> None:
    settings = load_settings(base_env(tmp_path), env_file=False)
    assert SECRET not in repr(settings)


def test_missing_api_key_is_clear_error(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    del env["BBS_API_KEY"]
    with pytest.raises(ConfigurationError, match="BBS_API_KEY is required"):
        load_settings(env, env_file=False)


def test_missing_season_is_error(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    del env["NBA_SEASON"]
    with pytest.raises(ConfigurationError, match="NBA_SEASON is required"):
        load_settings(env, env_file=False)


def test_multiple_invalid_values_reported_together_without_secret(tmp_path: Path) -> None:
    env = base_env(
        tmp_path,
        BBS_REQUESTS_PER_MINUTE="500",
        BBS_PAGE_SIZE="abc",
        LOG_LEVEL="LOUD",
        APP_TIMEZONE="Mars/Olympus",
        STORAGE_MODE="s3",
        BBS_BASE_URL="ftp://nope",
        BBS_INCLUDE_SPORT_PARAM="maybe",
        BBS_TIMEOUT_SECONDS="fast",
    )
    with pytest.raises(ConfigurationError) as excinfo:
        load_settings(env, env_file=False)
    message = str(excinfo.value)
    for fragment in (
        "BBS_REQUESTS_PER_MINUTE",
        "BBS_PAGE_SIZE",
        "LOG_LEVEL",
        "APP_TIMEZONE",
        "STORAGE_MODE",
        "BBS_BASE_URL",
        "BBS_INCLUDE_SPORT_PARAM",
        "BBS_TIMEOUT_SECONDS",
    ):
        assert fragment in message
    assert SECRET not in message


def test_budget_cannot_exceed_daily_limit(tmp_path: Path) -> None:
    env = base_env(tmp_path, BBS_DAILY_REQUEST_LIMIT="100", BBS_DAILY_REQUEST_BUDGET="200")
    with pytest.raises(ConfigurationError, match="must not exceed"):
        load_settings(env, env_file=False)


def test_env_file_loaded_but_environment_takes_precedence(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("BBS_API_KEY=from-file-key\nNBA_SEASON=2025\nNBA_LOOKBACK_DAYS=3\n", encoding="utf-8")
    settings = load_settings({"PROJECT_ROOT": str(tmp_path), "NBA_SEASON": "2026"}, env_file=True)
    assert settings.api_key == "from-file-key"
    assert settings.season == 2026  # environment wins
    assert settings.lookback_days == 3  # from file


def test_explicit_env_file_must_exist(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="does not exist"):
        load_settings(base_env(tmp_path), env_file=tmp_path / "missing.env")


def test_boolean_and_absolute_paths(tmp_path: Path) -> None:
    absolute = tmp_path / "elsewhere"
    settings = load_settings(
        base_env(tmp_path, BBS_INCLUDE_SPORT_PARAM="false", LOCAL_DATA_DIR=str(absolute)), env_file=False
    )
    assert settings.include_sport_param is False
    assert settings.raw_dir == absolute


def test_out_of_range_lower_bound(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="BBS_MAX_RETRIES must be >= 0"):
        load_settings(base_env(tmp_path, BBS_MAX_RETRIES="-1"), env_file=False)


def test_api_key_optional_for_read_only_tools(tmp_path: Path) -> None:
    env = {"NBA_SEASON": "2026", "PROJECT_ROOT": str(tmp_path), "BOX_SCORE_EXCLUDED_SEASON_TYPES": "Pre Season"}
    with pytest.raises(ConfigurationError):
        load_settings(env, env_file=False)
    settings = load_settings(env, env_file=False, require_api_key=False)
    assert settings.api_key == "" and settings.excluded_season_types == ("Pre Season",)
    # A key present in the environment is not even read in this mode.
    keyed = load_settings({**env, "BBS_API_KEY": "should-not-be-loaded"}, env_file=False, require_api_key=False)
    assert keyed.api_key == ""


def test_excluded_season_types_parsing(tmp_path: Path) -> None:
    assert load_settings(base_env(tmp_path), env_file=False).excluded_season_types == ()
    settings = load_settings(
        base_env(tmp_path, BOX_SCORE_EXCLUDED_SEASON_TYPES=" Pre Season , ,All-Star "), env_file=False
    )
    assert settings.excluded_season_types == ("All-Star", "Pre Season")
