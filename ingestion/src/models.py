"""Source (BBS API) models, normalized output model and shared enums.

Source models mirror the schema observed through live requests on 2026-12-06:

* ``GET /v1/matches`` returns ``{"data": [match, ...], "pagination": {"total",
  "limit", "offset"}, "meta": {...}}``. Each match carries ``id`` (canonical UUID,
  equal to ``match_id``), ``season`` (int), ``season_type`` (e.g. "Regular
  Season"), ``game_date`` (NBA-local calendar date), ``kickoff_utc``, ``status``,
  ``home``/``away`` team objects (``id``, ``name``, ``short_name``), ``score``
  (``{"home": "112", "away": "115"}`` - numeric *strings*) and ``archive_stats``
  (per-team totals, may be null for very recent games).
* ``GET /v1/nba/games/{id}/box`` returns ``{"data": {"home": [...], "away":
  [...]}, "meta": {"box_available", "players_returned", "players_unassigned",
  "box_first_written_at", "box_last_updated_at", "box_rows_revised"}}``.

Source models are deliberately strict about types (no silent coercion of
counting statistics) and permissive about *extra* fields, which are preserved.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    field_validator,
)

SCHEMA_VERSION = "1"

# Identifiers are used inside filesystem paths, so they are restricted to a safe
# character set (the API uses UUIDs).
SAFE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$"
SAFE_ID_RE = re.compile(SAFE_ID_PATTERN)


def is_season_type_excluded(season_type: str | None, excluded: Iterable[str]) -> bool:
    """Whether box-score extraction is disabled for ``season_type`` (case-insensitive).

    Exclusion is *derived* from configuration (``BOX_SCORE_EXCLUDED_SEASON_TYPES``)
    at selection/report time; it is never written into ingestion metadata, so
    removing a season type from the setting makes those games eligible again.
    """
    wanted = {s.strip().casefold() for s in excluded if s and s.strip()}
    return bool(wanted) and (season_type or "unknown").strip().casefold() in wanted


SafeId = Annotated[str, StringConstraints(pattern=SAFE_ID_PATTERN)]
NonEmptyStr = Annotated[str, StringConstraints(min_length=1, strip_whitespace=False)]

REQUIRED_STATS: tuple[str, ...] = (
    "points",
    "rebounds",
    "assists",
    "steals",
    "blocks",
    "turnovers",
    "three_pointers_made",
)
OPTIONAL_COUNTING_STATS: tuple[str, ...] = (
    "minutes",
    "seconds_played",
    "offensive_rebounds",
    "defensive_rebounds",
    "fouls",
    "field_goals_made",
    "field_goals_attempted",
    "three_pointers_attempted",
    "free_throws_made",
    "free_throws_attempted",
)
COUNTING_STATS: tuple[str, ...] = REQUIRED_STATS + OPTIONAL_COUNTING_STATS
PERCENTAGE_FIELDS: tuple[str, ...] = ("field_goal_pct", "three_point_pct", "free_throw_pct")
SHOOTING_PAIRS: tuple[tuple[str, str], ...] = (
    ("field_goals_made", "field_goals_attempted"),
    ("three_pointers_made", "three_pointers_attempted"),
    ("free_throws_made", "free_throws_attempted"),
)
FINISHED_STATUS = "finished"
UNKNOWN_SEASON_TYPE = "unknown"


class GameStatus(StrEnum):
    """Ingestion status of a game in the metadata store."""

    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    SUCCESS = "SUCCESS"
    AWAITING_DATA = "AWAITING_DATA"
    FAILED = "FAILED"


class AttemptOutcome(StrEnum):
    """Outcome of a single game extraction attempt."""

    NEW = "NEW"  # first successfully published version
    UPDATED = "UPDATED"  # a source correction produced a new published version
    UNCHANGED = "UNCHANGED"  # payload identical to the published version
    AWAITING_DATA = "AWAITING_DATA"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"  # attempt abandoned before completion (e.g. budget exhausted)
    INTERRUPTED = "INTERRUPTED"  # process died mid-attempt; recovered on next start


class RunStatus(StrEnum):
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    INTERRUPTED = "INTERRUPTED"


class Mode(StrEnum):
    BACKFILL = "backfill"
    INCREMENTAL = "incremental"
    SINGLE_GAME = "single-game"
    RETRY_FAILED = "retry-failed"
    DISCOVER = "discover"


class ParticipationStatus(StrEnum):
    PLAYED = "PLAYED"  # seconds_played > 0
    DID_NOT_PLAY = "DID_NOT_PLAY"  # seconds_played == 0
    UNKNOWN = "UNKNOWN"  # seconds_played missing/null


class _SourceModel(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)


class SourceTeam(_SourceModel):
    id: NonEmptyStr
    name: str | None = None
    short_name: str | None = None


def _parse_score_value(value: Any) -> int | None:
    """Explicitly convert a source score (numeric string or int) to int."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("score must be a non-negative integer or numeric string, not a boolean")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("score must be non-negative")
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{1,4}", value.strip()):
        return int(value.strip())
    raise ValueError(f"score {value!r} is not a non-negative integer or numeric string")


class SourceScore(_SourceModel):
    home: int | None = None
    away: int | None = None

    @field_validator("home", "away", mode="before")
    @classmethod
    def _convert(cls, value: Any) -> int | None:
        return _parse_score_value(value)


class SourceMatch(_SourceModel):
    """A match record from ``GET /v1/matches``."""

    id: SafeId
    match_id: str | None = None
    league: str | None = None
    season: StrictInt
    season_type: str | None = None
    game_date: date
    kickoff_utc: datetime | None = None
    status: NonEmptyStr
    home: SourceTeam
    away: SourceTeam
    score: SourceScore | None = None
    archive_stats: dict[str, Any] | None = None

    @property
    def season_type_or_unknown(self) -> str:
        value = (self.season_type or "").strip()
        return value or UNKNOWN_SEASON_TYPE

    @property
    def home_score(self) -> int | None:
        return self.score.home if self.score else None

    @property
    def away_score(self) -> int | None:
        return self.score.away if self.score else None


class SourcePagination(_SourceModel):
    total: StrictInt = Field(ge=0)
    limit: StrictInt = Field(ge=1)
    offset: StrictInt = Field(ge=0)


class SourceMatchesPage(_SourceModel):
    """Envelope of ``GET /v1/matches``. Records are validated individually."""

    data: list[Any]
    pagination: SourcePagination


class SourcePlayer(_SourceModel):
    """A player row from the box-score ``home``/``away`` arrays."""

    player_id: NonEmptyStr
    name: NonEmptyStr
    starter: StrictBool | None = None
    minutes: StrictInt | None = None
    seconds_played: StrictInt | None = None
    points: StrictInt
    rebounds: StrictInt
    assists: StrictInt
    steals: StrictInt
    blocks: StrictInt
    turnovers: StrictInt
    three_pointers_made: StrictInt
    offensive_rebounds: StrictInt | None = None
    defensive_rebounds: StrictInt | None = None
    fouls: StrictInt | None = None
    plus_minus: StrictInt | None = None
    field_goals_made: StrictInt | None = None
    field_goals_attempted: StrictInt | None = None
    three_pointers_attempted: StrictInt | None = None
    free_throws_made: StrictInt | None = None
    free_throws_attempted: StrictInt | None = None
    field_goal_pct: str | float | int | None = None
    three_point_pct: str | float | int | None = None
    free_throw_pct: str | float | int | None = None

    @field_validator("player_id", "name")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class SourceBoxMeta(_SourceModel):
    box_available: StrictBool
    players_returned: StrictInt | None = None
    players_unassigned: StrictInt | None = None
    box_first_written_at: datetime | None = None
    box_last_updated_at: datetime | None = None
    box_rows_revised: StrictInt | None = None


class SourceBoxData(_SourceModel):
    home: list[Any]
    away: list[Any]


class SourceBoxScore(_SourceModel):
    """Envelope of ``GET /v1/nba/games/{id}/box``. Players are validated individually."""

    data: SourceBoxData
    meta: SourceBoxMeta


class NormalizedPlayerGame(BaseModel):
    """One normalized record per (game_id, player_id). Schema version ``SCHEMA_VERSION``."""

    model_config = ConfigDict(extra="forbid")

    game_id: str
    player_id: str
    player_name: str
    game_date: str
    season: int
    season_type: str
    team_id: str
    team_name: str | None
    team_abbreviation: str | None
    opponent_team_id: str
    opponent_team_name: str | None
    opponent_team_abbreviation: str | None
    is_home: bool
    game_status: str
    starter: bool | None
    minutes: int | None
    seconds_played: int | None
    participation_status: ParticipationStatus
    points: int
    rebounds: int
    offensive_rebounds: int | None
    defensive_rebounds: int | None
    assists: int
    steals: int
    blocks: int
    turnovers: int
    fouls: int | None
    plus_minus: int | None
    field_goals_made: int | None
    field_goals_attempted: int | None
    field_goal_pct: float | None
    three_pointers_made: int
    three_pointers_attempted: int | None
    three_point_pct: float | None
    free_throws_made: int | None
    free_throws_attempted: int | None
    free_throw_pct: float | None
    source_first_written_at: str | None
    source_last_updated_at: str | None
    extracted_at: str
    ingestion_run_id: str
    schema_version: str = SCHEMA_VERSION


# Fields of NormalizedPlayerGame that vary per run and are excluded from the
# normalized version hash.
NORMALIZED_VOLATILE_FIELDS: frozenset[str] = frozenset({"extracted_at", "ingestion_run_id"})
