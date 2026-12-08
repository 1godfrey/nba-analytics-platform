from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from unittest import mock

import pytest

from ingestion.src import storage as storage_module
from ingestion.src.exceptions import StorageError
from ingestion.src.storage import (
    LocalStorage,
    atomic_write_text,
    box_score_content_hash,
    normalized_content_hash,
)
from ingestion.tests.conftest import GAME_1, load_fixture

GAME_DATE = date(2026, 12, 5)
RUN_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def records(run_id: str = RUN_ID, extracted_at: str = "2026-12-06T11:00:00.000Z") -> list[dict]:
    return [
        {"game_id": GAME_1, "player_id": "p2", "points": 10, "ingestion_run_id": run_id, "extracted_at": extracted_at},
        {"game_id": GAME_1, "player_id": "p1", "points": 7, "ingestion_run_id": run_id, "extracted_at": extracted_at},
    ]


def test_raw_box_score_file_and_partitioned_path(local_storage: LocalStorage, tmp_path: Path) -> None:
    payload = load_fixture("box_score_valid.json")
    content_hash = box_score_content_hash(payload)
    stored = local_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    assert stored.created
    expected = f"data/raw/box_scores/season=2026/game_date=2026-12-05/game_id={GAME_1}/payload_{content_hash}.json"
    assert stored.location == expected
    assert local_storage.read_json(stored.location) == payload  # all source fields preserved
    assert local_storage.exists(stored.location)


def test_matches_page_path_and_no_overwrite(local_storage: LocalStorage) -> None:
    page = load_fixture("matches_page_2.json")
    stored = local_storage.write_matches_page(2026, date(2026, 12, 6), RUN_ID, 100, page)
    assert stored.location == (
        f"data/raw/matches/season=2026/extraction_date=2026-12-06/run_id={RUN_ID}/page_0100.json"
    )
    assert local_storage.read_json(stored.location) == page
    with pytest.raises(StorageError):
        local_storage.write_matches_page(2026, date(2026, 12, 6), RUN_ID, 100, page)


def test_normalized_jsonl_output(local_storage: LocalStorage) -> None:
    recs = records()
    norm_hash = normalized_content_hash(recs)
    stored = local_storage.write_normalized(2026, GAME_DATE, GAME_1, norm_hash, recs)
    assert stored.location.endswith(
        f"player_game_stats/season=2026/game_date=2026-12-05/game_id={GAME_1}/version_{norm_hash}.jsonl"
    )
    text = local_storage.path_for(stored.location).read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) == 2
    assert [json.loads(line)["player_id"] for line in lines] == ["p2", "p1"]
    assert local_storage.read_jsonl(stored.location) == recs


def test_deterministic_content_hash_ignores_order_and_volatile_meta() -> None:
    payload = load_fixture("box_score_valid.json")
    reordered = json.loads(json.dumps(payload))
    reordered["data"]["home"].reverse()
    reordered["meta"]["box_last_updated_at"] = "2030-01-01T00:00:00Z"
    reordered["meta"]["box_rows_revised"] = 9
    assert box_score_content_hash(payload) == box_score_content_hash(reordered)
    assert box_score_content_hash(payload) == box_score_content_hash(load_fixture("box_score_valid.json"))
    assert box_score_content_hash(["not", "a", "box"]) != box_score_content_hash(payload)


def test_changed_payload_changes_hash() -> None:
    assert box_score_content_hash(load_fixture("box_score_valid.json")) != box_score_content_hash(
        load_fixture("box_score_corrected.json")
    )


def test_duplicate_payload_not_rewritten(local_storage: LocalStorage) -> None:
    payload = load_fixture("box_score_valid.json")
    content_hash = box_score_content_hash(payload)
    first = local_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    path = local_storage.path_for(first.location)
    mtime = path.stat().st_mtime_ns
    second = local_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    assert second.location == first.location and not second.created
    assert path.stat().st_mtime_ns == mtime


def test_changed_payload_new_version_previous_unchanged(local_storage: LocalStorage) -> None:
    original = load_fixture("box_score_valid.json")
    corrected = load_fixture("box_score_corrected.json")
    first = local_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, box_score_content_hash(original), original)
    before = local_storage.path_for(first.location).read_bytes()
    second = local_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, box_score_content_hash(corrected), corrected)
    assert second.created and second.location != first.location
    assert local_storage.path_for(first.location).read_bytes() == before
    directory = local_storage.path_for(first.location).parent
    assert len(list(directory.glob("payload_*.json"))) == 2


def test_volatile_extraction_fields_do_not_create_new_normalized_version(local_storage: LocalStorage) -> None:
    first_records = records(run_id="run-1", extracted_at="2026-12-06T11:00:00.000Z")
    second_records = records(run_id="run-2", extracted_at="2026-12-07T11:00:00.000Z")
    h1, h2 = normalized_content_hash(first_records), normalized_content_hash(second_records)
    assert h1 == h2
    a = local_storage.write_normalized(2026, GAME_DATE, GAME_1, h1, first_records)
    b = local_storage.write_normalized(2026, GAME_DATE, GAME_1, h2, second_records)
    assert a.created and not b.created and a.location == b.location
    assert local_storage.read_jsonl(a.location)[0]["ingestion_run_id"] == "run-1"  # first version kept


def test_hash_mismatch_refused(local_storage: LocalStorage) -> None:
    payload = load_fixture("box_score_valid.json")
    with pytest.raises(StorageError):
        local_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, "0" * 64, payload)
    with pytest.raises(StorageError):
        local_storage.write_normalized(2026, GAME_DATE, GAME_1, "0" * 64, records())


def test_tampered_immutable_object_detected_not_overwritten(local_storage: LocalStorage) -> None:
    payload = load_fixture("box_score_valid.json")
    content_hash = box_score_content_hash(payload)
    stored = local_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    path = local_storage.path_for(stored.location)
    path.write_text(json.dumps({"tampered": True}), encoding="utf-8")
    with pytest.raises(StorageError, match="Integrity"):
        local_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, content_hash, payload)
    assert json.loads(path.read_text(encoding="utf-8")) == {"tampered": True}

    recs = records()
    norm_hash = normalized_content_hash(recs)
    norm = local_storage.write_normalized(2026, GAME_DATE, GAME_1, norm_hash, recs)
    local_storage.path_for(norm.location).write_text('{"x": 1}\n', encoding="utf-8")
    with pytest.raises(StorageError, match="Integrity"):
        local_storage.write_normalized(2026, GAME_DATE, GAME_1, norm_hash, recs)


def test_quarantine_files(local_storage: LocalStorage) -> None:
    payload = load_fixture("box_score_invalid_points.json")
    diagnostics = {"errors": [{"code": "home_points_mismatch"}]}
    stored = local_storage.write_quarantine(2026, GAME_DATE, GAME_1, RUN_ID, payload, diagnostics)
    directory = local_storage.path_for(stored.location)
    assert stored.location == f"data/quarantine/season=2026/game_date=2026-12-05/game_id={GAME_1}/run_id={RUN_ID}"
    assert json.loads((directory / "response.json").read_text(encoding="utf-8")) == payload
    assert json.loads((directory / "validation_errors.json").read_text(encoding="utf-8")) == diagnostics
    again = local_storage.write_quarantine(2026, GAME_DATE, GAME_1, RUN_ID, payload, diagnostics)
    assert again.location != stored.location  # never overwrites
    assert json.loads((directory / "response.json").read_text(encoding="utf-8")) == payload


def test_quarantine_with_unsafe_or_missing_identifiers(local_storage: LocalStorage) -> None:
    stored = local_storage.write_quarantine(2026, "garbage-date", "../../evil", RUN_ID, {"id": "../../evil"}, {})
    assert "game_date=unknown" in stored.location
    assert "game_id=unknown-" in stored.location
    assert ".." not in stored.location
    stored2 = local_storage.write_quarantine(2026, None, None, RUN_ID, {"x": 1}, {})
    assert "game_date=unknown" in stored2.location


def test_atomic_write_creates_and_replaces(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "file.json"
    atomic_write_text(target, "one")
    atomic_write_text(target, "two")
    assert target.read_text(encoding="utf-8") == "two"
    assert [p.name for p in target.parent.iterdir()] == ["file.json"]


def test_interrupted_write_leaves_no_partial_file(tmp_path: Path) -> None:
    target = tmp_path / "file.json"
    with mock.patch.object(storage_module.os, "replace", side_effect=OSError("disk full")), pytest.raises(OSError):
        atomic_write_text(target, "content")
    assert not target.exists()
    assert list(tmp_path.iterdir()) == []  # temp file cleaned up


def test_interrupted_write_preserves_existing_target(tmp_path: Path) -> None:
    target = tmp_path / "file.json"
    atomic_write_text(target, "original")
    with mock.patch.object(storage_module.os, "fsync", side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
        atomic_write_text(target, "new content")
    assert target.read_text(encoding="utf-8") == "original"


def test_orphaned_temp_files_reported(local_storage: LocalStorage) -> None:
    orphan_dir = local_storage.raw_dir / "box_scores"
    orphan_dir.mkdir(parents=True)
    orphan = orphan_dir / ".payload_x.json.abc.tmp"
    orphan.write_text("partial", encoding="utf-8")
    assert local_storage.find_orphaned_temp_files() == [orphan]


def test_location_outside_project_root(tmp_path: Path) -> None:
    other = tmp_path / "elsewhere"
    s = LocalStorage(other / "raw", other / "norm", other / "q", project_root=tmp_path / "project")
    payload = load_fixture("box_score_valid.json")
    stored = s.write_box_score_raw(2026, GAME_DATE, GAME_1, box_score_content_hash(payload), payload)
    assert Path(stored.location).is_absolute()
    assert s.exists(stored.location)


def test_no_aws_or_network_calls_in_local_storage(local_storage: LocalStorage) -> None:
    # AWS SDK imports are lazy (inside S3/Secrets Manager code paths only): local mode never loads them.
    src_dir = Path(storage_module.__file__).parent
    for module_file in src_dir.glob("*.py"):
        for line in module_file.read_text(encoding="utf-8").splitlines():
            assert not line.startswith(("import boto3", "import botocore", "from boto3", "from botocore")), (
                module_file.name
            )
    payload = load_fixture("box_score_valid.json")
    with mock.patch("socket.socket.connect", side_effect=AssertionError("network access attempted")):
        local_storage.write_box_score_raw(2026, GAME_DATE, GAME_1, box_score_content_hash(payload), payload)
        local_storage.write_normalized(2026, GAME_DATE, GAME_1, normalized_content_hash(records()), records())
        local_storage.write_quarantine(2026, GAME_DATE, GAME_1, RUN_ID, payload, {})
    loaded_src = [name for name in sys.modules if name.startswith("ingestion.src")]
    assert loaded_src  # sanity: modules under test are loaded
    assert not any(getattr(sys.modules[name], "boto3", None) for name in loaded_src)
