from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from ingestion.src.models import REQUIRED_STATS, NormalizedPlayerGame, ParticipationStatus
from ingestion.src.transform import TransformError, normalize_box_score, participation_status
from ingestion.src.validate import validate_box_score
from ingestion.tests.conftest import GAME_1, load_fixture, source_match

EXTRACTED = datetime(2026, 12, 6, 11, 0, 0, 123000, tzinfo=UTC)
RUN_ID = "11111111-2222-4333-8444-555555555555"


def normalized(fixture: str = "box_score_valid.json", **match_overrides) -> list[dict]:
    match = source_match(GAME_1, **match_overrides)
    validation = validate_box_score(load_fixture(fixture), match)
    return normalize_box_score(match, validation, extracted_at=EXTRACTED, run_id=RUN_ID)


def test_flattens_home_and_away_arrays() -> None:
    rows = normalized()
    assert len(rows) == 16
    assert sum(r["is_home"] for r in rows) == 8
    assert rows[0]["is_home"] is True and rows[-1]["is_home"] is False


def test_game_and_player_ids_assigned() -> None:
    rows = normalized()
    payload = load_fixture("box_score_valid.json")
    source_ids = {p["player_id"] for side in ("home", "away") for p in payload["data"][side]}
    assert {r["player_id"] for r in rows} == source_ids
    assert {r["game_id"] for r in rows} == {GAME_1}


def test_team_and_opponent_attribution() -> None:
    match = source_match(GAME_1)
    rows = normalized()
    home_row = next(r for r in rows if r["is_home"])
    away_row = next(r for r in rows if not r["is_home"])
    assert home_row["team_id"] == match.home.id and home_row["opponent_team_id"] == match.away.id
    assert home_row["team_abbreviation"] == "TVC" and home_row["opponent_team_abbreviation"] == "MKR"
    assert away_row["team_id"] == match.away.id and away_row["opponent_team_id"] == match.home.id
    assert away_row["team_name"] == "Mockton Rivers" and away_row["opponent_team_name"] == "Testville Comets"


def test_numeric_string_conversion() -> None:
    row = next(r for r in normalized() if r["field_goals_attempted"] == 21)
    assert row["field_goal_pct"] == pytest.approx(0.4762)
    assert isinstance(row["field_goal_pct"], float)
    zero_attempts = next(r for r in normalized() if r["three_pointers_attempted"] == 0)
    assert zero_attempts["three_point_pct"] is None  # null stays null, not 0


def test_utc_timestamp_formatting() -> None:
    row = normalized()[0]
    assert row["extracted_at"] == "2026-12-06T11:00:00.123Z"
    assert row["source_first_written_at"] == "2026-12-06T05:21:20.608Z"
    assert row["source_last_updated_at"] == "2026-12-06T05:21:21.100Z"
    assert row["ingestion_run_id"] == RUN_ID
    assert row["schema_version"] == "1"


def test_non_utc_extraction_time_converted() -> None:
    match = source_match(GAME_1)
    validation = validate_box_score(load_fixture("box_score_valid.json"), match)
    chicago_like = EXTRACTED.astimezone(timezone(timedelta(hours=-6)))
    rows = normalize_box_score(match, validation, extracted_at=chicago_like, run_id=RUN_ID)
    assert rows[0]["extracted_at"] == "2026-12-06T11:00:00.123Z"


def test_participation_status() -> None:
    assert participation_status(1) is ParticipationStatus.PLAYED
    assert participation_status(0) is ParticipationStatus.DID_NOT_PLAY
    assert participation_status(None) is ParticipationStatus.UNKNOWN
    rows = normalized("box_score_zero_minutes.json")
    statuses = {r["player_name"]: r["participation_status"] for r in rows}
    assert statuses["Synthetic Home Player 9"] == "DID_NOT_PLAY"
    assert statuses["Synthetic Home Player 8"] == "PLAYED"  # zero points but played: retained


def test_nullable_optional_fields() -> None:
    payload = load_fixture("box_score_valid.json")
    player = payload["data"]["away"][0]
    for field_name in ("starter", "plus_minus", "fouls", "seconds_played", "minutes"):
        player[field_name] = None
    match = source_match(GAME_1)
    rows = normalize_box_score(match, validate_box_score(payload, match), extracted_at=EXTRACTED, run_id=RUN_ID)
    row = next(r for r in rows if r["player_id"] == player["player_id"])
    assert row["starter"] is None and row["plus_minus"] is None and row["seconds_played"] is None
    assert row["participation_status"] == "UNKNOWN"


def test_required_statistics_preserved() -> None:
    payload = load_fixture("box_score_valid.json")
    source = {p["player_id"]: p for side in ("home", "away") for p in payload["data"][side]}
    for row in normalized():
        for stat in REQUIRED_STATS:
            assert row[stat] == source[row["player_id"]][stat]


def test_unique_player_game_keys_and_schema() -> None:
    rows = normalized()
    keys = [(r["game_id"], r["player_id"]) for r in rows]
    assert len(keys) == len(set(keys))
    for row in rows:
        NormalizedPlayerGame.model_validate(row)  # round-trips through the output schema


def test_unknown_season_type() -> None:
    rows = normalized(season_type=None)
    assert {r["season_type"] for r in rows} == {"unknown"}


def test_refuses_invalid_box_score() -> None:
    match = source_match(GAME_1)
    validation = validate_box_score(load_fixture("box_score_invalid_points.json"), match)
    with pytest.raises(TransformError):
        normalize_box_score(match, validation, extracted_at=EXTRACTED, run_id=RUN_ID)
