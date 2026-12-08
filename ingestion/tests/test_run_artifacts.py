"""Run artifacts (published-versions manifest, metadata backup) and an end-to-end run on S3 (moto)."""

from __future__ import annotations

import io
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import boto3
import pytest
import responses
from moto import mock_aws

from ingestion.src import report
from ingestion.src.api_client import BBSApiClient, PersistentRequestBudget
from ingestion.src.config import Settings
from ingestion.src.exceptions import StorageError
from ingestion.src.main import EXIT_PARTIAL, EXIT_SUCCESS, IngestionRunner, RunOptions
from ingestion.src.metadata import SQLiteMetadataStore
from ingestion.src.models import Mode, RunStatus
from ingestion.src.storage import LocalStorage, S3Storage, Storage, s3_key_for_location
from ingestion.tests.conftest import GAME_1, GAME_2, GAME_3, GAME_4, GAME_5, register_box, register_matches

BUCKET = "nba-analytics-data-test-dev"
REGION = "us-east-2"
MANIFEST_FIELDS = {
    "game_id",
    "season",
    "season_type",
    "game_date",
    "content_hash",
    "normalized_hash",
    "normalized_key",
    "raw_key",
    "published_at",
    "publication_revision",
    "player_count",
    "schema_version",
    "manifest_generated_at",
    "ingestion_run_id",
}


def register_boxes(rsps: responses.RequestsMock) -> None:
    register_box(rsps, GAME_1, "box_score_valid.json")
    register_box(rsps, GAME_2, "box_score_unavailable.json")
    register_box(rsps, GAME_3, "box_score_invalid_points.json")
    register_box(rsps, GAME_4, "box_score_valid.json")
    register_box(rsps, GAME_5, "box_score_zero_minutes.json")


def runner_with(
    settings: Settings, storage: Storage, clock: Any, make_client: Callable[..., BBSApiClient]
) -> IngestionRunner:
    metadata = SQLiteMetadataStore(settings.metadata_db_path)
    metadata.initialize()
    client = make_client(settings, PersistentRequestBudget(metadata, settings.daily_request_budget, clock))
    return IngestionRunner(settings, client=client, storage=storage, metadata=metadata, clock=clock)


def local_storage_for(settings: Settings) -> LocalStorage:
    return LocalStorage(settings.raw_dir, settings.normalized_dir, settings.quarantine_dir, settings.project_root)


def backfill(runner: IngestionRunner, **kwargs: Any):
    return runner.run(RunOptions(mode=Mode.BACKFILL, season=2026, **kwargs))


# --------------------------------------------------------------------------- manifest (local)


def test_manifest_lists_published_versions(
    settings: Settings, clock: Any, make_client: Callable[..., BBSApiClient], mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_boxes(mocked_api)
    storage = local_storage_for(settings)
    runner = runner_with(settings, storage, clock, make_client)
    summary = backfill(runner)

    assert summary.manifest_location is not None
    assert summary.manifest_location.startswith("data/manifests/published_versions/season=2026/manifest_")
    rows = storage.read_jsonl(summary.manifest_location)
    published = {g.game_id for g in runner.metadata.list_games(2026) if g.has_published_version}
    assert {r["game_id"] for r in rows} == published and len(rows) == 3
    for row in rows:
        assert set(row) == MANIFEST_FIELDS
        game = runner.metadata.get_game(row["game_id"])
        assert row["normalized_key"] == s3_key_for_location(game.normalized_file_path)
        assert row["normalized_key"].startswith("normalized/player_game_stats/")
        assert row["raw_key"].startswith("raw/box_scores/")
        assert row["content_hash"] == game.latest_content_hash
        assert row["publication_revision"] == 1
        assert row["ingestion_run_id"] == summary.run_id
        assert row["schema_version"] == "1"
    assert f"Manifest: {summary.manifest_location}" in summary.format()


def test_dry_run_writes_no_manifest(
    settings: Settings, clock: Any, make_client: Callable[..., BBSApiClient], mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    summary = backfill(runner_with(settings, local_storage_for(settings), clock, make_client), dry_run=True)
    assert summary.manifest_location is None
    assert not (settings.project_root / "data" / "manifests").exists()


def test_manifest_disabled(
    settings: Settings, clock: Any, make_client: Callable[..., BBSApiClient], mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_boxes(mocked_api)
    s = replace(settings, write_manifest=False)
    assert backfill(runner_with(s, local_storage_for(s), clock, make_client)).manifest_location is None


class FailingManifestStorage(LocalStorage):
    def write_manifest(self, *args: Any, **kwargs: Any):
        raise StorageError("simulated manifest failure")


def test_manifest_failure_marks_success_partial_and_is_reported(
    settings: Settings, clock: Any, make_client: Callable[..., BBSApiClient], mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    for game in (GAME_1, GAME_2, GAME_3, GAME_4, GAME_5):
        register_box(mocked_api, game, "box_score_valid.json")
    storage = FailingManifestStorage(
        settings.raw_dir, settings.normalized_dir, settings.quarantine_dir, settings.project_root
    )
    runner = runner_with(settings, storage, clock, make_client)
    summary = backfill(runner)
    assert summary.status is RunStatus.PARTIAL and summary.exit_code == EXIT_PARTIAL
    assert any("Manifest was not written" in n for n in summary.notes)
    assert runner.metadata.get_run(summary.run_id)["status"] == "PARTIAL"  # recorded, not just printed


# --------------------------------------------------------------------------- metadata backup (local)


def test_metadata_backup_is_consistent_sqlite_copy(
    settings: Settings, clock: Any, make_client: Callable[..., BBSApiClient], mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_boxes(mocked_api)
    s = replace(settings, metadata_backup_enabled=True)
    storage = local_storage_for(s)
    summary = backfill(runner_with(s, storage, clock, make_client))
    assert summary.metadata_backup_location is not None
    path = storage.path_for(summary.metadata_backup_location)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        run = conn.execute("SELECT status FROM ingestion_runs WHERE run_id = ?", (summary.run_id,)).fetchone()
        assert run == ("PARTIAL",)  # finish_run is recorded before the backup is taken
        assert conn.execute("SELECT COUNT(*) FROM games").fetchone()[0] == 5
    finally:
        conn.close()


def test_backup_disabled_by_default_locally(
    settings: Settings, clock: Any, make_client: Callable[..., BBSApiClient], mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_boxes(mocked_api)
    assert (
        backfill(runner_with(settings, local_storage_for(settings), clock, make_client)).metadata_backup_location
        is None
    )


def test_backup_to_refuses_existing_destination(store: SQLiteMetadataStore, tmp_path: Path) -> None:
    target = tmp_path / "b.db"
    store.backup_to(target)
    with pytest.raises(Exception, match="already exists"):
        store.backup_to(target)


# --------------------------------------------------------------------------- end to end on S3 (moto)


@pytest.fixture
def s3(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        yield client


def test_backfill_on_s3_end_to_end_and_integrity_report(
    s3: Any,  # first: moto must be active before the BBS API mock so it does not shadow it
    settings: Settings,
    clock: Any,
    make_client: Callable[..., BBSApiClient],
    mocked_api: responses.RequestsMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_matches(mocked_api)
    register_boxes(mocked_api)
    s = replace(settings, storage_mode="s3", s3_bucket_name=BUCKET, aws_region=REGION, metadata_backup_enabled=True)
    storage = S3Storage(BUCKET, s3)
    runner = runner_with(s, storage, clock, make_client)
    summary = backfill(runner)
    assert summary.exit_code == EXIT_PARTIAL  # one invalid game, as in the local backfill test

    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET)["Contents"]]
    assert not any(k.startswith("data/") for k in keys)
    assert len([k for k in keys if k.startswith("raw/box_scores/")]) == 5
    assert len([k for k in keys if k.startswith("normalized/")]) == 3
    assert len([k for k in keys if k.startswith("manifests/published_versions/")]) == 1
    assert len([k for k in keys if k.startswith("metadata_backups/ingestion_db/")]) == 1
    assert not (s.project_root / "data" / "raw").exists()  # nothing written locally except SQLite

    # Second run: nothing new is written to content-addressed keys; a new manifest is added.
    second = backfill(runner, force_refresh=True)
    assert second.games_succeeded == 0
    keys_after = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET)["Contents"]]
    assert len([k for k in keys_after if k.startswith("normalized/")]) == 3
    assert len([k for k in keys_after if k.startswith("manifests/")]) == 2

    # The integrity report reads the same S3 storage.
    config = report.ReportConfig(
        db_path=s.metadata_db_path,
        project_root=s.project_root,
        raw_dir=s.raw_dir,
        normalized_dir=s.normalized_dir,
        quarantine_dir=s.quarantine_dir,
        storage_mode="s3",
        s3_bucket_name=BUCKET,
        aws_region=REGION,
    )
    monkeypatch.setattr(report, "create_s3_client", lambda region: s3)
    out = io.StringIO()
    code = report.main(["--integrity"], out, config=config)
    text = out.getvalue()
    assert code == 0, text
    assert "Missing referenced files: 0" in text
    assert "Files in storage" in text
    assert "Normalized versions: 3" in text
    assert "Unexpected unreferenced normalized files: 0" in text


def test_s3_run_exit_success_when_all_valid(
    s3: Any,  # first: moto must be active before the BBS API mock so it does not shadow it
    settings: Settings,
    clock: Any,
    make_client: Callable[..., BBSApiClient],
    mocked_api: responses.RequestsMock,
) -> None:
    register_matches(mocked_api)
    for game in (GAME_1, GAME_2, GAME_3, GAME_4, GAME_5):
        register_box(mocked_api, game, "box_score_valid.json")
    s = replace(settings, storage_mode="s3", s3_bucket_name=BUCKET, aws_region=REGION)
    summary = backfill(runner_with(s, S3Storage(BUCKET, s3), clock, make_client))
    assert summary.exit_code == EXIT_SUCCESS and summary.manifest_location
