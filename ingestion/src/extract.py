"""Extraction: completed-game discovery, box-score retrieval and game selection.

Discovery uses ``GET /v1/matches?league=nba&season=S&status=finished&limit&offset``
(``sport=basketball`` is added when ``BBS_INCLUDE_SPORT_PARAM`` is true; live
testing showed it returns identical totals). Server-side date filtering is *not*
used: live testing on 2026-12-06 showed ``date=2026-12-03`` returning games whose
``game_date`` was 2026-12-02 (it appears to filter on the UTC kickoff date), so the
incremental window is applied locally on ``game_date``.

Pagination is defensive: offsets must be echoed by the server, pages must not
repeat, the walk must keep advancing, and an empty page before ``total`` is
reached is an error. Discovery is never declared complete when any of these
checks fail. The list is ordered newest-first, so games added mid-walk shift
older rows to later offsets; this produces duplicates (deduplicated by ``id``)
rather than gaps.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from pydantic import ValidationError

from ingestion.src.api_client import BBSApiClient
from ingestion.src.exceptions import ApiResponseError, PaginationError
from ingestion.src.logging_config import get_logger, log_event
from ingestion.src.metadata import GameRecord
from ingestion.src.models import GameStatus, Mode, SourceMatch, SourceMatchesPage, is_season_type_excluded
from ingestion.src.storage import canonical_json
from ingestion.src.validate import ValidationIssue, validate_match_record

logger = get_logger("extract")

MATCHES_PATH = "/v1/matches"
BOX_SCORE_PATH = "/v1/nba/games/{game_id}/box"
MAX_EXTRA_PAGES = 10


@dataclass(frozen=True)
class DiscoveredPage:
    offset: int
    payload: Any
    request_id: str | None


@dataclass(frozen=True)
class RejectedRecord:
    record: Any
    issues: list[ValidationIssue]

    @property
    def game_id(self) -> str | None:
        return self.record.get("id") if isinstance(self.record, dict) else None

    @property
    def game_date(self) -> str | None:
        return self.record.get("game_date") if isinstance(self.record, dict) else None


@dataclass
class DiscoveryResult:
    season: int
    games: list[SourceMatch] = field(default_factory=list)
    pages: list[DiscoveredPage] = field(default_factory=list)
    total_reported: int = 0
    records_received: int = 0
    duplicate_count: int = 0
    conflicting_duplicates: list[str] = field(default_factory=list)
    rejected: list[RejectedRecord] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)
    complete: bool = False

    def season_type_distribution(self) -> dict[str, int]:
        return dict(Counter(g.season_type_or_unknown for g in self.games))

    def date_range(self) -> tuple[date, date] | None:
        if not self.games:
            return None
        dates = [g.game_date for g in self.games]
        return min(dates), max(dates)


def _matches_params(season: int, limit: int, offset: int, include_sport: bool) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if include_sport:
        params["sport"] = "basketball"
    params.update({"league": "nba", "season": str(season), "status": "finished", "limit": limit, "offset": offset})
    return params


def discover_games(
    client: BBSApiClient,
    season: int,
    *,
    page_size: int,
    include_sport_param: bool = True,
    stop_when: Callable[[SourceMatch], bool] | None = None,
) -> DiscoveryResult:
    """Paginate through completed games of ``season``.

    Args:
        stop_when: optional predicate; discovery stops early (``complete=False``)
            once a valid game satisfies it. Used to locate a single game cheaply.

    Raises:
        PaginationError: pagination misbehaved; discovery cannot be trusted.
        ApiResponseError: a page did not have the expected envelope.
    """
    result = DiscoveryResult(season=season)
    by_id: dict[str, SourceMatch] = {}
    canonical_by_id: dict[str, str] = {}
    seen_signatures: set[tuple[str, ...]] = set()
    offset = 0
    pages_fetched = 0
    expected_total: int | None = None

    while True:
        response = client.get_json(MATCHES_PATH, _matches_params(season, page_size, offset, include_sport_param))
        payload = response.payload
        try:
            page = SourceMatchesPage.model_validate(payload)
        except ValidationError as exc:
            raise ApiResponseError(
                f"Unexpected /v1/matches envelope at offset {offset}: {exc.error_count()} error(s)",
                endpoint=MATCHES_PATH,
                request_id=response.request_id,
            ) from exc

        pages_fetched += 1
        result.pages.append(DiscoveredPage(offset, payload, response.request_id))
        pagination = page.pagination
        records = page.data

        if pagination.offset != offset:
            raise PaginationError(
                f"Pagination did not advance: requested offset {offset}, server returned {pagination.offset}"
            )
        if expected_total is not None and pagination.total != expected_total:
            issue = ValidationIssue(
                "pagination_total_changed",
                f"total changed from {expected_total} to {pagination.total} during discovery",
                "warning",
            )
            result.warnings.append(issue)
            log_event(
                logger,
                "pagination_total_changed",
                logging.WARNING,
                previous_total=expected_total,
                total=pagination.total,
                offset=offset,
            )
        expected_total = pagination.total
        result.total_reported = pagination.total

        if len(records) > page_size:
            result.warnings.append(
                ValidationIssue(
                    "page_larger_than_limit", f"{len(records)} records returned for limit {page_size}", "warning"
                )
            )

        signature = tuple(str(r.get("id")) if isinstance(r, dict) else canonical_json(r) for r in records)
        if records and signature in seen_signatures:
            raise PaginationError(f"Repeated page detected at offset {offset}; pagination is not advancing")
        seen_signatures.add(signature)

        if not records and offset < pagination.total:
            raise PaginationError(
                f"Empty page at offset {offset} before expected end (total={pagination.total}); discovery is incomplete"
            )

        result.records_received += len(records)
        log_event(
            logger,
            "discovery_page_fetched",
            endpoint=MATCHES_PATH,
            offset=offset,
            records=len(records),
            total=pagination.total,
            request_id=response.request_id,
        )

        found = False
        for record in records:
            validation = validate_match_record(record, season)
            result.warnings.extend(validation.warnings)
            if not validation.is_valid or validation.match is None:
                result.rejected.append(RejectedRecord(record, validation.errors))
                log_event(
                    logger,
                    "discovery_record_rejected",
                    logging.WARNING,
                    game_id=record.get("id") if isinstance(record, dict) else None,
                    errors=[i.code for i in validation.errors],
                )
                continue
            match = validation.match
            canonical = canonical_json(record)
            if match.id in by_id:
                result.duplicate_count += 1
                if canonical_by_id[match.id] != canonical:
                    result.conflicting_duplicates.append(match.id)
                    log_event(logger, "discovery_conflicting_duplicate", logging.WARNING, game_id=match.id)
                continue
            by_id[match.id] = match
            canonical_by_id[match.id] = canonical
            if stop_when is not None and stop_when(match):
                found = True

        if found:
            break
        next_offset = offset + len(records)
        if next_offset >= pagination.total or not records:
            result.complete = stop_when is None
            break
        max_pages = math.ceil(pagination.total / max(1, len(records))) + MAX_EXTRA_PAGES
        if pages_fetched >= max_pages:
            raise PaginationError(f"Exceeded {max_pages} pages without reaching total={pagination.total}")
        offset = next_offset

    if result.complete and result.records_received < result.total_reported:
        raise PaginationError(
            f"Received {result.records_received} records but server reported total={result.total_reported}"
        )

    result.games = sorted(by_id.values(), key=lambda g: (g.game_date, g.id))
    log_event(
        logger,
        "discovery_completed" if result.complete else "discovery_stopped_early",
        season=season,
        pages=pages_fetched,
        total_reported=result.total_reported,
        records_received=result.records_received,
        games_discovered=len(result.games),
        duplicates=result.duplicate_count,
        conflicting_duplicates=len(result.conflicting_duplicates),
        rejected=len(result.rejected),
        season_types=result.season_type_distribution(),
    )
    return result


@dataclass(frozen=True)
class BoxScoreFetch:
    game_id: str
    payload: Any
    request_id: str | None
    fetched_at: datetime
    status_code: int


def fetch_box_score(client: BBSApiClient, game_id: str, fetched_at: datetime) -> BoxScoreFetch:
    """Retrieve the player box score for ``game_id``. API errors propagate as typed exceptions."""
    response = client.get_json(BOX_SCORE_PATH.format(game_id=game_id))
    return BoxScoreFetch(game_id, response.payload, response.request_id, fetched_at, response.status_code)


# --------------------------------------------------------------------------- selection


@dataclass(frozen=True)
class SelectedGame:
    game_id: str
    game_date: date
    reason: str
    priority: int


def incremental_window(as_of: date, lookback_days: int) -> tuple[date, date]:
    """The ``lookback_days`` complete calendar dates preceding ``as_of`` (inclusive bounds)."""
    if lookback_days < 1:
        raise ValueError("lookback_days must be >= 1")
    return as_of - timedelta(days=lookback_days), as_of - timedelta(days=1)


_RETRYABLE = (GameStatus.FAILED, GameStatus.AWAITING_DATA)


def select_games(
    mode: Mode,
    records: Iterable[GameRecord],
    *,
    now: datetime,
    as_of: date | None = None,
    lookback_days: int = 7,
    force_refresh: bool = False,
    max_games: int | None = None,
    discovered_ids: set[str] | None = None,
    excluded_season_types: Iterable[str] = (),
) -> list[SelectedGame]:
    """Choose which games to extract.

    * backfill: everything not yet SUCCESS (FAILED/AWAITING_DATA only when due);
      ``force_refresh`` selects every discovered game. Oldest first.
    * incremental: every game in the window (SUCCESS games are re-checked for
      corrections), plus PENDING games before the window and due FAILED /
      AWAITING_DATA games anywhere before ``as_of``. ``force_refresh`` ignores
      retry schedules. Window games first (newest first), then retries, then
      catch-up of pending games (oldest first).
    * retry-failed: FAILED and AWAITING_DATA games that are due (all of them with
      ``force_refresh``). Oldest first.

    ``discovered_ids`` (when given) restricts backfill/incremental to games present
    in the current discovery. ``excluded_season_types`` (case-insensitive, e.g.
    "Pre Season") removes games of those season types from *every* mode handled
    here - whatever their stored status (PENDING, AWAITING_DATA, FAILED or SUCCESS)
    and even with ``force_refresh`` - so they consume no box-score requests. Their
    metadata and any published versions are untouched; removing the type from the
    setting makes them selectable again. ``max_games`` caps the result after ordering.
    """
    excluded = tuple(excluded_season_types)
    selected: list[SelectedGame] = []
    for rec in records:
        if is_season_type_excluded(rec.season_type, excluded):
            continue
        if (
            discovered_ids is not None
            and mode in (Mode.BACKFILL, Mode.INCREMENTAL)
            and rec.game_id not in discovered_ids
        ):
            continue
        due = force_refresh or rec.is_due(now)
        choice: tuple[str, int] | None = None

        if mode is Mode.BACKFILL:
            if force_refresh:
                choice = ("force_refresh", 0)
            elif rec.status is GameStatus.PENDING:
                choice = ("pending", 0)
            elif rec.status in _RETRYABLE and due:
                choice = ("retry_due", 0)

        elif mode is Mode.INCREMENTAL:
            if as_of is None:
                raise ValueError("incremental selection requires as_of")
            start, end = incremental_window(as_of, lookback_days)
            if start <= rec.game_date <= end:
                if rec.status is GameStatus.SUCCESS:
                    choice = ("window_recheck", 0)
                elif rec.status is GameStatus.PENDING:
                    choice = ("window_new", 0)
                elif rec.status in _RETRYABLE and due:
                    choice = ("window_retry", 0)
            elif rec.game_date < start:
                if rec.status in _RETRYABLE and due:
                    choice = ("retry_due", 1)
                elif rec.status is GameStatus.PENDING:
                    choice = ("catchup_pending", 2)

        elif mode is Mode.RETRY_FAILED:
            if rec.status in _RETRYABLE and due:
                choice = ("retry_failed", 0)

        else:
            raise ValueError(f"select_games does not support mode {mode}")

        if choice is not None:
            selected.append(SelectedGame(rec.game_id, rec.game_date, choice[0], choice[1]))

    def sort_key(s: SelectedGame) -> tuple[int, int, str]:
        ordinal = s.game_date.toordinal()
        newest_first = mode is Mode.INCREMENTAL and s.priority == 0
        return (s.priority, -ordinal if newest_first else ordinal, s.game_id)

    selected.sort(key=sort_key)
    if max_games is not None:
        selected = selected[:max_games]
    return selected
