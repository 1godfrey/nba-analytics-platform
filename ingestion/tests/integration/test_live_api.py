"""Opt-in live tests against the real BBS API.

Run explicitly (they are deselected by default via ``-m "not integration"``)::

    python -m pytest ingestion/tests/integration -m integration -v

Request budget (worst case, no retries): about 18 requests in total.

    Test 1  schema inspection          1  (/v1/matches limit=1)
    Test 2  pagination                 2  (two limit=5 pages)
    Test 3  known box score            2  (box + 1 discovery page for the current score)
    Test 4  small end-to-end backfill  ~8 (5 discovery pages at limit=100 + up to 3 box scores)
    Test 5  idempotency                ~5 (single-game discovery stops early + 2 box scores)

The tests write only to pytest temporary directories (never ``data/``), use their own
temporary SQLite database, and make no AWS calls. They are skipped when no
``BBS_API_KEY`` is available (from the environment or the repository ``.env``).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from ingestion.src.api_client import BBSApiClient, InMemoryRequestBudget
from ingestion.src.config import Settings, load_settings
from ingestion.src.exceptions import ConfigurationError
from ingestion.src.extract import BOX_SCORE_PATH, MATCHES_PATH, discover_games
from ingestion.src.main import EXIT_BUDGET_EXHAUSTED, EXIT_FATAL, RunOptions, build_runner
from ingestion.src.models import REQUIRED_STATS, AttemptOutcome, GameStatus, Mode
from ingestion.src.validate import BoxScoreOutcome, validate_box_score

pytestmark = pytest.mark.integration

KNOWN_GAME_ID = "03b3ec17-146c-4bf0-923a-202bc8153ce6"
LIVE_TEST_REQUEST_CAP = 25  # hard ceiling per test session via the in-memory budget below


@pytest.fixture(scope="module")
def live_settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        pytest.skip(f"Live API configuration unavailable: {exc}")
    root = tmp_path_factory.mktemp("live")
    return replace(
        settings,
        project_root=root,
        raw_dir=root / "data" / "raw",
        normalized_dir=root / "data" / "normalized",
        quarantine_dir=root / "data" / "quarantine",
        metadata_db_path=root / "data" / "metadata" / "ingestion.db",
        log_dir=root / "logs",
        daily_request_budget=LIVE_TEST_REQUEST_CAP,
    )


@pytest.fixture(scope="module")
def live_client(live_settings: Settings) -> Iterator[BBSApiClient]:
    client = BBSApiClient(live_settings, InMemoryRequestBudget(LIVE_TEST_REQUEST_CAP))
    yield client
    client.close()


def matches_params(settings: Settings, limit: int, offset: int) -> dict[str, object]:
    return {"league": "nba", "season": str(settings.season), "status": "finished", "limit": limit, "offset": offset}


def test_1_authentication_and_schema(live_client: BBSApiClient, live_settings: Settings) -> None:
    response = live_client.get_json(MATCHES_PATH, matches_params(live_settings, 1, 0))
    assert response.status_code == 200
    body = response.payload
    assert set(body["pagination"]) >= {"total", "limit", "offset"}
    assert body["pagination"]["total"] > 0
    game = body["data"][0]
    for field in ("id", "season", "game_date", "kickoff_utc", "status", "home", "away", "score"):
        assert field in game, f"field {field!r} missing from live match schema"
    assert {"id", "name", "short_name"} <= set(game["home"])
    assert {"home", "away"} <= set(game["score"])
    assert game["season"] == live_settings.season
    print("\nLIVE SCHEMA match keys:", sorted(game))
    print("LIVE SCHEMA pagination:", body["pagination"])
    print("LIVE SCHEMA score types:", {k: type(v).__name__ for k, v in game["score"].items()})


def test_2_replacement_endpoint_pagination(live_client: BBSApiClient, live_settings: Settings) -> None:
    first = live_client.get_json(MATCHES_PATH, matches_params(live_settings, 5, 0)).payload
    second = live_client.get_json(MATCHES_PATH, matches_params(live_settings, 5, 5)).payload
    assert first["pagination"]["offset"] == 0 and second["pagination"]["offset"] == 5
    assert first["pagination"]["limit"] == 5 and second["pagination"]["limit"] == 5
    ids_1 = {g["id"] for g in first["data"]}
    ids_2 = {g["id"] for g in second["data"]}
    assert len(ids_1) == 5 and len(ids_2) == 5
    assert ids_1.isdisjoint(ids_2)
    for game in first["data"] + second["data"]:
        assert game["season"] == live_settings.season
        assert game["status"] == "finished"
    # Total can legitimately change between requests (new games); report it rather than fail.
    if first["pagination"]["total"] != second["pagination"]["total"]:
        print("\nNOTE: total changed between pages:", first["pagination"]["total"], second["pagination"]["total"])


def test_3_known_game_box_score(live_client: BBSApiClient, live_settings: Settings) -> None:
    discovery = discover_games(
        live_client,
        live_settings.season,
        page_size=100,
        include_sport_param=live_settings.include_sport_param,
        stop_when=lambda m: m.id == KNOWN_GAME_ID,
    )
    match = next((g for g in discovery.games if g.id == KNOWN_GAME_ID), None)
    assert match is not None, "known game not found in the first discovery page(s)"
    response = live_client.get_json(BOX_SCORE_PATH.format(game_id=KNOWN_GAME_ID))
    assert response.status_code == 200
    payload = response.payload
    assert payload["meta"]["box_available"] is True
    assert payload["data"]["home"] and payload["data"]["away"]
    for side in ("home", "away"):
        for player in payload["data"][side]:
            for stat in REQUIRED_STATS:
                assert player.get(stat) is not None
    validation = validate_box_score(payload, match)
    assert validation.outcome is BoxScoreOutcome.VALID, validation.diagnostics()
    ids = [p.player_id for p in validation.home_players + validation.away_players]
    assert len(ids) == len(set(ids))
    print(
        f"\nKNOWN GAME: players={len(ids)} home_pts={sum(p.points for p in validation.home_players)} "
        f"(score {match.home_score}) away_pts={sum(p.points for p in validation.away_players)} "
        f"(score {match.away_score}) warnings={[w.code for w in validation.warnings]}"
    )


def test_4_small_end_to_end_backfill(live_settings: Settings) -> None:
    runner = build_runner(replace(live_settings, page_size=100))
    try:
        summary = runner.run(RunOptions(mode=Mode.BACKFILL, season=live_settings.season, max_games=3))
        # Backfill processes the oldest games first; those may legitimately have no box score yet.
        # Guarantee that a known-available game also completes end to end in the same database
        # (metadata is already stored, so this costs exactly one box-score request).
        known = runner.run(RunOptions(mode=Mode.SINGLE_GAME, season=live_settings.season, game_id=KNOWN_GAME_ID))
    finally:
        runner.client.close()
    print("\n" + summary.format() + "\n\n" + known.format())
    for game_id in summary.awaiting_games:
        record = runner.metadata.get_game(game_id)
        print(f"AWAITING_DATA: {game_id} game_date={record.game_date} season_type={record.season_type}")
    assert summary.exit_code not in (EXIT_FATAL, EXIT_BUDGET_EXHAUSTED), summary.error
    assert summary.games_discovered > 0
    assert summary.games_selected == 3
    assert summary.games_succeeded + summary.games_awaiting_data + summary.games_failed == 3
    for game_id in summary.awaiting_games:
        assert runner.metadata.get_game(game_id).status is GameStatus.AWAITING_DATA
    assert known.games_succeeded == 1 and known.api_requests == 1, known.error
    statuses = runner.metadata.status_counts(live_settings.season)
    assert statuses.get("SUCCESS", 0) >= 1
    assert list((live_settings.raw_dir / "matches").rglob("page_*.json"))
    assert list((live_settings.raw_dir / "box_scores").rglob("payload_*.json"))
    normalized = list(live_settings.normalized_dir.rglob("version_*.jsonl"))
    assert normalized
    row = json.loads(normalized[0].read_text(encoding="utf-8").splitlines()[0])
    assert row["schema_version"] == "1" and row["game_id"] and row["player_id"]
    assert runner.metadata.get_run(summary.run_id)["status"] in ("SUCCESS", "PARTIAL")


def test_5_idempotency_single_game(live_settings: Settings, tmp_path: Path) -> None:
    settings = replace(
        live_settings,
        page_size=100,
        project_root=tmp_path,
        raw_dir=tmp_path / "raw",
        normalized_dir=tmp_path / "normalized",
        quarantine_dir=tmp_path / "quarantine",
        metadata_db_path=tmp_path / "meta.db",
        log_dir=tmp_path / "logs",
    )
    runner = build_runner(settings)
    options = RunOptions(mode=Mode.SINGLE_GAME, season=settings.season, game_id=KNOWN_GAME_ID)
    try:
        first = runner.run(options)
        second = runner.run(options)
    finally:
        runner.client.close()
    print("\nFIRST:\n" + first.format() + "\nSECOND:\n" + second.format())
    assert first.games_succeeded == 1
    assert len(runner.metadata.list_games()) == 1
    attempts = runner.metadata.list_attempts(KNOWN_GAME_ID)
    assert len(attempts) == 2
    versions = runner.metadata.list_versions(KNOWN_GAME_ID)
    if attempts[1]["outcome"] == AttemptOutcome.UPDATED.value:
        print("SOURCE REVISION detected between requests; recorded as a new version (not a duplicate).")
        assert len(versions) == 2
    else:
        assert attempts[1]["outcome"] == AttemptOutcome.UNCHANGED.value
        assert len(versions) == 1
        assert len(list((tmp_path / "raw" / "box_scores").rglob("payload_*.json"))) == 1
        assert len(list((tmp_path / "normalized").rglob("version_*.jsonl"))) == 1
    game = runner.metadata.get_game(KNOWN_GAME_ID)
    assert game.status is GameStatus.SUCCESS
    rows = runner.storage.read_jsonl(game.normalized_file_path)
    keys = [(r["game_id"], r["player_id"]) for r in rows]
    assert len(keys) == len(set(keys))
