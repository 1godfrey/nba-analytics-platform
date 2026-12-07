from __future__ import annotations

import copy
from typing import Any

import pytest

from ingestion.src.validate import (
    BoxScoreOutcome,
    parse_percentage,
    validate_box_score,
    validate_match_record,
)
from ingestion.tests.conftest import GAME_1, GAME_5, load_fixture, match_record, source_match


def codes(result: Any, attr: str = "errors") -> list[str]:
    return sorted(i.code for i in getattr(result, attr))


def valid_box() -> dict[str, Any]:
    return load_fixture("box_score_valid.json")


# --------------------------------------------------------------------------- matches


def test_valid_game_metadata() -> None:
    result = validate_match_record(match_record(GAME_1), 2026)
    assert result.is_valid
    assert result.match is not None
    assert result.match.home_score == 100 and result.match.away_score == 110
    assert result.warnings == []


def test_match_schema_errors() -> None:
    record = match_record(GAME_1)
    record["game_date"] = "not-a-date"
    del record["home"]
    result = validate_match_record(record, 2026)
    assert not result.is_valid
    assert set(codes(result)) == {"match_schema"}
    assert not validate_match_record(["not", "a", "dict"], 2026).is_valid


def test_unsafe_game_id_rejected() -> None:
    record = match_record(GAME_1)
    record["id"] = "../../etc/passwd"
    assert not validate_match_record(record, 2026).is_valid


def test_match_business_rules() -> None:
    record = match_record(GAME_1)
    record["season"] = 2025
    record["status"] = "in_progress"
    record["away"]["id"] = record["home"]["id"]
    record["match_id"] = "something-else"
    result = validate_match_record(record, 2026)
    assert codes(result) == ["season_mismatch", "teams_not_distinct", "unexpected_status"]
    assert "match_id_differs" in codes(result, "warnings")


def test_season_as_string_is_not_coerced() -> None:
    record = match_record(GAME_1)
    record["season"] = "2026"
    assert not validate_match_record(record, 2026).is_valid


def test_missing_scores_and_season_type_are_warnings() -> None:
    record = match_record(GAME_5)
    record["score"] = {"home": None, "away": None}
    record["season_type"] = None
    result = validate_match_record(record, 2026)
    assert result.is_valid
    assert codes(result, "warnings") == ["final_score_missing", "season_type_unknown"]
    assert result.match is not None and result.match.season_type_or_unknown == "unknown"


def test_invalid_score_string_is_schema_error() -> None:
    record = match_record(GAME_1)
    record["score"] = {"home": "one hundred", "away": "110"}
    assert codes(validate_match_record(record, 2026)) == ["match_schema"]
    record["score"] = {"home": True, "away": "110"}
    assert codes(validate_match_record(record, 2026)) == ["match_schema"]


# --------------------------------------------------------------------------- box scores


def test_valid_box_score() -> None:
    result = validate_box_score(valid_box(), source_match())
    assert result.outcome is BoxScoreOutcome.VALID, result.errors
    assert result.player_count == 16
    assert result.errors == []
    assert result.warnings == []  # team totals in archive_stats reconcile too


def test_unavailable_box_score() -> None:
    result = validate_box_score(load_fixture("box_score_unavailable.json"), source_match())
    assert result.outcome is BoxScoreOutcome.UNAVAILABLE
    assert result.errors == []


def test_unavailable_flag_with_players_is_invalid() -> None:
    payload = valid_box()
    payload["meta"]["box_available"] = False
    result = validate_box_score(payload, source_match())
    assert codes(result) == ["unavailable_box_with_players"]


def test_empty_arrays_with_box_available_true() -> None:
    payload = load_fixture("box_score_unavailable.json")
    payload["meta"]["box_available"] = True
    result = validate_box_score(payload, source_match())
    assert result.outcome is BoxScoreOutcome.INVALID
    assert codes(result) == ["empty_team_players", "empty_team_players"]


def test_envelope_schema_errors() -> None:
    assert codes(validate_box_score(["x"], source_match())) == ["box_schema"]
    assert codes(validate_box_score({"data": {}}, source_match()))[0] == "box_schema"
    payload = valid_box()
    payload["meta"]["box_available"] = "yes"
    assert "box_schema" in codes(validate_box_score(payload, source_match()))


def test_missing_required_stat() -> None:
    result = validate_box_score(load_fixture("box_score_missing_stat.json"), source_match())
    assert result.outcome is BoxScoreOutcome.INVALID
    issue = next(i for i in result.errors if i.code == "missing_required_stat")
    assert issue.field == "steals" and issue.side == "home"
    # Points reconciliation is skipped for a side with schema errors (sum would be meaningless).
    assert "home_points_mismatch" not in codes(result)


def test_null_required_stat() -> None:
    payload = valid_box()
    payload["data"]["away"][0]["blocks"] = None
    assert codes(validate_box_score(payload, source_match())) == ["null_required_stat"]


def test_string_counting_stat_not_coerced() -> None:
    payload = valid_box()
    payload["data"]["away"][0]["assists"] = "6"
    assert codes(validate_box_score(payload, source_match())) == ["invalid_field_type"]


@pytest.mark.parametrize("bad_id", [None, "", "   ", 123])
def test_invalid_player_id(bad_id: Any) -> None:
    payload = valid_box()
    payload["data"]["home"][0]["player_id"] = bad_id
    assert "invalid_player_id" in codes(validate_box_score(payload, source_match()))


def test_missing_player_name_and_non_object_row() -> None:
    payload = valid_box()
    payload["data"]["home"][1]["name"] = ""
    payload["data"]["away"].append("garbage")
    result = validate_box_score(payload, source_match())
    assert "missing_player_name" in codes(result)
    assert "player_schema" in codes(result)


def test_duplicate_player_ids() -> None:
    result = validate_box_score(load_fixture("box_score_duplicate_player.json"), source_match())
    assert "duplicate_player_id" in codes(result)


def test_player_in_both_team_arrays() -> None:
    payload = valid_box()
    moved = copy.deepcopy(payload["data"]["home"][7])
    payload["data"]["away"][7]["player_id"] = moved["player_id"]
    assert "player_in_both_teams" in codes(validate_box_score(payload, source_match()))


def test_negative_counting_statistic() -> None:
    payload = valid_box()
    payload["data"]["home"][0]["turnovers"] = -1
    assert codes(validate_box_score(payload, source_match())) == ["negative_stat"]


def test_negative_plus_minus_is_valid() -> None:
    payload = valid_box()
    assert payload["data"]["home"][0]["plus_minus"] < 0
    assert validate_box_score(payload, source_match()).is_valid


def test_nullable_starter_and_optional_fields() -> None:
    payload = valid_box()
    player = payload["data"]["away"][0]
    player["starter"] = None
    for optional in ("plus_minus", "fouls", "offensive_rebounds", "defensive_rebounds", "minutes"):
        player[optional] = None
    del player["free_throw_pct"]
    assert validate_box_score(payload, source_match()).is_valid


def test_makes_exceed_attempts() -> None:
    payload = valid_box()
    player = payload["data"]["home"][0]
    player["free_throws_attempted"] = 1  # made = 2
    player["free_throw_pct"] = None
    assert codes(validate_box_score(payload, source_match())) == ["makes_exceed_attempts"]


def test_three_pointers_exceed_field_goals() -> None:
    payload = valid_box()
    player = payload["data"]["home"][0]
    player["field_goals_made"] = 3  # 3PM = 4
    player["points"] = 2 * 3 + 4 + 2
    player["field_goal_pct"] = None
    result = validate_box_score(payload, source_match())
    assert "three_pointers_exceed_field_goals" in codes(result)


def test_invalid_percentage() -> None:
    payload = valid_box()
    payload["data"]["home"][0]["field_goal_pct"] = "1.5"
    payload["data"]["home"][1]["three_point_pct"] = "abc"
    assert codes(validate_box_score(payload, source_match())) == ["invalid_percentage", "invalid_percentage"]


def test_parse_percentage() -> None:
    assert parse_percentage("0.4762") == pytest.approx(0.4762)
    assert parse_percentage(1) == 1.0
    assert parse_percentage(None) is None
    for bad in (True, "-0.1", "x", 2):
        with pytest.raises(ValueError):
            parse_percentage(bad)


def test_players_returned_mismatch() -> None:
    payload = valid_box()
    payload["meta"]["players_returned"] = 20
    assert codes(validate_box_score(payload, source_match())) == ["players_returned_mismatch"]


def test_players_returned_absent_is_allowed() -> None:
    payload = valid_box()
    del payload["meta"]["players_returned"]
    assert validate_box_score(payload, source_match()).is_valid


def test_unassigned_players_detected() -> None:
    payload = valid_box()
    payload["meta"]["players_unassigned"] = 2
    assert "unassigned_players" in codes(validate_box_score(payload, source_match()))


def test_points_reconciliation_success() -> None:
    result = validate_box_score(valid_box(), source_match())
    assert sum(p.points for p in result.home_players) == 100
    assert sum(p.points for p in result.away_players) == 110


def test_home_points_mismatch() -> None:
    result = validate_box_score(load_fixture("box_score_invalid_points.json"), source_match())
    assert codes(result) == ["home_points_mismatch"]


def test_away_points_mismatch() -> None:
    match = source_match(score={"home": "100", "away": "111"})
    result = validate_box_score(valid_box(), match)
    assert codes(result) == ["away_points_mismatch"]


def test_swapped_orientation_is_not_auto_corrected() -> None:
    match = source_match(score={"home": "110", "away": "100"})
    result = validate_box_score(valid_box(), match)
    assert codes(result) == ["away_points_mismatch", "home_points_mismatch"]


def test_missing_final_scores() -> None:
    match = source_match(score=None)
    assert codes(validate_box_score(valid_box(), match)) == ["missing_final_score"]


def test_team_total_mismatch_is_warning_only() -> None:
    record = match_record(GAME_1)
    record["archive_stats"]["home"]["ast"] += 3
    from ingestion.src.models import SourceMatch

    result = validate_box_score(valid_box(), SourceMatch.model_validate(record))
    assert result.is_valid
    assert codes(result, "warnings") == ["team_total_mismatch"]


def test_zero_point_player_with_positive_time_retained() -> None:
    result = validate_box_score(valid_box(), source_match())
    zero_point = [p for p in result.home_players if p.points == 0]
    assert zero_point and zero_point[0].seconds_played and zero_point[0].seconds_played > 0
    assert result.is_valid


def test_zero_second_player_is_valid() -> None:
    result = validate_box_score(load_fixture("box_score_zero_minutes.json"), source_match())
    assert result.is_valid
    assert any(p.seconds_played == 0 for p in result.home_players)
    assert result.warnings == []


def test_null_seconds_played_flags_unknown_participation() -> None:
    payload = valid_box()
    payload["data"]["home"][0]["seconds_played"] = None
    result = validate_box_score(payload, source_match())
    assert result.is_valid
    assert codes(result, "warnings") == ["unknown_participation"]


def test_zero_seconds_with_nonzero_stats_flagged() -> None:
    payload = valid_box()
    payload["data"]["home"][0]["seconds_played"] = 0
    result = validate_box_score(payload, source_match())
    assert result.is_valid
    assert codes(result, "warnings") == ["zero_seconds_with_stats"]


def test_component_consistency_warnings() -> None:
    payload = valid_box()
    payload["data"]["home"][0]["offensive_rebounds"] = 2  # 2 + 3 != 3
    payload["data"]["away"][0]["free_throws_made"] = 4  # points no longer 2*FGM+3PM+FTM
    result = validate_box_score(payload, source_match())
    assert set(codes(result, "warnings")) >= {"rebound_components_mismatch", "points_components_mismatch"}


def test_diagnostics_and_summary() -> None:
    result = validate_box_score(load_fixture("box_score_duplicate_player.json"), source_match())
    diag = result.diagnostics()
    assert diag["outcome"] == "INVALID"
    assert diag["errors"][0]["code"] == "duplicate_player_id"
    assert "duplicate_player_id" in result.error_summary()
