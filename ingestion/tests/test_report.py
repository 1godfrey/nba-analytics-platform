from __future__ import annotations

import copy
import hashlib
import io
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import responses

from ingestion.src import report
from ingestion.src.config import Settings
from ingestion.src.main import IngestionRunner, RunOptions
from ingestion.src.metadata import PublishedVersion, SQLiteMetadataStore
from ingestion.src.models import AttemptOutcome, GameStatus, Mode, RunStatus, SourceMatch
from ingestion.tests.conftest import (
    GAME_1,
    GAME_2,
    GAME_3,
    FakeClock,
    box_url,
    load_fixture,
    match_record,
    register_box,
    register_matches,
    source_match,
)

NOW = datetime(2026, 12, 6, 11, 0, tzinfo=UTC)
RunnerFactory = Callable[..., IngestionRunner]


def config_for(root: Path, excluded: tuple[str, ...] = (), budget: int | None = 900) -> report.ReportConfig:
    return report.ReportConfig(
        db_path=root / "data" / "metadata" / "ingestion.db",
        project_root=root,
        raw_dir=root / "data" / "raw",
        normalized_dir=root / "data" / "normalized",
        quarantine_dir=root / "data" / "quarantine",
        excluded_season_types=excluded,
        daily_request_budget=budget,
    )


def run_report(argv: list[str], config: report.ReportConfig, now: datetime = NOW) -> tuple[int, str]:
    out = io.StringIO()
    code = report.main(argv, out=out, config=config, now=now)
    return code, out.getvalue()


def populated(store: SQLiteMetadataStore) -> None:
    store.upsert_discovered_games([source_match(GAME_1), source_match(GAME_2)], NOW)
    h = store.mark_processing(GAME_1, "run", NOW)
    version = PublishedVersion("h1", "n1", "raw/x.json", "norm/x.jsonl", 16, None, None)
    store.record_success(h, version, AttemptOutcome.NEW, NOW, None)
    h = store.mark_processing(GAME_2, "run", NOW)
    store.record_awaiting_data(h, NOW, NOW + timedelta(hours=1), None, None, None)
    store.start_run("run", "backfill", 2026, NOW, {})
    store.finish_run("run", RunStatus.SUCCESS, NOW, {"games_selected": 2}, 1.0, 0, None)


@pytest.fixture
def backfilled(settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock) -> IngestionRunner:
    """Real backfill on fixtures: GAME_1/4/5 published, GAME_2 awaiting data, GAME_3 points mismatch."""
    register_matches(mocked_api)
    register_box(mocked_api, GAME_1, "box_score_valid.json")
    register_box(mocked_api, GAME_2, "box_score_unavailable.json")
    register_box(mocked_api, GAME_3, "box_score_invalid_points.json")
    register_box(mocked_api, "00000000-0000-4000-8000-000000000004", "box_score_valid.json")
    register_box(mocked_api, "00000000-0000-4000-8000-000000000005", "box_score_zero_minutes.json")
    runner = make_runner(settings)
    runner.run(RunOptions(mode=Mode.BACKFILL, season=2026))
    return runner


# --------------------------------------------------------------------------- existing behaviour


def test_overview(store: SQLiteMetadataStore, tmp_path: Path) -> None:
    populated(store)
    code, text = run_report(["--db", str(store.db_path)], config_for(tmp_path))
    assert code == 0
    assert "Games tracked: 2" in text
    assert "Games with a published version: 1" in text
    assert "Player-game rows in published versions: 16" in text
    assert "AWAITING_DATA" in text and "backfill" in text
    assert "Application request budget remaining today: 900 of 900" in text


def test_game_detail_and_latest_versions(store: SQLiteMetadataStore, tmp_path: Path) -> None:
    populated(store)
    cfg = config_for(tmp_path)
    code, text = run_report(["--db", str(store.db_path), "--game-id", GAME_1], cfg)
    assert code == 0 and '"versions"' in text and "h1" in text
    code, text = run_report(["--db", str(store.db_path), "--game-id", "missing"], cfg)
    assert code == 1
    code, text = run_report(["--db", str(store.db_path), "--latest-versions", "--season", "2026"], cfg)
    assert code == 0 and text.strip().endswith("norm/x.jsonl") and GAME_2 not in text


def test_missing_database(tmp_path: Path) -> None:
    code, text = run_report(["--db", str(tmp_path / "none.db")], config_for(tmp_path))
    assert code == 1 and "not found" in text


def test_not_a_metadata_database(tmp_path: Path) -> None:
    bogus = tmp_path / "bogus.db"
    bogus.write_bytes(b"this is not sqlite")
    code, text = run_report(["--db", str(bogus), "--coverage"], config_for(tmp_path))
    assert code == 1 and "Cannot read metadata database" in text


# --------------------------------------------------------------------------- empty database


@pytest.mark.parametrize(
    ("flag", "expected"),
    [
        ([], "Games tracked: 0"),
        (["--coverage"], "No games tracked."),
        (["--daily-coverage"], "No eligible games tracked."),
        (["--failures"], "Due now (retry-failed / incremental / backfill would select): 0"),
        (["--integrity"], "Missing referenced files: 0"),
    ],
)
def test_reports_on_empty_database(store: SQLiteMetadataStore, tmp_path: Path, flag: list[str], expected: str) -> None:
    code, text = run_report(["--db", str(store.db_path), *flag], config_for(tmp_path))
    assert code == 0 and expected in text


# --------------------------------------------------------------------------- coverage


def test_coverage_counts_and_percentage(backfilled: IngestionRunner, tmp_path: Path) -> None:
    views = report.build_views(backfilled.metadata.list_games(), ())
    (row,) = report.coverage_rows(views)
    assert (row.discovered, row.eligible, row.published, row.unpublished) == (5, 5, 3, 2)
    assert (row.awaiting, row.failed, row.pending, row.excluded) == (1, 1, 0, 0)
    assert row.coverage_pct == 60.0

    code, text = run_report(["--coverage"], config_for(tmp_path))
    assert code == 0
    assert "Regular Season" in text and "60.0%" in text
    assert "not proof that the source lists every real-world NBA game" in text
    assert "Oldest unresolved game: 2026-12-03" in text  # GAME_3 (failed) is older than GAME_2
    assert "Latest discovered completed game date: 2026-12-05" in text
    assert "Latest fully published game date: 2026-12-05" in text
    assert "Every game published through: 2026-12-01 (first gap: 2026-12-03)" in text
    assert "API requests used today" in text


def test_excluded_games_leave_the_denominator(backfilled: IngestionRunner, tmp_path: Path) -> None:
    code, text = run_report(["--coverage", "--excluded-season-types", "Regular Season"], config_for(tmp_path))
    assert code == 0
    assert "excluded" in text.splitlines()[5]  # first table row shows the type as excluded
    assert "Excluded games: 5" in text and "with a retained published version: 3" in text
    views = report.build_views(backfilled.metadata.list_games(), ("Regular Season",))
    (row,) = report.coverage_rows(views)
    assert (row.eligible, row.published, row.excluded, row.coverage_pct) == (0, 0, 5, None)
    # Configured exclusions are used by default; '' overrides them to none.
    code, text = run_report(["--coverage", "--excluded-season-types", ""], config_for(tmp_path, ("Regular Season",)))
    assert "60.0%" in text


def test_published_game_with_failed_refresh_counts_in_both(
    backfilled: IngestionRunner, tmp_path: Path, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    published = backfilled.metadata.get_game(GAME_1).normalized_file_path
    mocked_api.replace(responses.GET, box_url(GAME_1), status=500)
    backfilled.run(RunOptions(mode=Mode.SINGLE_GAME, season=2026, game_id=GAME_1))
    game = backfilled.metadata.get_game(GAME_1)
    assert game.status is GameStatus.FAILED and game.normalized_file_path == published

    (row,) = report.coverage_rows(report.build_views(backfilled.metadata.list_games(), ()))
    assert (row.published, row.failed, row.published_with_unresolved_attempt) == (3, 2, 1)
    assert row.coverage_pct == 60.0  # a failed refresh does not reduce coverage
    code, text = run_report(["--coverage"], config_for(tmp_path))
    assert "(counted in both): 1" in text
    code, text = run_report(["--failures"], config_for(tmp_path), now=clock.now)
    assert "has published version" in text and "http_or_network" in text


def test_daily_coverage(backfilled: IngestionRunner, tmp_path: Path) -> None:
    rows = report.daily_coverage(report.build_views(backfilled.metadata.list_games(), ()))
    assert [(r.game_date, r.eligible, r.published, r.missing) for r in rows] == [
        (date(2026, 11, 20), 1, 1, 0),
        (date(2026, 12, 1), 1, 1, 0),
        (date(2026, 12, 3), 1, 0, 1),
        (date(2026, 12, 4), 1, 0, 1),
        (date(2026, 12, 5), 1, 1, 0),
    ]
    code, text = run_report(["--daily-coverage"], config_for(tmp_path))
    assert code == 0 and "Dates fully published: 3 of 5" in text and "2026-12-03" in text


# --------------------------------------------------------------------------- failures and retries


def test_failures_categories_points_detail_and_retry_eligibility(
    backfilled: IngestionRunner, tmp_path: Path, clock: FakeClock
) -> None:
    code, text = run_report(["--failures"], config_for(tmp_path), now=clock.now)
    assert code == 0
    assert "box_score_unavailable: 1" in text and "points_reconciliation: 1" in text
    assert "home_points_mismatch=1" in text

    payload = load_fixture("box_score_invalid_points.json")
    home = sum(p["points"] for p in payload["data"]["home"])
    away = sum(p["points"] for p in payload["data"]["away"])
    assert f"player points home/away: {home}/{away}" in text
    assert f"difference home/away: {home - 100}/{away - 110}" in text
    assert "published_version=no" in text
    assert "Due now (retry-failed / incremental / backfill would select): 0" in text
    assert "Not yet due: 2" in text

    code, text = run_report(["--failures"], config_for(tmp_path), now=clock.now + timedelta(hours=2))
    assert "Due now (retry-failed / incremental / backfill would select): 2" in text
    assert "Not yet due: 0" in text


def test_failure_categorisation_rules() -> None:
    def rec(status: GameStatus, error: str | None = None, outcome: str | None = None):
        from ingestion.src.metadata import GameRecord

        return GameRecord(
            "g", date(2026, 12, 1), 2026, "Regular Season", status, last_error=error, last_attempt_outcome=outcome
        )

    assert report.categorize(rec(GameStatus.AWAITING_DATA)) == "box_score_unavailable"
    assert report.categorize(rec(GameStatus.PENDING)) == "pending_extraction"
    assert report.categorize(rec(GameStatus.PROCESSING)) == "processing_or_interrupted"
    dq = "DataQualityError: validation failed: duplicate_player_idx2, home_points_mismatchx1"
    assert report.categorize(rec(GameStatus.FAILED, dq)) == "duplicate_player_ids"
    assert report.failure_codes(dq) == ["duplicate_player_id", "home_points_mismatch"]
    assert report.categorize(rec(GameStatus.FAILED, "DataQualityError: validation failed: empty_team_playersx1")) == (
        "empty_player_arrays"
    )
    assert report.categorize(rec(GameStatus.FAILED, "DataQualityError: validation failed: invalid_player_idx1")) == (
        "missing_player_identifiers"
    )
    assert report.categorize(rec(GameStatus.FAILED, "DataQualityError: validation failed: brand_newx1")) == (
        "other_validation"
    )
    assert report.categorize(rec(GameStatus.FAILED, "interrupted: x", "INTERRUPTED")) == "interrupted"
    assert report.categorize(rec(GameStatus.FAILED, "ApiNotFoundError: 404")) == "http_not_found"
    assert report.categorize(rec(GameStatus.FAILED, "ApiRetryExhaustedError: 503")) == "http_or_network"
    assert report.categorize(rec(GameStatus.FAILED, "OSError: raw write failed")) == "storage"
    assert report.categorize(rec(GameStatus.FAILED, "Weird: thing")) == "other"


# --------------------------------------------------------------------------- duplicates


def duplicate_of(game_id: str, new_id: str, away_team_id: str) -> SourceMatch:
    record = copy.deepcopy(match_record(game_id))
    record["id"] = new_id
    record["away"] = {**record["away"], "id": away_team_id, "name": "Duplicate Team Record"}
    return SourceMatch.model_validate(record)


def test_suspected_duplicate_fixtures(store: SQLiteMetadataStore, tmp_path: Path) -> None:
    populated(store)  # GAME_1 published
    dup = duplicate_of(GAME_1, "00000000-0000-4000-8000-0000000000d1", "99999999-0000-4000-8000-000000000001")
    store.upsert_discovered_games([dup], NOW)
    views = report.build_views(store.list_games(), ())
    groups = report.suspected_duplicates(views)
    assert [g.game_ids for g in groups] == [tuple(sorted((GAME_1, dup.id)))]
    assert report.duplicates_of_published(views, groups) == {dup.id: GAME_1}
    code, text = run_report(["--db", str(store.db_path), "--coverage"], config_for(tmp_path))
    assert "1 group(s) of games share date" in text
    assert "coverage excluding 1 duplicate(s) of published games = 50.0% (1/2)" in text
    assert f"[duplicate of published {GAME_1}]" in text


# --------------------------------------------------------------------------- integrity


def test_integrity_reports_missing_and_unreferenced_files(backfilled: IngestionRunner, tmp_path: Path) -> None:
    code, text = run_report(["--integrity"], config_for(tmp_path))
    assert code == 0 and "Missing referenced files: 0" in text
    assert "Unexpected unreferenced normalized files: 0" in text

    published = backfilled.storage.path_for(backfilled.metadata.get_game(GAME_1).normalized_file_path)
    published.unlink()
    orphan = published.parent / "version_deadbeef.jsonl"
    orphan.write_text("{}\n", encoding="utf-8")
    code, text = run_report(["--integrity"], config_for(tmp_path))
    assert code == 1
    assert "Missing referenced files: 2" in text  # current + version reference to the same file
    assert "Unexpected unreferenced normalized files: 1" in text and "version_deadbeef.jsonl" in text
    assert orphan.exists()  # never deleted


# --------------------------------------------------------------------------- read-only guarantees


def test_report_never_modifies_the_database(backfilled: IngestionRunner, tmp_path: Path) -> None:
    db = backfilled.metadata.db_path
    digest = hashlib.sha256(db.read_bytes()).hexdigest()
    for flags in ([], ["--coverage"], ["--daily-coverage"], ["--failures"], ["--integrity"], ["--latest-versions"]):
        run_report(flags, config_for(tmp_path))
    assert hashlib.sha256(db.read_bytes()).hexdigest() == digest
    read_only = SQLiteMetadataStore(db, read_only=True)
    with pytest.raises(sqlite3.OperationalError):
        read_only.start_run("x", "backfill", 2026, NOW, {})


def test_load_report_config_without_api_key(tmp_path: Path) -> None:
    cfg = report.load_report_config(
        {
            "NBA_SEASON": "2026",
            "PROJECT_ROOT": str(tmp_path),
            "BOX_SCORE_EXCLUDED_SEASON_TYPES": "Pre Season",
            "BBS_DAILY_REQUEST_BUDGET": "500",
        },
        env_file=False,
    )
    assert cfg.excluded_season_types == ("Pre Season",) and cfg.daily_request_budget == 500
    assert cfg.db_path == tmp_path / "data" / "metadata" / "ingestion.db" and cfg.note is None
    fallback = report.load_report_config({}, env_file=False)  # NBA_SEASON missing -> defaults with a note
    assert fallback.note and fallback.excluded_season_types == () and fallback.daily_request_budget is None
