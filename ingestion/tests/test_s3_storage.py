"""S3Storage tests. AWS is emulated in-process by moto: no network, no real credentials.

The contract tests run the same scenarios against LocalStorage and S3Storage so both
backends return identical locations and enforce the same immutability rules.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from ingestion.src.exceptions import StorageError
from ingestion.src.storage import (
    LocalStorage,
    S3Storage,
    Storage,
    box_score_content_hash,
    create_storage,
    location_for_s3_key,
    normalized_content_hash,
    s3_key_for_location,
)
from ingestion.tests.conftest import GAME_1, load_fixture, make_settings

BUCKET = "nba-analytics-data-test-dev"
REGION = "us-east-2"
GAME_DATE = date(2026, 12, 5)
RUN_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
NOW = datetime(2026, 12, 8, 11, 0, 5, tzinfo=UTC)


def records() -> list[dict[str, Any]]:
    return [
        {"game_id": GAME_1, "player_id": "p2", "points": 10, "ingestion_run_id": RUN_ID, "extracted_at": "x"},
        {"game_id": GAME_1, "player_id": "p1", "points": 7, "ingestion_run_id": RUN_ID, "extracted_at": "x"},
    ]


@pytest.fixture
def aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake credentials so nothing can ever reach a real AWS account."""
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)


@pytest.fixture
def s3_client(aws_env: None) -> Iterator[Any]:
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        yield client


@pytest.fixture
def s3_storage(s3_client: Any) -> S3Storage:
    return S3Storage(BUCKET, s3_client, conflict_sleep=0)


@pytest.fixture(params=["local", "s3"])
def any_storage(request: pytest.FixtureRequest, tmp_path: Path) -> Storage:
    if request.param == "local":
        return LocalStorage(
            tmp_path / "data" / "raw", tmp_path / "data" / "normalized", tmp_path / "data" / "quarantine", tmp_path
        )
    return request.getfixturevalue("s3_storage")


def all_keys(client: Any) -> list[str]:
    return sorted(o["Key"] for o in client.list_objects_v2(Bucket=BUCKET).get("Contents", []))


# --------------------------------------------------------------------------- contract (both backends)


def test_box_score_location_identical_and_readable(any_storage: Storage) -> None:
    payload = load_fixture("box_score_valid.json")
    content_hash = box_score_content_hash(payload)
    stored = any_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    assert stored.created
    assert stored.location == (
        f"data/raw/box_scores/season=2026/game_date=2026-12-05/game_id={GAME_1}/payload_{content_hash}.json"
    )
    assert any_storage.exists(stored.location)
    assert any_storage.read_json(stored.location) == payload


def test_rewrite_same_content_is_skipped(any_storage: Storage) -> None:
    payload = load_fixture("box_score_valid.json")
    content_hash = box_score_content_hash(payload)
    first = any_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    second = any_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    assert (first.created, second.created) == (True, False)
    assert first.location == second.location


def test_hash_mismatch_refused_before_any_write(any_storage: Storage) -> None:
    payload = load_fixture("box_score_valid.json")
    with pytest.raises(StorageError, match="does not match"):
        any_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, "0" * 64, payload)
    with pytest.raises(StorageError, match="does not match"):
        any_storage.write_normalized(2026, GAME_DATE, GAME_1, "0" * 64, records())
    assert any_storage.list_locations("data/raw", ".json") == []


def test_normalized_round_trip_and_idempotent(any_storage: Storage) -> None:
    recs = records()
    norm_hash = normalized_content_hash(recs)
    stored = any_storage.write_normalized(2026, GAME_DATE, GAME_1, norm_hash, recs)
    assert stored.location == (
        f"data/normalized/player_game_stats/season=2026/game_date=2026-12-05/game_id={GAME_1}/version_{norm_hash}.jsonl"
    )
    assert normalized_content_hash(any_storage.read_jsonl(stored.location)) == norm_hash
    assert not any_storage.write_normalized(2026, GAME_DATE, GAME_1, norm_hash, recs).created


def test_matches_page_never_overwritten(any_storage: Storage) -> None:
    page = load_fixture("matches_page_2.json")
    stored = any_storage.write_matches_page(2026, date(2026, 12, 6), RUN_ID, 100, page)
    assert stored.location == f"data/raw/matches/season=2026/extraction_date=2026-12-06/run_id={RUN_ID}/page_0100.json"
    with pytest.raises(StorageError, match="overwrite"):
        any_storage.write_matches_page(2026, date(2026, 12, 6), RUN_ID, 100, {"changed": True})
    assert any_storage.read_json(stored.location) == page


def test_quarantine_twice_keeps_both(any_storage: Storage) -> None:
    first = any_storage.write_quarantine(2026, GAME_DATE, GAME_1, RUN_ID, {"a": 1}, {"errors": ["x"]})
    second = any_storage.write_quarantine(2026, GAME_DATE, GAME_1, RUN_ID, {"a": 2}, {"errors": ["y"]})
    assert first.location == f"data/quarantine/season=2026/game_date=2026-12-05/game_id={GAME_1}/run_id={RUN_ID}"
    assert second.location.startswith(first.location + "/item_")
    assert any_storage.exists_prefix(first.location) and any_storage.exists_prefix(second.location)
    assert any_storage.read_json(first.location + "/response.json") == {"a": 1}
    assert any_storage.read_json(second.location + "/validation_errors.json") == {"errors": ["y"]}


def test_manifest_written_once(any_storage: Storage) -> None:
    rows = [{"game_id": GAME_1, "normalized_key": "normalized/x.jsonl"}]
    stored = any_storage.write_manifest(2026, NOW, RUN_ID, rows)
    assert stored.location == "data/manifests/published_versions/season=2026/manifest_20261208T110005Z_aaaaaaaa.jsonl"
    assert any_storage.read_jsonl(stored.location) == rows
    with pytest.raises(StorageError, match="overwrite"):
        any_storage.write_manifest(2026, NOW, RUN_ID, rows)


def test_metadata_backup_written_once(any_storage: Storage, tmp_path: Path) -> None:
    source = tmp_path / "snapshot.db"
    source.write_bytes(b"SQLite format 3\x00 fake")
    stored = any_storage.write_metadata_backup(source, NOW, RUN_ID)
    assert stored.location == (
        "data/metadata_backups/ingestion_db/backup_date=2026-12-08/ingestion_20261208T110005Z_aaaaaaaa.db"
    )
    assert any_storage.exists(stored.location)
    with pytest.raises(StorageError, match="overwrite"):
        any_storage.write_metadata_backup(source, NOW, RUN_ID)


def test_list_locations_and_missing(any_storage: Storage) -> None:
    payload = load_fixture("box_score_valid.json")
    stored = any_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, box_score_content_hash(payload), payload)
    any_storage.write_matches_page(2026, date(2026, 12, 6), RUN_ID, 0, {"p": 0})
    assert any_storage.list_locations("data/raw/box_scores", ".json") == [stored.location]
    assert len(any_storage.list_locations("data/raw", ".json")) == 2
    assert any_storage.list_locations("data/normalized", ".jsonl") == []
    assert not any_storage.exists("data/raw/box_scores/missing.json")
    assert not any_storage.exists_prefix("data/quarantine/season=2026/nothing-here")
    assert any_storage.find_orphaned_temp_files() == []


# --------------------------------------------------------------------------- S3 specifics


def test_s3_keys_use_bucket_prefixes(s3_storage: S3Storage, s3_client: Any, tmp_path: Path) -> None:
    payload = load_fixture("box_score_valid.json")
    s3_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, box_score_content_hash(payload), payload)
    s3_storage.write_normalized(2026, GAME_DATE, GAME_1, normalized_content_hash(records()), records())
    s3_storage.write_quarantine(2026, GAME_DATE, GAME_1, RUN_ID, {}, {})
    s3_storage.write_manifest(2026, NOW, RUN_ID, [])
    db = tmp_path / "x.db"
    db.write_bytes(b"x")
    s3_storage.write_metadata_backup(db, NOW, RUN_ID)
    prefixes = {key.split("/", 1)[0] for key in all_keys(s3_client)}
    # Exactly the prefixes the EC2 runtime role may write; never a "data/" prefix in the bucket.
    assert prefixes == {"raw", "normalized", "quarantine", "manifests", "metadata_backups"}


def test_s3_object_metadata(s3_storage: S3Storage, s3_client: Any) -> None:
    recs = records()
    stored = s3_storage.write_normalized(2026, GAME_DATE, GAME_1, normalized_content_hash(recs), recs)
    head = s3_client.head_object(Bucket=BUCKET, Key=s3_key_for_location(stored.location), ChecksumMode="ENABLED")
    assert head["ContentType"] == "application/x-ndjson"
    assert head.get("ChecksumSHA256")


def test_s3_tampered_object_detected_and_not_overwritten(s3_storage: S3Storage, s3_client: Any) -> None:
    payload = load_fixture("box_score_valid.json")
    content_hash = box_score_content_hash(payload)
    stored = s3_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    key = s3_key_for_location(stored.location)
    s3_client.put_object(Bucket=BUCKET, Key=key, Body=b'{"tampered": true}')  # outside the adapter
    with pytest.raises(StorageError, match="Integrity check failed"):
        s3_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    assert json.loads(s3_client.get_object(Bucket=BUCKET, Key=key)["Body"].read()) == {"tampered": True}


def test_s3_concurrent_writer_of_same_content_is_not_an_error(s3_storage: S3Storage, s3_client: Any) -> None:
    """Another writer created the key between our check and our PUT: S3 returns 412, we verify and skip."""
    payload = load_fixture("box_score_valid.json")
    content_hash = box_score_content_hash(payload)
    other = S3Storage(BUCKET, s3_client)
    other.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    assert not s3_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload).created


class FakeClient:
    """Minimal S3 client double for error paths moto cannot produce."""

    def __init__(self, errors: dict[str, list[str]]) -> None:
        self.errors = errors
        self.calls: list[str] = []

    def _maybe_fail(self, op: str) -> None:
        self.calls.append(op)
        queue = self.errors.get(op) or []
        if queue:
            code = queue.pop(0)
            raise ClientError({"Error": {"Code": code, "Message": "fake"}}, op)

    def put_object(self, **_: Any) -> dict[str, Any]:
        self._maybe_fail("PutObject")
        return {}

    def head_object(self, **_: Any) -> dict[str, Any]:
        self._maybe_fail("HeadObject")
        return {}


def test_s3_exists_403_is_an_error_not_missing() -> None:
    storage = S3Storage(BUCKET, FakeClient({"HeadObject": ["403"]}))
    with pytest.raises(StorageError, match="HeadObject failed .* 403"):
        storage.exists("data/raw/box_scores/x.json")


def test_s3_exists_404_is_missing() -> None:
    assert not S3Storage(BUCKET, FakeClient({"HeadObject": ["404"]})).exists("data/raw/x.json")


def test_s3_conditional_conflict_is_retried() -> None:
    client = FakeClient({"PutObject": ["ConditionalRequestConflict", "ConditionalRequestConflict"]})
    storage = S3Storage(BUCKET, client, conflict_sleep=0)
    assert storage.write_manifest(2026, NOW, RUN_ID, []).created
    assert client.calls == ["PutObject"] * 3


def test_s3_access_denied_on_write_raises_without_retry() -> None:
    client = FakeClient({"PutObject": ["AccessDenied"]})
    with pytest.raises(StorageError, match="PutObject failed .* AccessDenied"):
        S3Storage(BUCKET, client).write_manifest(2026, NOW, RUN_ID, [])
    assert client.calls == ["PutObject"]


def test_s3_adapter_never_deletes(s3_storage: S3Storage, s3_client: Any, tmp_path: Path) -> None:
    calls: list[str] = []
    s3_client.meta.events.register("before-call.s3.*", lambda model, **_: calls.append(model.name))
    payload = load_fixture("box_score_valid.json")
    content_hash = box_score_content_hash(payload)
    s3_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    s3_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    s3_storage.write_quarantine(2026, GAME_DATE, GAME_1, RUN_ID, {}, {})
    s3_storage.write_quarantine(2026, GAME_DATE, GAME_1, RUN_ID, {}, {})
    s3_storage.list_locations("data/raw", ".json")
    assert calls and not [c for c in calls if "Delete" in c or "Copy" in c]


@pytest.mark.parametrize(
    "location",
    ["raw/x.json", "/data/raw/x.json", "data/../secrets/x", "data/", "C:\\data\\raw\\x.json", "data\\raw\\x.json"],
)
def test_s3_key_rejects_non_storage_locations(location: str) -> None:
    with pytest.raises(StorageError):
        s3_key_for_location(location)


def test_key_mapping_round_trip() -> None:
    assert s3_key_for_location("data/raw/box_scores/a.json") == "raw/box_scores/a.json"
    assert location_for_s3_key("raw/box_scores/a.json") == "data/raw/box_scores/a.json"


def test_create_storage_selects_backend(tmp_path: Path, s3_client: Any) -> None:
    assert isinstance(create_storage(make_settings(tmp_path)), LocalStorage)
    s3 = create_storage(make_settings(tmp_path, storage_mode="s3", s3_bucket_name=BUCKET), s3_client=s3_client)
    assert isinstance(s3, S3Storage) and s3.bucket == BUCKET
    with pytest.raises(StorageError, match="S3_BUCKET_NAME"):
        create_storage(make_settings(tmp_path, storage_mode="s3"))


def test_local_and_s3_produce_identical_locations(tmp_path: Path, s3_storage: S3Storage) -> None:
    """Metadata written in local mode stays valid after the data is copied to S3."""
    local = LocalStorage(
        tmp_path / "data" / "raw", tmp_path / "data" / "normalized", tmp_path / "data" / "quarantine", tmp_path
    )
    payload = load_fixture("box_score_valid.json")
    content_hash = box_score_content_hash(payload)
    writes: list[Callable[[Storage], Any]] = [
        lambda s: s.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload),
        lambda s: s.write_normalized(2026, GAME_DATE, GAME_1, normalized_content_hash(records()), records()),
        lambda s: s.write_quarantine(2026, GAME_DATE, GAME_1, RUN_ID, {}, {}),
        lambda s: s.write_manifest(2026, NOW, RUN_ID, []),
    ]
    for write in writes:
        assert write(local).location == write(s3_storage).location


def test_create_s3_client_configuration(aws_env: None) -> None:
    from ingestion.src.storage import create_s3_client

    client = create_s3_client(REGION)  # no request is made by constructing a client
    assert client.meta.region_name == REGION
    assert client.meta.config.retries["mode"] == "standard"
    assert client.meta.config.retries["total_max_attempts"] == 5


def test_s3_network_error_becomes_storage_error() -> None:
    from botocore.exceptions import EndpointConnectionError

    class Unreachable:
        def head_object(self, **_: Any) -> None:
            raise EndpointConnectionError(endpoint_url="https://s3.invalid")

    with pytest.raises(StorageError, match="HeadObject failed .* EndpointConnectionError"):
        S3Storage(BUCKET, Unreachable()).exists("data/raw/x.json")
