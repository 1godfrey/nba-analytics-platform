from __future__ import annotations

import json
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


# --------------------------------------------------------------------------- S3 mode and Secrets Manager


class FakeSecrets:
    """Secrets Manager double: records calls, returns a value or raises an AWS-style error."""

    def __init__(self, value: str | None = None, error_code: str | None = None) -> None:
        self.value = value
        self.error_code = error_code
        self.calls: list[str] = []

    def get_secret_value(self, SecretId: str) -> dict[str, str]:  # noqa: N803 - boto3 signature
        self.calls.append(SecretId)
        if self.error_code:
            from botocore.exceptions import ClientError

            raise ClientError({"Error": {"Code": self.error_code, "Message": f"leak? {SECRET}"}}, "GetSecretValue")
        return {"SecretString": self.value or ""}


def secret_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = base_env(tmp_path, BBS_SECRET_ID="nba-analytics-platform/dev/bbs-api", AWS_REGION="us-east-2")
    del env["BBS_API_KEY"]
    env.update(extra)
    return env


def test_s3_mode_requires_bucket_and_region(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        load_settings(base_env(tmp_path, STORAGE_MODE="s3"), env_file=False)
    assert "S3_BUCKET_NAME is required" in str(excinfo.value)
    assert "AWS_REGION is required" in str(excinfo.value)


def test_s3_mode_valid(tmp_path: Path) -> None:
    s = load_settings(
        base_env(tmp_path, STORAGE_MODE="S3", S3_BUCKET_NAME="nba-analytics-data-1-dev", AWS_REGION="us-east-2"),
        env_file=False,
    )
    assert (s.storage_mode, s.s3_bucket_name, s.aws_region) == ("s3", "nba-analytics-data-1-dev", "us-east-2")
    assert s.metadata_backup_enabled is True  # default on in S3 mode
    assert s.write_manifest is True


def test_local_mode_defaults_for_artifacts(tmp_path: Path) -> None:
    s = load_settings(base_env(tmp_path), env_file=False)
    assert s.metadata_backup_enabled is False
    assert s.manifest_dir == tmp_path / "data" / "manifests"
    assert s.metadata_backup_dir == tmp_path / "data" / "metadata_backups"
    assert s.api_key_source == "env"


@pytest.mark.parametrize(
    ("name", "value"), [("S3_BUCKET_NAME", "Bad_Bucket"), ("S3_BUCKET_NAME", "ab"), ("AWS_REGION", "ohio")]
)
def test_invalid_bucket_or_region(tmp_path: Path, name: str, value: str) -> None:
    with pytest.raises(ConfigurationError, match=name):
        load_settings(base_env(tmp_path, **{name: value}), env_file=False)


def test_api_key_from_secret_json(tmp_path: Path) -> None:
    client = FakeSecrets(json.dumps({"BBS_API_KEY": SECRET}))
    s = load_settings(secret_env(tmp_path), env_file=False, secrets_client=client)
    assert s.api_key == SECRET and s.api_key_source == "secrets_manager"
    assert client.calls == ["nba-analytics-platform/dev/bbs-api"]
    assert SECRET not in repr(s)


def test_api_key_from_plain_secret_string(tmp_path: Path) -> None:
    s = load_settings(secret_env(tmp_path), env_file=False, secrets_client=FakeSecrets(f"  {SECRET}\n"))
    assert s.api_key == SECRET


def test_env_api_key_wins_and_secret_not_read(tmp_path: Path) -> None:
    client = FakeSecrets(json.dumps({"BBS_API_KEY": "other"}))
    env = secret_env(tmp_path, BBS_API_KEY=SECRET)
    s = load_settings(env, env_file=False, secrets_client=client)
    assert s.api_key == SECRET and s.api_key_source == "env" and client.calls == []


def test_report_mode_never_reads_secret(tmp_path: Path) -> None:
    client = FakeSecrets(json.dumps({"BBS_API_KEY": SECRET}))
    s = load_settings(secret_env(tmp_path), env_file=False, require_api_key=False, secrets_client=client)
    assert s.api_key == "" and s.api_key_source == "none" and client.calls == []


def test_secret_not_read_when_other_config_invalid(tmp_path: Path) -> None:
    client = FakeSecrets(json.dumps({"BBS_API_KEY": SECRET}))
    with pytest.raises(ConfigurationError, match="LOG_LEVEL"):
        load_settings(secret_env(tmp_path, LOG_LEVEL="LOUD"), env_file=False, secrets_client=client)
    assert client.calls == []


@pytest.mark.parametrize(
    ("client", "fragment"),
    [
        (FakeSecrets(error_code="AccessDeniedException"), "AccessDeniedException"),
        (FakeSecrets(error_code="ResourceNotFoundException"), "ResourceNotFoundException"),
        (FakeSecrets(""), "has no string value"),
        (FakeSecrets(json.dumps({"OTHER": SECRET})), "no non-empty BBS_API_KEY"),
        (FakeSecrets("{" + SECRET), "not valid JSON"),
    ],
)
def test_secret_errors_never_include_value(tmp_path: Path, client: FakeSecrets, fragment: str) -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        load_settings(secret_env(tmp_path), env_file=False, secrets_client=client)
    assert fragment in str(excinfo.value)
    assert SECRET not in str(excinfo.value)
    assert excinfo.value.__cause__ is None and excinfo.value.__context__ is None


def test_secret_region_from_arn(tmp_path: Path) -> None:
    arn = "arn:aws:secretsmanager:us-east-2:123456789012:secret:nba-analytics-platform/dev/bbs-api-AbCdEf"
    env = secret_env(tmp_path, BBS_SECRET_ID=arn)
    del env["AWS_REGION"]
    s = load_settings(env, env_file=False, secrets_client=FakeSecrets(SECRET))
    assert s.api_key == SECRET


def test_secret_name_without_region_is_error(tmp_path: Path) -> None:
    env = secret_env(tmp_path)
    del env["AWS_REGION"]
    with pytest.raises(ConfigurationError, match="AWS_REGION is required for BBS_SECRET_ID"):
        load_settings(env, env_file=False, secrets_client=FakeSecrets(SECRET))


def test_missing_key_and_secret_id_mentions_both(tmp_path: Path) -> None:
    env = base_env(tmp_path)
    del env["BBS_API_KEY"]
    with pytest.raises(ConfigurationError, match="BBS_SECRET_ID"):
        load_settings(env, env_file=False)
