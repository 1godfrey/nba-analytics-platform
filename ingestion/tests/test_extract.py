from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

import pytest
import responses

from ingestion.src.api_client import BBSApiClient
from ingestion.src.config import Settings
from ingestion.src.exceptions import ApiResponseError, PaginationError
from ingestion.src.extract import (
    discover_games,
    fetch_box_score,
    incremental_window,
    select_games,
)
from ingestion.src.metadata import GameRecord
from ingestion.src.models import GameStatus, Mode
from ingestion.tests.conftest import (
    ALL_GAMES,
    GAME_1,
    GAME_2,
    GAME_4,
    MATCHES_URL,
    load_fixture,
    register_box,
    register_matches,
)

ClientFactory = Callable[..., BBSApiClient]
NOW = datetime(2026, 12, 6, 11, 0, tzinfo=UTC)


def page(records: list[dict], total: int, offset: int, limit: int = 3) -> dict:
    return {"data": records, "pagination": {"total": total, "limit": limit, "offset": offset}, "meta": {}}


def records() -> list[dict]:
    return load_fixture("matches_page_1.json")["data"] + load_fixture("matches_page_2.json")["data"]


# --------------------------------------------------------------------------- discovery


def test_single_page_discovery(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api, [page(records()[:2], total=2, offset=0)])
    result = discover_games(make_client(settings), 2026, page_size=3)
    assert {g.id for g in result.games} == {ALL_GAMES[0], ALL_GAMES[1]}
    assert result.complete
    assert len(result.pages) == 1
    params = mocked_api.calls[0].request.params
    assert params == {
        "sport": "basketball",
        "league": "nba",
        "season": "2026",
        "status": "finished",
        "limit": "3",
        "offset": "0",
    }


def test_multi_page_discovery_with_final_partial_page(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api)
    result = discover_games(make_client(settings), 2026, page_size=3)
    assert {g.id for g in result.games} == set(ALL_GAMES)
    assert result.total_reported == 5
    assert result.records_received == 5
    assert [p.offset for p in result.pages] == [0, 3]
    assert result.duplicate_count == 0
    assert result.date_range() == (date(2026, 11, 20), date(2026, 12, 5))
    assert result.season_type_distribution() == {"Regular Season": 5}
    # Sorted by game_date ascending.
    assert result.games[0].game_date <= result.games[-1].game_date
    assert result.games[0].home_score == 100  # numeric string converted explicitly


def test_sport_param_can_be_disabled(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    register_matches(mocked_api, [load_fixture("matches_empty.json")])
    discover_games(make_client(settings), 2026, page_size=3, include_sport_param=False)
    assert "sport" not in mocked_api.calls[0].request.params


def test_empty_result_set(settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock) -> None:
    register_matches(mocked_api, [load_fixture("matches_empty.json")])
    result = discover_games(make_client(settings), 2026, page_size=3)
    assert result.games == []
    assert result.complete
    assert result.date_range() is None


def test_duplicate_ids_across_pages(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    recs = records()
    # A new game was inserted at the front mid-walk: page 2 repeats the last game of page 1.
    register_matches(mocked_api, [page(recs[:3], 6, 0), page([recs[2], recs[3], recs[4]], 6, 3)])
    result = discover_games(make_client(settings), 2026, page_size=3)
    assert len(result.games) == 5
    assert result.duplicate_count == 1
    assert result.conflicting_duplicates == []
    assert any(w.code == "pagination_total_changed" for w in result.warnings) is False


def test_duplicate_ids_within_page_and_conflict(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    recs = records()
    changed = copy.deepcopy(recs[0])
    changed["score"]["home"] = "101"
    register_matches(mocked_api, [page([recs[0], changed, recs[1]], 3, 0)])
    result = discover_games(make_client(settings), 2026, page_size=3)
    assert len(result.games) == 2
    assert result.duplicate_count == 1
    assert result.conflicting_duplicates == [GAME_1]


def test_repeated_page_detected(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    recs = records()
    register_matches(mocked_api, [page(recs[:3], 9, 0), page(recs[:3], 9, 3)])
    with pytest.raises(PaginationError, match="Repeated page"):
        discover_games(make_client(settings), 2026, page_size=3)


def test_offset_not_advancing_detected(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    recs = records()
    mocked_api.add(responses.GET, MATCHES_URL, json=page(recs[:3], 9, 0))
    # Server ignores the requested offset and keeps answering offset 0.
    with pytest.raises(PaginationError, match="did not advance"):
        discover_games(make_client(settings), 2026, page_size=3)


def test_empty_page_before_expected_end(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    recs = records()
    register_matches(mocked_api, [page(recs[:3], 10, 0), page([], 10, 3)])
    with pytest.raises(PaginationError, match="Empty page"):
        discover_games(make_client(settings), 2026, page_size=3)


def test_total_change_is_reported(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    recs = records()
    register_matches(mocked_api, [page(recs[:3], 5, 0), page(recs[3:], 4, 3)])
    result = discover_games(make_client(settings), 2026, page_size=3)
    assert any(w.code == "pagination_total_changed" for w in result.warnings)


def test_unexpected_envelope(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(responses.GET, MATCHES_URL, json={"data": "nope"})
    with pytest.raises(ApiResponseError):
        discover_games(make_client(settings), 2026, page_size=3)


def test_incorrect_season_and_status_rejected(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    recs = records()
    wrong_season = copy.deepcopy(recs[0])
    wrong_season["season"] = 2025
    scheduled = copy.deepcopy(recs[1])
    scheduled["status"] = "scheduled"
    register_matches(mocked_api, [page([wrong_season, scheduled, recs[2]], 3, 0)])
    result = discover_games(make_client(settings), 2026, page_size=3)
    assert [g.id for g in result.games] == [recs[2]["id"]]
    codes = sorted(i.code for r in result.rejected for i in r.issues)
    assert codes == ["season_mismatch", "unexpected_status"]


def test_stop_when_found(settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock) -> None:
    register_matches(mocked_api)
    result = discover_games(make_client(settings), 2026, page_size=3, stop_when=lambda m: m.id == GAME_2)
    assert len(mocked_api.calls) == 1
    assert not result.complete
    assert GAME_2 in {g.id for g in result.games}


# --------------------------------------------------------------------------- box scores


def test_successful_box_score_extraction(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    register_box(mocked_api, GAME_1, "box_score_valid.json")
    fetch = fetch_box_score(make_client(settings), GAME_1, NOW)
    assert fetch.status_code == 200
    assert len(fetch.payload["data"]["home"]) == 8
    assert fetch.fetched_at == NOW


def test_unavailable_box_score_extraction(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    register_box(mocked_api, GAME_1, "box_score_unavailable.json")
    fetch = fetch_box_score(make_client(settings), GAME_1, NOW)
    assert fetch.payload["meta"]["box_available"] is False


# --------------------------------------------------------------------------- selection


def rec(game_id: str, game_date: date, status: GameStatus, next_retry: datetime | None = None) -> GameRecord:
    return GameRecord(game_id, game_date, 2026, "Regular Season", status, next_retry_at=next_retry)


def test_incremental_window_boundaries() -> None:
    assert incremental_window(date(2026, 12, 6), 7) == (date(2026, 11, 29), date(2026, 12, 5))
    with pytest.raises(ValueError):
        incremental_window(date(2026, 12, 6), 0)


def test_incremental_selection_window_and_boundaries() -> None:
    as_of = date(2026, 12, 6)
    records_ = [
        rec("in-first", date(2026, 11, 29), GameStatus.SUCCESS),  # first day of window
        rec("in-last", date(2026, 12, 5), GameStatus.PENDING),  # last day of window
        rec("before", date(2026, 11, 28), GameStatus.SUCCESS),  # just outside -> not rechecked
        rec("today", date(2026, 12, 6), GameStatus.PENDING),  # execution date excluded
        rec("future", date(2026, 12, 8), GameStatus.PENDING),
    ]
    chosen = select_games(Mode.INCREMENTAL, records_, now=NOW, as_of=as_of, lookback_days=7)
    assert [(s.game_id, s.reason) for s in chosen] == [("in-last", "window_new"), ("in-first", "window_recheck")]


def test_incremental_includes_pending_and_due_unavailable_outside_window() -> None:
    as_of = date(2026, 12, 6)
    records_ = [
        rec("old-pending", date(2026, 10, 25), GameStatus.PENDING),
        rec("old-awaiting-due", date(2026, 11, 1), GameStatus.AWAITING_DATA, NOW - timedelta(hours=1)),
        rec("old-awaiting-not-due", date(2026, 11, 2), GameStatus.AWAITING_DATA, NOW + timedelta(hours=5)),
        rec("old-failed-due", date(2026, 11, 3), GameStatus.FAILED),
        rec("old-success", date(2026, 11, 4), GameStatus.SUCCESS),
        rec("window", date(2026, 12, 1), GameStatus.SUCCESS),
        rec("window-awaiting-not-due", date(2026, 12, 2), GameStatus.AWAITING_DATA, NOW + timedelta(hours=5)),
    ]
    chosen = select_games(Mode.INCREMENTAL, records_, now=NOW, as_of=as_of)
    assert [s.game_id for s in chosen] == ["window", "old-awaiting-due", "old-failed-due", "old-pending"]
    forced = select_games(Mode.INCREMENTAL, records_, now=NOW, as_of=as_of, force_refresh=True)
    assert {"old-awaiting-not-due", "window-awaiting-not-due"} <= {s.game_id for s in forced}
    assert "old-success" not in {s.game_id for s in forced}


def test_incremental_requires_as_of() -> None:
    with pytest.raises(ValueError):
        select_games(Mode.INCREMENTAL, [rec("a", date(2026, 12, 1), GameStatus.PENDING)], now=NOW)


def test_backfill_skips_successful_games_and_respects_schedule() -> None:
    records_ = [
        rec("success", date(2026, 11, 1), GameStatus.SUCCESS),
        rec("pending", date(2026, 11, 3), GameStatus.PENDING),
        rec("failed-due", date(2026, 11, 2), GameStatus.FAILED, NOW - timedelta(minutes=1)),
        rec("awaiting-later", date(2026, 11, 4), GameStatus.AWAITING_DATA, NOW + timedelta(hours=1)),
    ]
    chosen = select_games(Mode.BACKFILL, records_, now=NOW)
    assert [s.game_id for s in chosen] == ["failed-due", "pending"]  # oldest first


def test_backfill_force_refresh_selects_everything() -> None:
    records_ = [rec("success", date(2026, 11, 1), GameStatus.SUCCESS), rec("p", date(2026, 11, 2), GameStatus.PENDING)]
    chosen = select_games(Mode.BACKFILL, records_, now=NOW, force_refresh=True)
    assert {s.reason for s in chosen} == {"force_refresh"}
    assert len(chosen) == 2


def test_max_games_enforced() -> None:
    records_ = [rec(f"g{i}", date(2026, 11, 1) + timedelta(days=i), GameStatus.PENDING) for i in range(10)]
    chosen = select_games(Mode.BACKFILL, records_, now=NOW, max_games=3)
    assert [s.game_id for s in chosen] == ["g0", "g1", "g2"]


def test_discovered_ids_filter_and_retry_failed_mode() -> None:
    records_ = [
        rec("listed", date(2026, 11, 1), GameStatus.PENDING),
        rec("unlisted", date(2026, 11, 2), GameStatus.PENDING),
        rec("failed", date(2026, 11, 3), GameStatus.FAILED),
        rec("awaiting", date(2026, 11, 4), GameStatus.AWAITING_DATA, NOW + timedelta(hours=2)),
        rec("ok", date(2026, 11, 5), GameStatus.SUCCESS),
    ]
    backfill = select_games(Mode.BACKFILL, records_, now=NOW, discovered_ids={"listed", "failed"})
    assert [s.game_id for s in backfill] == ["listed", "failed"]
    retry = select_games(Mode.RETRY_FAILED, records_, now=NOW)
    assert [s.game_id for s in retry] == ["failed"]
    retry_forced = select_games(Mode.RETRY_FAILED, records_, now=NOW, force_refresh=True)
    assert [s.game_id for s in retry_forced] == ["failed", "awaiting"]
    with pytest.raises(ValueError):
        select_games(Mode.DISCOVER, records_, now=NOW)


def test_interrupted_backfill_resumes_remaining_games() -> None:
    # After an interruption, finished games are SUCCESS and the in-flight game was recovered to FAILED (due now).
    records_ = [
        rec(GAME_1, date(2026, 11, 1), GameStatus.SUCCESS),
        rec(GAME_2, date(2026, 11, 2), GameStatus.FAILED, NOW),
        rec(GAME_4, date(2026, 11, 3), GameStatus.PENDING),
    ]
    chosen = select_games(Mode.BACKFILL, records_, now=NOW)
    assert [s.game_id for s in chosen] == [GAME_2, GAME_4]


def test_excluded_season_types_opt_in() -> None:
    records_ = [
        GameRecord("pre", date(2026, 10, 3), 2026, "Pre Season", GameStatus.PENDING),
        GameRecord("reg", date(2026, 10, 25), 2026, "Regular Season", GameStatus.PENDING),
    ]
    assert len(select_games(Mode.BACKFILL, records_, now=NOW)) == 2  # default: nothing excluded
    chosen = select_games(Mode.BACKFILL, records_, now=NOW, excluded_season_types=["pre season"])
    assert [s.game_id for s in chosen] == ["reg"]


@pytest.mark.parametrize("mode", [Mode.BACKFILL, Mode.INCREMENTAL, Mode.RETRY_FAILED])
@pytest.mark.parametrize("force_refresh", [False, True])
def test_excluded_season_types_never_selected_in_any_mode_or_status(mode: Mode, force_refresh: bool) -> None:
    due = NOW - timedelta(hours=1)
    records_ = [
        GameRecord(f"pre-{status.value}", date(2026, 12, 3), 2026, "Pre Season", status, next_retry_at=due)
        for status in (GameStatus.PENDING, GameStatus.AWAITING_DATA, GameStatus.FAILED, GameStatus.SUCCESS)
    ] + [GameRecord("reg", date(2026, 12, 3), 2026, "Regular Season", GameStatus.FAILED, next_retry_at=due)]
    kwargs = {"now": NOW, "as_of": date(2026, 12, 6), "force_refresh": force_refresh}
    without = select_games(mode, records_, **kwargs)
    assert any(s.game_id.startswith("pre-") for s in without)  # selectable when not excluded
    chosen = select_games(mode, records_, excluded_season_types=("Pre Season",), **kwargs)
    assert [s.game_id for s in chosen] == ["reg"]


def test_is_season_type_excluded_helper() -> None:
    from ingestion.src.models import is_season_type_excluded

    assert is_season_type_excluded(" pre SEASON ", ["Pre Season"])
    assert not is_season_type_excluded("Regular Season", ["Pre Season"])
    assert not is_season_type_excluded("Pre Season", [])
    assert is_season_type_excluded(None, ["unknown"])
