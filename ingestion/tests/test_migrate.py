"""Migration of local data to S3 (moto: no network, no real AWS)."""

from __future__ import annotations

import io
import json
import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import boto3
import pytest
import responses
from moto import mock_aws

from ingestion.src import migrate as migrate_module
from ingestion.src.api_client import BBSApiClient, PersistentRequestBudget
from ingestion.src.config import Settings
from ingestion.src.main import IngestionRunner, RunOptions
from ingestion.src.metadata import SQLiteMetadataStore
from ingestion.src.models import Mode
from ingestion.src.report import ReportConfig
from ingestion.src.storage import LocalStorage, S3Storage, s3_key_for_location
from ingestion.tests.conftest import GAME_1, GAME_2, GAME_3, GAME_4, GAME_5, register_box, register_matches

BUCKET = "nba-analytics-data-test-dev"
REGION = "us-east-2"
MOTO_ACCOUNT = "123456789012"
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        s = boto3.Session(region_name=REGION)
        s.client("s3").create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        yield s


@pytest.fixture
def local_data(
    session: Any,  # moto first, so it does not shadow the BBS API mock
    settings: Settings,
    clock: Any,
    make_client: Callable[..., BBSApiClient],
    mocked_api: responses.RequestsMock,
) -> ReportConfig:
    """A completed local backfill: raw, normalized, quarantine files and SQLite metadata."""
    register_matches(mocked_api)
    register_box(mocked_api, GAME_1, "box_score_valid.json")
    register_box(mocked_api, GAME_2, "box_score_unavailable.json")
    register_box(mocked_api, GAME_3, "box_score_invalid_points.json")
    register_box(mocked_api, GAME_4, "box_score_valid.json")
    register_box(mocked_api, GAME_5, "box_score_zero_minutes.json")
    metadata = SQLiteMetadataStore(settings.metadata_db_path)
    metadata.initialize()
    client = make_client(settings, PersistentRequestBudget(metadata, settings.daily_request_budget, clock))
    storage = LocalStorage(settings.raw_dir, settings.normalized_dir, settings.quarantine_dir, settings.project_root)
    IngestionRunner(settings, client=client, storage=storage, metadata=metadata, clock=clock).run(
        RunOptions(mode=Mode.BACKFILL, season=2026)
    )
    return ReportConfig(
        db_path=settings.metadata_db_path,
        project_root=settings.project_root,
        raw_dir=settings.raw_dir,
        normalized_dir=settings.normalized_dir,
        quarantine_dir=settings.quarantine_dir,
    )


def run_migrate(session: Any, config: ReportConfig, *, execute: bool, account: str = MOTO_ACCOUNT):
    out = io.StringIO()
    result = migrate_module.migrate(
        session=session,
        bucket=BUCKET,
        expected_account_id=account,
        config=config,
        execute=execute,
        out=out,
        workers=2,
        now=NOW,
    )
    return result, out.getvalue()


def local_files(config: ReportConfig) -> list[Path]:
    return sorted(
        p for d in (config.raw_dir, config.normalized_dir, config.quarantine_dir) for p in d.rglob("*") if p.is_file()
    )


def snapshot(config: ReportConfig) -> dict[str, bytes]:
    files = {str(p): p.read_bytes() for p in local_files(config)}
    files["db"] = config.db_path.read_bytes()
    return files


def keys(session: Any) -> list[str]:
    response = session.client("s3").list_objects_v2(Bucket=BUCKET)
    return sorted(o["Key"] for o in response.get("Contents", []))


def test_dry_run_uploads_nothing(session: Any, local_data: ReportConfig) -> None:
    before = snapshot(local_data)
    result, text = run_migrate(session, local_data, execute=False)
    assert result.ok and not result.executed
    assert result.files == len(local_files(local_data)) and result.to_upload == result.files
    assert set(result.per_prefix) == {"raw", "normalized", "quarantine"}
    assert "DRY RUN" in text and "would upload s3://" in text
    assert keys(session) == []
    assert snapshot(local_data) == before


def test_execute_uploads_verifies_and_preserves_bytes(session: Any, local_data: ReportConfig) -> None:
    before = snapshot(local_data)
    result, text = run_migrate(session, local_data, execute=True)
    assert result.ok, text
    assert result.uploaded == result.files and result.verified == result.files
    s3 = session.client("s3")
    local = LocalStorage(
        local_data.raw_dir, local_data.normalized_dir, local_data.quarantine_dir, local_data.project_root
    )
    for path in local_files(local_data):
        key = s3_key_for_location(local.location_for(path))
        assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == path.read_bytes()
    assert snapshot(local_data) == before  # nothing local modified

    # Metadata locations recorded locally resolve in S3 through S3Storage unchanged.
    store = SQLiteMetadataStore(local_data.db_path, read_only=True)
    storage = S3Storage(BUCKET, s3)
    for role, locations in store.referenced_locations().items():
        for loc in locations:
            assert storage.exists_prefix(loc) if role == "quarantine" else storage.exists(loc), loc

    # Backup is a valid database; manifest lists the published games.
    backup = s3.get_object(Bucket=BUCKET, Key=result.backup_key)["Body"].read()
    path = local_data.project_root / "restored.db"
    path.write_bytes(backup)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM games").fetchone()[0] == 5
    finally:
        conn.close()
    manifest = [json.loads(line) for line in s3.get_object(Bucket=BUCKET, Key=result.manifest_key)["Body"].iter_lines()]
    assert len(manifest) == result.manifest_rows == 3


def test_second_execute_is_idempotent(session: Any, local_data: ReportConfig) -> None:
    run_migrate(session, local_data, execute=True)
    count = len(keys(session))
    result, _ = run_migrate(session, local_data, execute=True)
    assert result.ok and result.uploaded == 0 and result.identical_existing == result.files
    assert len(keys(session)) == count + 2  # only a new backup and a new manifest


def test_conflicting_object_is_reported_never_overwritten(session: Any, local_data: ReportConfig) -> None:
    local = LocalStorage(
        local_data.raw_dir, local_data.normalized_dir, local_data.quarantine_dir, local_data.project_root
    )
    victim = next(p for p in local_files(local_data) if p.suffix == ".jsonl")
    key = s3_key_for_location(local.location_for(victim))
    s3 = session.client("s3")
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"different bytes")
    result, text = run_migrate(session, local_data, execute=True)
    assert not result.ok and result.conflicts == [key]
    assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == b"different bytes"
    assert result.backup_key is None and result.manifest_key is None
    assert "Migration FAILED" in text


def test_wrong_account_refused_before_any_s3_call(session: Any, local_data: ReportConfig) -> None:
    with pytest.raises(migrate_module.MigrationRefused, match="account mismatch"):
        run_migrate(session, local_data, execute=True, account="111111111111")
    assert keys(session) == []


def test_missing_referenced_file_refused(session: Any, local_data: ReportConfig) -> None:
    next(p for p in local_files(local_data) if p.suffix == ".jsonl").unlink()
    with pytest.raises(migrate_module.MigrationRefused, match="missing locally"):
        run_migrate(session, local_data, execute=True)
    assert keys(session) == []


def test_active_run_lock_refused(session: Any, local_data: ReportConfig) -> None:
    store = SQLiteMetadataStore(local_data.db_path)
    store.acquire_run_lock("busy-run", NOW, timedelta(hours=1))
    with pytest.raises(migrate_module.MigrationRefused, match="holds the lock"):
        run_migrate(session, local_data, execute=False)


def test_temp_files_refused(session: Any, local_data: ReportConfig) -> None:
    (local_data.raw_dir / ".x.json.abc.tmp").write_text("partial", encoding="utf-8")
    with pytest.raises(migrate_module.MigrationRefused, match="temp files"):
        run_migrate(session, local_data, execute=False)


def test_cli_dry_run_and_report_file(session: Any, local_data: ReportConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(migrate_module, "load_report_config", lambda: local_data)
    report_file = local_data.project_root / "migration.json"
    out = io.StringIO()
    argv = ["--bucket", BUCKET, "--expected-account-id", MOTO_ACCOUNT, "--report-file", str(report_file)]
    assert migrate_module.main(argv, out, session=session) == migrate_module.EXIT_OK
    data = json.loads(report_file.read_text(encoding="utf-8"))
    assert data["executed"] is False and data["ok"] is True
    out = io.StringIO()
    argv = ["--bucket", BUCKET, "--expected-account-id", "111111111111"]
    assert migrate_module.main(argv, out, session=session) == migrate_module.EXIT_REFUSED
    assert "REFUSED" in out.getvalue()
