from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import pytest
import responses

from ingestion.src import main as main_module
from ingestion.src.config import Settings
from ingestion.src.exceptions import ConfigurationError
from ingestion.src.main import (
    EXIT_BUDGET_EXHAUSTED,
    EXIT_FATAL,
    EXIT_LOCKED,
    EXIT_PARTIAL,
    EXIT_SUCCESS,
    IngestionRunner,
    RunOptions,
    main,
    parse_options,
    run_ingestion,
)
from ingestion.src.models import GameStatus, Mode, RunStatus
from ingestion.tests.conftest import (
    ALL_GAMES,
    GAME_1,
    GAME_2,
    GAME_3,
    GAME_4,
    GAME_5,
    MATCHES_URL,
    TEST_API_KEY,
    FakeClock,
    box_url,
    make_settings,
    register_box,
    register_matches,
)

RunnerFactory = Callable[..., IngestionRunner]


def files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def box_calls(rsps: responses.RequestsMock) -> int:
    return sum(1 for c in rsps.calls if "/box" in c.request.url)


def register_standard_boxes(rsps: responses.RequestsMock) -> None:
    register_box(rsps, GAME_1, "box_score_valid.json")
    register_box(rsps, GAME_2, "box_score_unavailable.json")
    register_box(rsps, GAME_3, "box_score_invalid_points.json")
    register_box(rsps, GAME_4, "box_score_valid.json")
    register_box(rsps, GAME_5, "box_score_zero_minutes.json")


def run(runner: IngestionRunner, mode: Mode, **kwargs) -> main_module.RunSummary:
    return runner.run(RunOptions(mode=mode, season=2026, **kwargs))


# --------------------------------------------------------------------------- backfill


def test_backfill_end_to_end(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    runner = make_runner(settings)
    summary = run(runner, Mode.BACKFILL)

    assert summary.games_discovered == 5
    assert summary.games_selected == 5
    assert summary.games_processed == 5
    assert summary.games_succeeded == 3
    assert summary.games_awaiting_data == 1
    assert summary.games_failed == 1
    assert summary.api_requests == 2 + 5
    assert summary.status is RunStatus.PARTIAL and summary.exit_code == EXIT_PARTIAL
    assert summary.failed_games[0]["game_id"] == GAME_3
    assert "home_points_mismatch" in summary.failed_games[0]["error"]

    md = runner.metadata
    assert md.get_game(GAME_1).status is GameStatus.SUCCESS
    assert md.get_game(GAME_2).status is GameStatus.AWAITING_DATA
    failed = md.get_game(GAME_3)
    assert failed.status is GameStatus.FAILED and failed.normalized_file_path is None
    assert md.get_run(summary.run_id)["status"] == "PARTIAL"

    raw = files(settings.raw_dir)
    assert len([p for p in raw if "matches" in p.parts]) == 2
    assert len([p for p in raw if "box_scores" in p.parts]) == 5  # unavailable + invalid preserved too
    normalized = files(settings.normalized_dir)
    assert len(normalized) == 3
    quarantined = files(settings.quarantine_dir)
    assert {p.name for p in quarantined} == {"response.json", "validation_errors.json"}
    assert f"game_id={GAME_3}" in quarantined[0].as_posix()

    zero_minutes_rows = [
        json.loads(line)
        for line in Path(runner.storage.path_for(md.get_game(GAME_5).normalized_file_path))
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert len(zero_minutes_rows) == 17
    assert "DID_NOT_PLAY" in {r["participation_status"] for r in zero_minutes_rows}
    assert "Games discovered: 5" in summary.format()


def test_backfill_resume_skips_successful_and_respects_retry_schedule(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    runner = make_runner(settings)
    run(runner, Mode.BACKFILL)
    calls_before = box_calls(mocked_api)

    second = run(runner, Mode.BACKFILL)
    assert second.games_selected == 0  # successes skipped; retries not yet due
    assert box_calls(mocked_api) == calls_before
    assert second.exit_code == EXIT_SUCCESS

    clock.advance(2 * 3600)
    third = run(runner, Mode.BACKFILL)
    assert third.games_selected == 2
    assert third.selection_reasons == {"retry_due": 2}


def test_backfill_force_refresh_reprocesses_without_duplicate_versions(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    runner = make_runner(settings)
    run(runner, Mode.BACKFILL)
    normalized_before = files(settings.normalized_dir)
    summary = run(runner, Mode.BACKFILL, force_refresh=True)
    assert summary.games_selected == 5
    assert summary.games_unchanged == 3
    assert files(settings.normalized_dir) == normalized_before
    assert len(runner.metadata.list_versions(GAME_1)) == 1


def test_max_games_caps_extraction(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    summary = run(make_runner(settings), Mode.BACKFILL, max_games=2)
    assert summary.games_selected == 2
    assert box_calls(mocked_api) == 2


def test_interrupted_backfill_recovered(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    runner = make_runner(settings)
    run(runner, Mode.DISCOVER)
    runner.metadata.mark_processing(GAME_1, "crashed-run", runner.clock())  # simulated crash mid-game
    summary = run(runner, Mode.BACKFILL)
    assert runner.metadata.get_game(GAME_1).status is GameStatus.SUCCESS
    assert summary.games_selected == 5
    outcomes = [a["outcome"] for a in runner.metadata.list_attempts(GAME_1)]
    assert outcomes == ["INTERRUPTED", "NEW"]


def test_missing_published_file_triggers_reextraction(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    runner = make_runner(settings)
    run(runner, Mode.BACKFILL)
    published = runner.storage.path_for(runner.metadata.get_game(GAME_1).normalized_file_path)
    published.unlink()
    summary = run(runner, Mode.BACKFILL)
    assert runner.metadata.get_game(GAME_1).status is GameStatus.SUCCESS
    assert published.exists()  # restored from the same content
    assert summary.games_unchanged == 1


# --------------------------------------------------------------------------- incremental


def test_incremental_window_and_source_correction(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    register_matches(mocked_api)
    for game in ALL_GAMES:
        register_box(mocked_api, game, "box_score_valid.json")
    runner = make_runner(settings)
    first = run(runner, Mode.INCREMENTAL, as_of_date=date(2026, 12, 6), lookback_days=7)
    assert first.selection_reasons == {"window_new": 4, "catchup_pending": 1}
    assert first.games_succeeded == 5
    old_version = runner.metadata.get_game(GAME_1).normalized_file_path

    # Next day: the source corrects GAME_1.
    clock.advance(24 * 3600)
    mocked_api.replace(
        responses.GET,
        box_url(GAME_1),
        json=json.loads((Path(__file__).parent / "fixtures" / "box_score_corrected.json").read_text(encoding="utf-8")),
    )
    second = run(runner, Mode.INCREMENTAL, lookback_days=7)  # as-of defaults to 2026-12-07 (Chicago)
    assert second.selection_reasons == {"window_recheck": 4}  # GAME_5 (11-20) is outside the window
    assert second.games_updated == 1 and second.updated_games == [GAME_1]
    assert second.games_unchanged == 3
    game = runner.metadata.get_game(GAME_1)
    assert game.normalized_file_path != old_version
    assert runner.storage.exists(old_version)  # previous version kept, immutable
    assert len(runner.metadata.list_versions(GAME_1)) == 2
    assert len(files(settings.raw_dir / "box_scores" / "season=2026" / "game_date=2026-12-05")) == 2


def test_incremental_failed_refresh_preserves_published_version(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    register_matches(mocked_api)
    for game in ALL_GAMES:
        register_box(mocked_api, game, "box_score_valid.json")
    runner = make_runner(settings)
    run(runner, Mode.INCREMENTAL, as_of_date=date(2026, 12, 6))
    published = runner.metadata.get_game(GAME_1).normalized_file_path

    mocked_api.replace(responses.GET, box_url(GAME_1), status=500)
    summary = run(runner, Mode.INCREMENTAL, as_of_date=date(2026, 12, 6))
    assert summary.games_failed == 1 and summary.exit_code == EXIT_PARTIAL
    game = runner.metadata.get_game(GAME_1)
    assert game.status is GameStatus.FAILED
    assert game.normalized_file_path == published and runner.storage.exists(published)


def test_incremental_includes_awaiting_games_outside_window(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    runner = make_runner(settings)
    run(runner, Mode.BACKFILL)  # GAME_2 awaiting
    clock.advance(30 * 24 * 3600)  # a month later: everything is outside the window
    mocked_api.replace(
        responses.GET,
        box_url(GAME_2),
        json=json.loads((Path(__file__).parent / "fixtures" / "box_score_valid.json").read_text(encoding="utf-8")),
    )
    summary = run(runner, Mode.INCREMENTAL)
    assert summary.selection_reasons == {"retry_due": 2}
    assert runner.metadata.get_game(GAME_2).status is GameStatus.SUCCESS


# --------------------------------------------------------------------------- single game


def test_single_game_twice_is_idempotent(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_box(mocked_api, GAME_2, "box_score_valid.json")
    runner = make_runner(settings)
    first = runner.run(RunOptions(mode=Mode.SINGLE_GAME, season=2026, game_id=GAME_2))
    assert first.games_succeeded == 1 and first.exit_code == EXIT_SUCCESS
    assert sum(1 for c in mocked_api.calls if "/v1/matches" in c.request.url) == 1  # stopped once found

    second = runner.run(RunOptions(mode=Mode.SINGLE_GAME, season=2026, game_id=GAME_2))
    assert second.games_unchanged == 1
    assert sum(1 for c in mocked_api.calls if "/v1/matches" in c.request.url) == 1  # metadata reused
    assert len(runner.metadata.list_games()) == 1
    assert len(runner.metadata.list_attempts(GAME_2)) == 2
    assert len(runner.metadata.list_versions(GAME_2)) == 1
    assert len(files(settings.normalized_dir)) == 1
    assert "Run ID:" in second.format()


def test_single_game_not_found(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    summary = make_runner(settings).run(
        RunOptions(mode=Mode.SINGLE_GAME, season=2026, game_id="ffffffff-0000-4000-8000-000000000000")
    )
    assert summary.exit_code == EXIT_PARTIAL
    assert "not found" in (summary.error or "")


def test_single_game_404_box(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_box(mocked_api, GAME_1, {"error": "not found"}, status=404)
    runner = make_runner(settings)
    summary = runner.run(RunOptions(mode=Mode.SINGLE_GAME, season=2026, game_id=GAME_1))
    assert summary.games_failed == 1
    game = runner.metadata.get_game(GAME_1)
    assert game.status is GameStatus.FAILED and game.next_retry_at is not None
    assert box_calls(mocked_api) == 1  # no immediate repeated retries


# --------------------------------------------------------------------------- retry-failed


def test_retry_failed_mode(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    runner = make_runner(settings)
    run(runner, Mode.BACKFILL)
    discovery_calls = len([c for c in mocked_api.calls if "/v1/matches" in c.request.url])

    not_due = run(runner, Mode.RETRY_FAILED)
    assert not_due.games_selected == 0

    clock.advance(2 * 3600)
    mocked_api.replace(
        responses.GET,
        box_url(GAME_3),
        json=json.loads((Path(__file__).parent / "fixtures" / "box_score_valid.json").read_text(encoding="utf-8")),
    )
    summary = run(runner, Mode.RETRY_FAILED)
    assert summary.games_selected == 2
    assert summary.games_succeeded == 1 and summary.games_awaiting_data == 1
    assert summary.exit_code == EXIT_SUCCESS
    assert any("AWAITING_DATA" in n for n in summary.notes)
    assert len([c for c in mocked_api.calls if "/v1/matches" in c.request.url]) == discovery_calls  # no discovery
    assert runner.metadata.get_game(GAME_3).status is GameStatus.SUCCESS
    assert runner.metadata.get_game(GAME_1).attempt_count == 1  # successful games untouched


# --------------------------------------------------------------------------- discover / dry run


def test_discover_mode(settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock) -> None:
    register_matches(mocked_api)
    runner = make_runner(settings)
    summary = run(runner, Mode.DISCOVER)
    assert box_calls(mocked_api) == 0
    assert summary.games_discovered == 5 and summary.games_selected == 0
    assert summary.discovery["date_range"] == ["2026-11-20", "2026-12-05"]
    assert summary.discovery["season_types"] == {"Regular Season": 5}
    assert len(runner.metadata.list_games(season=2026)) == 5
    assert "Game date range: 2026-11-20 to 2026-12-05" in summary.format()


def test_discovery_quarantines_rejected_records(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    page = json.loads((Path(__file__).parent / "fixtures" / "matches_page_2.json").read_text(encoding="utf-8"))
    page["data"][0]["season"] = 2025
    page["pagination"] = {"total": 2, "limit": 3, "offset": 0}
    register_matches(mocked_api, [page])
    summary = run(make_runner(settings), Mode.DISCOVER)
    assert summary.discovery["rejected"] == 1
    assert len(files(settings.quarantine_dir)) == 2
    assert summary.exit_code == EXIT_SUCCESS


def test_dry_run_writes_nothing_and_requests_no_box_scores(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    runner = make_runner(settings)
    summary = run(runner, Mode.BACKFILL, dry_run=True)
    assert summary.dry_run and summary.games_selected == 5
    assert len(summary.planned_games) == 5
    assert box_calls(mocked_api) == 0
    assert summary.api_requests == 2  # discovery still counts
    assert files(settings.raw_dir) == [] and files(settings.normalized_dir) == []
    assert runner.metadata.list_games() == [] and runner.metadata.list_runs() == []
    assert "DRY RUN" in summary.format()


# --------------------------------------------------------------------------- failures / exit codes


def test_fatal_authentication_failure(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(responses.GET, MATCHES_URL, status=401, json={"error": "invalid key"})
    runner = make_runner(settings)
    summary = run(runner, Mode.BACKFILL)
    assert summary.exit_code == EXIT_FATAL and summary.status is RunStatus.FAILED
    assert len(mocked_api.calls) == 1
    assert runner.metadata.get_lock_holder() is None  # lock released


def test_auth_failure_during_box_scores_stops_run(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    for game in ALL_GAMES:
        register_box(mocked_api, game, {"error": "forbidden"}, status=403)
    summary = run(make_runner(settings), Mode.BACKFILL)
    assert summary.exit_code == EXIT_FATAL
    assert box_calls(mocked_api) == 1


def test_pagination_failure_is_reported(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    page1 = json.loads((Path(__file__).parent / "fixtures" / "matches_page_1.json").read_text(encoding="utf-8"))
    page1["pagination"]["total"] = 10
    empty = {"data": [], "pagination": {"total": 10, "limit": 3, "offset": 3}}
    register_matches(mocked_api, [page1, empty])
    summary = run(make_runner(settings), Mode.BACKFILL)
    assert summary.exit_code == EXIT_PARTIAL and "PaginationError" in (summary.error or "")
    assert box_calls(mocked_api) == 0


def test_budget_exhaustion_preserves_pending_work(
    tmp_path: Path, make_runner: RunnerFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    settings = make_settings(tmp_path, daily_request_budget=4)
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    runner = make_runner(settings)
    summary = run(runner, Mode.BACKFILL)
    assert summary.exit_code == EXIT_BUDGET_EXHAUSTED
    assert summary.status is RunStatus.BUDGET_EXHAUSTED
    assert summary.games_processed == 2 and summary.games_skipped == 3
    assert runner.metadata.status_counts(2026).get("PENDING") == 3
    assert runner.metadata.get_lock_holder() is None

    clock.advance(24 * 3600)  # new UTC day, fresh budget
    budget_runner = make_runner(make_settings(tmp_path, daily_request_budget=100))
    resumed = run(budget_runner, Mode.BACKFILL)
    assert resumed.games_selected == 3


def test_budget_exhausted_mid_game_reverts_processing(
    tmp_path: Path, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    settings = make_settings(tmp_path, daily_request_budget=3)
    register_matches(mocked_api)
    mocked_api.add(responses.GET, box_url(GAME_5), status=503)
    summary = run(make_runner(settings), Mode.BACKFILL)  # oldest (GAME_5) first; its retry hits the budget
    assert summary.exit_code == EXIT_BUDGET_EXHAUSTED
    runner = make_runner(settings)
    assert runner.metadata.get_game(GAME_5).status is GameStatus.PENDING
    assert runner.metadata.list_attempts(GAME_5)[0]["outcome"] == "SKIPPED"


def test_concurrent_run_is_rejected(settings: Settings, make_runner: RunnerFactory) -> None:
    runner = make_runner(settings)
    runner.metadata.acquire_run_lock("other-run", runner.clock(), timedelta(minutes=120))
    from ingestion.src.exceptions import ConcurrentRunError

    with pytest.raises(ConcurrentRunError):
        run(runner, Mode.DISCOVER)


def test_unexpected_exception_propagates_and_releases_lock(
    settings: Settings, make_runner: RunnerFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = make_runner(settings)

    def boom(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(main_module, "discover_games", boom)
    with pytest.raises(RuntimeError):
        run(runner, Mode.DISCOVER)
    assert runner.metadata.get_lock_holder() is None
    assert runner.metadata.list_runs()[0]["status"] == "FAILED"


# --------------------------------------------------------------------------- CLI


@pytest.fixture
def cli_env(
    settings: Settings, make_runner: RunnerFactory, monkeypatch: pytest.MonkeyPatch
) -> Callable[[], IngestionRunner]:
    runners: list[IngestionRunner] = []

    def fake_build_runner(s: Settings, clock=None) -> IngestionRunner:
        runner = make_runner(s)
        runners.append(runner)
        return runner

    monkeypatch.setattr(main_module, "load_settings", lambda: settings)
    monkeypatch.setattr(main_module, "build_runner", fake_build_runner)
    return lambda: runners[-1]


def test_cli_help_does_not_need_configuration(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    assert "--mode" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--mode", "nope"],
        ["--mode", "single-game"],
        ["--mode", "backfill", "--game-id", GAME_1],
        ["--mode", "backfill", "--lookback-days", "3"],
        ["--mode", "backfill", "--as-of-date", "2026-12-01"],
        ["--mode", "incremental", "--as-of-date", "12/01/2026"],
        ["--mode", "discover", "--force-refresh"],
        ["--mode", "discover", "--max-games", "3"],
        ["--mode", "backfill", "--max-games", "0"],
        ["--mode", "backfill", "--max-games", "x"],
        ["--mode", "single-game", "--game-id", GAME_1, "--max-games", "2"],
        ["--mode", "single-game", "--game-id", "../etc"],
    ],
)
def test_cli_invalid_arguments(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        parse_options(argv)
    assert excinfo.value.code == 2


def test_cli_valid_arguments() -> None:
    args = parse_options(
        [
            "--mode",
            "incremental",
            "--lookback-days",
            "3",
            "--as-of-date",
            "2026-12-06",
            "--max-games",
            "5",
            "--dry-run",
            "--log-level",
            "DEBUG",
        ]
    )
    assert args.as_of_date == date(2026, 12, 6) and args.max_games == 5 and args.dry_run


def test_cli_missing_configuration(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def fail() -> Settings:
        raise ConfigurationError("Invalid configuration:\n  - BBS_API_KEY is required but missing or empty")

    monkeypatch.setattr(main_module, "load_settings", fail)
    assert main(["--mode", "discover"]) == EXIT_FATAL
    assert "BBS_API_KEY is required" in capsys.readouterr().err


def test_cli_discover_success_prints_summary(
    cli_env, mocked_api: responses.RequestsMock, capsys: pytest.CaptureFixture[str], settings: Settings
) -> None:
    register_matches(mocked_api)
    assert main(["--mode", "discover", "--season", "2026"]) == EXIT_SUCCESS
    out = capsys.readouterr().out
    assert "INGESTION RUN SUMMARY" in out and "Games discovered: 5" in out
    assert (settings.log_dir / "ingestion.log").exists()


def test_cli_partial_failure_exit_code(cli_env, mocked_api: responses.RequestsMock) -> None:
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    assert main(["--mode", "backfill"]) == EXIT_PARTIAL


def test_cli_locked_exit_code(cli_env, settings: Settings, make_runner: RunnerFactory) -> None:
    make_runner(settings).metadata.acquire_run_lock("other", FakeClock()(), timedelta(minutes=120))
    assert main(["--mode", "discover"]) == EXIT_LOCKED


def test_cli_logs_contain_no_secrets(
    cli_env, mocked_api: responses.RequestsMock, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    register_matches(mocked_api)
    register_standard_boxes(mocked_api)
    main(["--mode", "backfill", "--log-level", "DEBUG"])
    captured = capsys.readouterr()
    log_text = (settings.log_dir / "ingestion.log").read_text(encoding="utf-8")
    assert "api_request" in log_text and "game_published" in log_text
    for text in (log_text, captured.out, captured.err):
        assert TEST_API_KEY not in text
        assert "Authorization" not in text
    first = json.loads(log_text.splitlines()[0])
    assert {"timestamp", "level", "event", "run_id"} <= set(first)


def test_run_ingestion_closes_client(settings: Settings, make_runner: RunnerFactory, mocked_api) -> None:
    register_matches(mocked_api)
    runner = make_runner(settings)
    summary = run_ingestion(settings, RunOptions(mode=Mode.DISCOVER, season=2026), runner=runner)
    assert summary.exit_code == EXIT_SUCCESS
    assert summary.to_dict()["status"] == "SUCCESS"


def test_excluded_season_types_reported_and_skipped(
    tmp_path: Path, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    pages = [
        json.loads((Path(__file__).parent / "fixtures" / name).read_text(encoding="utf-8"))
        for name in ("matches_page_1.json", "matches_page_2.json")
    ]
    pages[1]["data"][1]["season_type"] = "Pre Season"  # GAME_5
    register_matches(mocked_api, pages)
    register_standard_boxes(mocked_api)
    runner = make_runner(make_settings(tmp_path, excluded_season_types=("Pre Season",)))
    summary = run(runner, Mode.BACKFILL)
    assert summary.games_selected == 4
    assert any("excluded from box-score extraction" in n for n in summary.notes)
    assert runner.metadata.get_game(GAME_5).status is GameStatus.PENDING  # discovered, kept, not extracted
    single = runner.run(RunOptions(mode=Mode.SINGLE_GAME, season=2026, game_id=GAME_5))
    assert single.games_succeeded == 1  # explicit single-game requests ignore the exclusion
    assert any("excluded from scheduled extraction" in n for n in single.notes)


# --------------------------------------------------------------------------- phase 1 closeout regressions


def load(name: str) -> dict:
    return json.loads((Path(__file__).parent / "fixtures" / name).read_text(encoding="utf-8"))


def preseason_pages() -> list[dict]:
    """GAME_4 and GAME_5 relabelled as preseason games."""
    pages = [load("matches_page_1.json"), load("matches_page_2.json")]
    for record in pages[1]["data"]:
        record["season_type"] = "Pre Season"
    return pages


def calls_for(rsps: responses.RequestsMock, game_id: str) -> int:
    return sum(1 for c in rsps.calls if box_url(game_id) in c.request.url)


def test_preseason_exclusion_across_all_modes(
    tmp_path: Path,
    make_runner: RunnerFactory,
    mocked_api: responses.RequestsMock,
    clock: FakeClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="ingestion")
    register_matches(mocked_api, preseason_pages())
    register_standard_boxes(mocked_api)
    mocked_api.replace(responses.GET, box_url(GAME_4), json=load("box_score_unavailable.json"))

    # Before the exclusion existed: GAME_5 (preseason) published, GAME_4 (preseason) awaiting data.
    before = make_runner(make_settings(tmp_path))
    run(before, Mode.BACKFILL)
    published_g5 = before.metadata.get_game(GAME_5)
    assert published_g5.status is GameStatus.SUCCESS
    assert before.metadata.get_game(GAME_4).status is GameStatus.AWAITING_DATA

    excluded = make_runner(make_settings(tmp_path, excluded_season_types=("Pre Season",)))
    clock.advance(3 * 24 * 3600)  # every retry is now due
    g4_calls, g5_calls = calls_for(mocked_api, GAME_4), calls_for(mocked_api, GAME_5)
    summaries = [
        run(excluded, Mode.BACKFILL),
        run(excluded, Mode.BACKFILL, force_refresh=True),
        run(excluded, Mode.INCREMENTAL, as_of_date=date(2026, 12, 9), lookback_days=30),
        run(excluded, Mode.INCREMENTAL, as_of_date=date(2026, 12, 9), lookback_days=30, force_refresh=True),
        run(excluded, Mode.RETRY_FAILED),
        run(excluded, Mode.RETRY_FAILED, force_refresh=True),
    ]
    assert calls_for(mocked_api, GAME_4) == g4_calls  # no API requests for excluded games in any mode
    assert calls_for(mocked_api, GAME_5) == g5_calls
    for summary in summaries:
        assert summary.games_excluded == 2
        assert any("excluded from box-score extraction" in n for n in summary.notes)
        assert "Games excluded by season type: 2" in summary.format()
    assert summaries[0].discovery["season_types"] == {"Regular Season": 3, "Pre Season": 2}  # still discovered
    assert any(getattr(r, "event", None) == "selection_excluded" for r in caplog.records)

    # Metadata and published data retained, historical statuses untouched.
    g4, g5 = excluded.metadata.get_game(GAME_4), excluded.metadata.get_game(GAME_5)
    assert g4.status is GameStatus.AWAITING_DATA and g4.match_json
    assert g5.status is GameStatus.SUCCESS and g5.normalized_file_path == published_g5.normalized_file_path
    assert excluded.storage.exists(g5.normalized_file_path)

    # Removing the setting makes the excluded games eligible again.
    reenabled = make_runner(make_settings(tmp_path))
    summary = run(reenabled, Mode.RETRY_FAILED)
    assert GAME_4 in {g for g in summary.awaiting_games}
    assert calls_for(mocked_api, GAME_4) == g4_calls + 1


def test_reordered_players_and_volatile_timestamps_create_no_new_version(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_box(mocked_api, GAME_1, "box_score_valid.json")
    runner = make_runner(settings)
    run(runner, Mode.SINGLE_GAME, game_id=GAME_1)

    payload = load("box_score_valid.json")
    payload["data"]["home"].reverse()
    payload["data"]["away"].reverse()
    payload["meta"]["box_last_updated_at"] = "2026-12-07T09:00:00.000Z"
    payload["meta"]["box_rows_revised"] = 4
    mocked_api.replace(responses.GET, box_url(GAME_1), json=payload)
    summary = run(runner, Mode.SINGLE_GAME, game_id=GAME_1)

    assert summary.games_unchanged == 1 and summary.games_updated == 0
    assert len(runner.metadata.list_versions(GAME_1)) == 1
    assert len(files(settings.normalized_dir)) == 1
    assert len(files(settings.raw_dir / "box_scores")) == 1  # same content hash -> same immutable object


def test_correction_removing_player_is_absent_from_current_version(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_box(mocked_api, GAME_1, "box_score_valid.json")
    runner = make_runner(settings)
    run(runner, Mode.SINGLE_GAME, game_id=GAME_1)
    old_location = runner.metadata.get_game(GAME_1).normalized_file_path

    corrected = load("box_score_valid.json")
    removed = next(p for p in corrected["data"]["home"] if p["points"] == 0)
    corrected["data"]["home"].remove(removed)
    corrected["meta"]["players_returned"] -= 1
    mocked_api.replace(responses.GET, box_url(GAME_1), json=corrected)
    summary = run(runner, Mode.SINGLE_GAME, game_id=GAME_1)

    assert summary.games_updated == 1
    game = runner.metadata.get_game(GAME_1)
    current_ids = {r["player_id"] for r in runner.storage.read_jsonl(game.normalized_file_path)}
    assert removed["player_id"] not in current_ids
    assert game.player_count == len(current_ids) == 15
    old_ids = {r["player_id"] for r in runner.storage.read_jsonl(old_location)}
    assert removed["player_id"] in old_ids  # historical version preserved, immutable
    assert len(runner.metadata.list_versions(GAME_1)) == 2


def test_final_score_change_reprocesses_and_keeps_published_version(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    register_box(mocked_api, GAME_1, "box_score_valid.json")
    for game in (GAME_2, GAME_3, GAME_4, GAME_5):
        register_box(mocked_api, game, "box_score_valid.json")
    runner = make_runner(settings)
    run(runner, Mode.BACKFILL)
    published = runner.metadata.get_game(GAME_1).normalized_file_path

    pages = [load("matches_page_1.json"), load("matches_page_2.json")]
    next(r for r in pages[0]["data"] if r["id"] == GAME_1)["score"]["home"] = "101"
    mocked_api.reset()
    register_matches(mocked_api, pages)
    register_box(mocked_api, GAME_1, "box_score_valid.json")  # unchanged box: player points still sum to 100
    summary = run(runner, Mode.BACKFILL)

    assert summary.selection_reasons == {"pending": 1}  # re-queued by the score change
    assert any("final-score changes" in n for n in summary.notes)
    game = runner.metadata.get_game(GAME_1)
    assert game.status is GameStatus.FAILED and "home_points_mismatch" in (game.last_error or "")
    assert game.normalized_file_path == published and runner.storage.exists(published)


@pytest.mark.parametrize("method", ["write_box_score_raw", "write_normalized"])
def test_storage_failure_never_publishes(
    method: str,
    settings: Settings,
    make_runner: RunnerFactory,
    mocked_api: responses.RequestsMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_matches(mocked_api)
    register_box(mocked_api, GAME_1, "box_score_valid.json")
    runner = make_runner(settings)

    def broken(*args, **kwargs):
        raise OSError("disk full (simulated)")

    monkeypatch.setattr(runner.storage, method, broken)
    summary = run(runner, Mode.SINGLE_GAME, game_id=GAME_1)
    assert summary.games_failed == 1 and summary.exit_code == EXIT_PARTIAL
    game = runner.metadata.get_game(GAME_1)
    assert game.status is GameStatus.FAILED and not game.has_published_version
    assert runner.metadata.list_versions(GAME_1) == []
    assert "write failed" in (game.last_error or "")


def test_crash_between_storage_and_metadata_publication_recovers(
    settings: Settings, make_runner: RunnerFactory, mocked_api: responses.RequestsMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_matches(mocked_api)
    register_box(mocked_api, GAME_1, "box_score_valid.json")
    runner = make_runner(settings)

    def crash(*args, **kwargs):
        raise KeyboardInterrupt  # process killed after files were written

    monkeypatch.setattr(runner.metadata, "record_success", crash)
    with pytest.raises(KeyboardInterrupt):
        run(runner, Mode.SINGLE_GAME, game_id=GAME_1)
    assert runner.metadata.get_lock_holder() is None  # lock released
    stuck = runner.metadata.get_game(GAME_1)
    assert stuck.status is GameStatus.PROCESSING and not stuck.has_published_version
    written = files(settings.normalized_dir)
    assert len(written) == 1  # file exists but is not published

    monkeypatch.undo()
    summary = run(runner, Mode.RETRY_FAILED)  # recovery marks it FAILED (due now); retry publishes it
    assert summary.selection_reasons == {"retry_failed": 1} and summary.games_succeeded == 1
    game = runner.metadata.get_game(GAME_1)
    assert game.status is GameStatus.SUCCESS and game.has_published_version
    assert files(settings.normalized_dir) == written  # re-used, not duplicated
    assert len(runner.metadata.list_versions(GAME_1)) == 1
    assert [a["outcome"] for a in runner.metadata.list_attempts(GAME_1)] == ["INTERRUPTED", "NEW"]
