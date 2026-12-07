from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ingestion.src.exceptions import BudgetExhaustedError, ConcurrentRunError, MetadataError
from ingestion.src.metadata import PublishedVersion, SQLiteMetadataStore, compute_next_retry
from ingestion.src.models import AttemptOutcome, GameStatus, RunStatus
from ingestion.tests.conftest import GAME_1, GAME_2, source_match

NOW = datetime(2026, 12, 6, 11, 0, tzinfo=UTC)
RUN = "run-1"


def version(content_hash: str = "h1", path_suffix: str = "1") -> PublishedVersion:
    return PublishedVersion(
        content_hash=content_hash,
        normalized_hash=f"n{content_hash}",
        raw_file_path=f"raw/{path_suffix}.json",
        normalized_file_path=f"norm/{path_suffix}.jsonl",
        player_count=16,
        source_first_written_at=NOW - timedelta(hours=6),
        source_last_updated_at=NOW - timedelta(hours=5),
    )


def discovered(store: SQLiteMetadataStore) -> None:
    store.upsert_discovered_games([source_match(GAME_1), source_match(GAME_2)], NOW)


def test_initialization_creates_tables(store: SQLiteMetadataStore) -> None:
    conn = sqlite3.connect(store.db_path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert {"games", "game_versions", "game_attempts", "ingestion_runs", "api_usage", "run_lock"} <= tables
    store.initialize()  # idempotent


def test_discovery_upsert(store: SQLiteMetadataStore) -> None:
    stats = store.upsert_discovered_games([source_match(GAME_1)], NOW)
    assert (stats.inserted, stats.updated) == (1, 0)
    game = store.get_game(GAME_1)
    assert game is not None
    assert game.status is GameStatus.PENDING
    assert (game.expected_home_points, game.expected_away_points) == (100, 110)
    assert game.season_type == "Regular Season"
    assert game.source_match() is not None and game.source_match().id == GAME_1
    stats = store.upsert_discovered_games([source_match(GAME_1, season_type="Playoffs")], NOW)
    assert (stats.inserted, stats.updated) == (0, 1)
    assert store.get_game(GAME_1).season_type == "Playoffs"
    assert store.get_game("missing") is None


def test_status_transitions_and_attempt_counting(store: SQLiteMetadataStore) -> None:
    discovered(store)
    handle = store.mark_processing(GAME_1, RUN, NOW)
    assert handle.previous_status is GameStatus.PENDING
    assert store.get_game(GAME_1).status is GameStatus.PROCESSING
    with pytest.raises(MetadataError):
        store.mark_processing(GAME_1, RUN, NOW)
    store.record_awaiting_data(handle, NOW, NOW + timedelta(hours=1), "raw/u.json", "hu", "req-1")
    game = store.get_game(GAME_1)
    assert game.status is GameStatus.AWAITING_DATA and game.attempt_count == 1
    assert game.consecutive_failures == 1

    handle = store.mark_processing(GAME_1, RUN, NOW + timedelta(hours=2))
    store.record_success(handle, version(), AttemptOutcome.NEW, NOW + timedelta(hours=2), "req-2")
    game = store.get_game(GAME_1)
    assert game.status is GameStatus.SUCCESS and game.attempt_count == 2
    assert game.consecutive_failures == 0
    assert game.first_attempt_at == NOW
    assert game.last_success_at == NOW + timedelta(hours=2)
    attempts = store.list_attempts(GAME_1)
    assert [a["outcome"] for a in attempts] == ["AWAITING_DATA", "NEW"]
    with pytest.raises(MetadataError):
        store.mark_processing("unknown-game", RUN, NOW)


def test_successful_version_tracking(store: SQLiteMetadataStore) -> None:
    discovered(store)
    h = store.mark_processing(GAME_1, RUN, NOW)
    store.record_success(h, version("h1", "1"), AttemptOutcome.NEW, NOW, None)
    h = store.mark_processing(GAME_1, "run-2", NOW + timedelta(days=1))
    store.record_success(h, version("h2", "2"), AttemptOutcome.UPDATED, NOW + timedelta(days=1), None)
    game = store.get_game(GAME_1)
    assert game.latest_content_hash == "h2" and game.normalized_file_path == "norm/2.jsonl"
    assert game.published_at == NOW + timedelta(days=1)
    assert game.has_published_version
    assert [v["content_hash"] for v in store.list_versions(GAME_1)] == ["h1", "h2"]


def test_unchanged_attempt(store: SQLiteMetadataStore) -> None:
    discovered(store)
    h = store.mark_processing(GAME_1, RUN, NOW)
    store.record_success(h, version(), AttemptOutcome.NEW, NOW, None)
    h = store.mark_processing(GAME_1, "run-2", NOW + timedelta(days=1))
    store.record_unchanged(h, NOW + timedelta(days=1), "req", NOW)
    game = store.get_game(GAME_1)
    assert game.status is GameStatus.SUCCESS and game.latest_content_hash == "h1"
    assert game.last_attempt_outcome == "UNCHANGED"
    assert len(store.list_versions(GAME_1)) == 1


def test_failed_refresh_preserves_previous_success(store: SQLiteMetadataStore) -> None:
    discovered(store)
    h = store.mark_processing(GAME_1, RUN, NOW)
    store.record_success(h, version(), AttemptOutcome.NEW, NOW, None)
    h = store.mark_processing(GAME_1, "run-2", NOW + timedelta(days=1))
    store.record_failure(
        h,
        NOW + timedelta(days=1),
        "DataQualityError",
        "home_points_mismatch",
        NOW + timedelta(days=1, hours=1),
        raw_file_path="raw/bad.json",
        quarantine_path="q/dir",
        content_hash="bad",
    )
    game = store.get_game(GAME_1)
    assert game.status is GameStatus.FAILED
    assert game.latest_content_hash == "h1"
    assert game.normalized_file_path == "norm/1.jsonl"
    assert game.has_published_version
    assert "home_points_mismatch" in (game.last_error or "")
    attempt = store.list_attempts(GAME_1)[-1]
    assert attempt["quarantine_path"] == "q/dir" and attempt["content_hash"] == "bad"


def test_awaiting_data_recovery(store: SQLiteMetadataStore) -> None:
    discovered(store)
    h = store.mark_processing(GAME_1, RUN, NOW)
    store.record_awaiting_data(h, NOW, NOW + timedelta(hours=1), None, None, None)
    awaiting = store.get_game(GAME_1)
    assert not awaiting.is_due(NOW) and awaiting.is_due(NOW + timedelta(hours=1))
    h = store.mark_processing(GAME_1, RUN, NOW + timedelta(hours=1))
    assert h.previous_status is GameStatus.AWAITING_DATA
    store.record_success(h, version(), AttemptOutcome.NEW, NOW + timedelta(hours=1), None)
    game = store.get_game(GAME_1)
    assert game.status is GameStatus.SUCCESS and game.next_retry_at is None and game.last_error is None


def test_retry_scheduling() -> None:
    assert compute_next_retry(NOW, 1, 60, 20) == NOW + timedelta(hours=1)
    assert compute_next_retry(NOW, 3, 60, 20) == NOW + timedelta(hours=4)
    assert compute_next_retry(NOW, 10, 60, 20) == NOW + timedelta(hours=20)  # capped
    assert compute_next_retry(NOW, 0, 60, 20) == NOW + timedelta(hours=1)


def test_interrupted_processing_recovery(store: SQLiteMetadataStore) -> None:
    discovered(store)
    store.start_run(RUN, "backfill", 2026, NOW, {})
    store.mark_processing(GAME_1, RUN, NOW)
    # Simulate a crash: a fresh store instance (new process) recovers.
    restarted = SQLiteMetadataStore(store.db_path)
    recovered = restarted.recover_interrupted(NOW + timedelta(minutes=5))
    assert recovered == [GAME_1]
    game = restarted.get_game(GAME_1)
    assert game.status is GameStatus.FAILED
    assert game.is_due(NOW + timedelta(minutes=5))
    assert "interrupted" in (game.last_error or "")
    assert restarted.list_attempts(GAME_1)[0]["outcome"] == "INTERRUPTED"
    assert restarted.get_run(RUN)["status"] == "INTERRUPTED"


def test_revert_processing_restores_previous_status(store: SQLiteMetadataStore) -> None:
    discovered(store)
    h = store.mark_processing(GAME_1, RUN, NOW)
    store.revert_processing(h, NOW, "budget exhausted")
    assert store.get_game(GAME_1).status is GameStatus.PENDING
    assert store.list_attempts(GAME_1)[0]["outcome"] == "SKIPPED"


def test_completing_attempt_requires_processing(store: SQLiteMetadataStore) -> None:
    discovered(store)
    h = store.mark_processing(GAME_1, RUN, NOW)
    store.record_success(h, version(), AttemptOutcome.NEW, NOW, None)
    with pytest.raises(MetadataError):
        store.record_success(h, version(), AttemptOutcome.NEW, NOW, None)


def test_score_change_requeues_successful_game(store: SQLiteMetadataStore) -> None:
    discovered(store)
    h = store.mark_processing(GAME_1, RUN, NOW)
    store.record_success(h, version(), AttemptOutcome.NEW, NOW, None)
    stats = store.upsert_discovered_games([source_match(GAME_1, score={"home": "101", "away": "110"})], NOW)
    assert stats.score_changed == [GAME_1]
    game = store.get_game(GAME_1)
    assert game.status is GameStatus.PENDING
    assert game.has_published_version  # previous version still published until revalidated


def test_flag_for_reextraction(store: SQLiteMetadataStore) -> None:
    discovered(store)
    store.flag_for_reextraction(GAME_2, "published normalized file missing", NOW)
    assert store.get_game(GAME_2).status is GameStatus.PENDING
    assert "missing" in store.get_game(GAME_2).last_error


def test_run_history_persists_across_restarts(store: SQLiteMetadataStore) -> None:
    store.start_run(RUN, "incremental", 2026, NOW, {"max_games": 5})
    counters = {"games_selected": 5, "games_succeeded": 4, "games_failed": 1, "api_requests": 7}
    store.finish_run(RUN, RunStatus.PARTIAL, NOW + timedelta(seconds=30), counters, 30.0, 1, None)
    reopened = SQLiteMetadataStore(Path(store.db_path))
    run = reopened.get_run(RUN)
    assert run["status"] == "PARTIAL" and run["games_selected"] == 5 and run["api_requests"] == 7
    assert run["exit_code"] == 1 and run["duration_seconds"] == 30.0
    assert [r["run_id"] for r in reopened.list_runs()] == [RUN]
    assert reopened.get_run("nope") is None


def test_list_games_and_status_counts(store: SQLiteMetadataStore) -> None:
    discovered(store)
    h = store.mark_processing(GAME_1, RUN, NOW)
    store.record_failure(h, NOW, "X", "y", None)
    assert [g.game_id for g in store.list_games(season=2026, statuses=[GameStatus.FAILED])] == [GAME_1]
    assert store.status_counts(2026) == {"FAILED": 1, "PENDING": 1}
    assert len(store.list_games()) == 2


def test_persistent_daily_api_budget(store: SQLiteMetadataStore) -> None:
    assert store.reserve_api_request("2026-12-06", 2, NOW) == 1
    assert SQLiteMetadataStore(store.db_path).reserve_api_request("2026-12-06", 2, NOW) == 2
    with pytest.raises(BudgetExhaustedError):
        store.reserve_api_request("2026-12-06", 2, NOW)
    assert store.get_api_usage("2026-12-06") == 2
    assert store.reserve_api_request("2026-12-07", 2, NOW) == 1


def test_concurrent_run_protection(store: SQLiteMetadataStore) -> None:
    other_process = SQLiteMetadataStore(store.db_path)
    store.acquire_run_lock("run-a", NOW, timedelta(minutes=120))
    with pytest.raises(ConcurrentRunError):
        other_process.acquire_run_lock("run-b", NOW + timedelta(minutes=1), timedelta(minutes=120))
    store.heartbeat_run_lock("run-a", NOW + timedelta(minutes=2))
    with pytest.raises(ConcurrentRunError):
        store.heartbeat_run_lock("run-b", NOW)
    store.release_run_lock("run-a")
    other_process.acquire_run_lock("run-b", NOW + timedelta(minutes=3), timedelta(minutes=120))
    assert store.get_lock_holder() == "run-b"


def test_stale_lock_takeover(store: SQLiteMetadataStore) -> None:
    store.acquire_run_lock("dead-run", NOW, timedelta(minutes=120))
    store.acquire_run_lock("new-run", NOW + timedelta(hours=3), timedelta(minutes=120))
    assert store.get_lock_holder() == "new-run"


def test_transaction_rollback(store: SQLiteMetadataStore) -> None:
    discovered(store)
    with pytest.raises(RuntimeError), store.transaction() as conn:
        conn.execute("UPDATE games SET status = 'FAILED' WHERE game_id = ?", (GAME_1,))
        raise RuntimeError("boom")
    assert store.get_game(GAME_1).status is GameStatus.PENDING


def test_status_check_constraint(store: SQLiteMetadataStore) -> None:
    discovered(store)
    with pytest.raises(sqlite3.IntegrityError), store.transaction() as conn:
        conn.execute("UPDATE games SET status = 'BOGUS' WHERE game_id = ?", (GAME_1,))
    assert store.get_game(GAME_1).status is GameStatus.PENDING
