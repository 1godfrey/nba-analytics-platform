"""Data quality validation.

Two layers are kept separate:

1. **Source schema validation** (Pydantic models in ``models.py``): structure and
   types. Values are never silently coerced (counting stats must be JSON integers).
2. **Business rules** (this module): season/status checks, uniqueness, shooting
   consistency, points reconciliation, participation flags, etc.

Every problem becomes a :class:`ValidationIssue` with a stable ``code`` and a
``severity`` of ``error`` (blocks publication) or ``warning`` (recorded only).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from pydantic import ValidationError

from ingestion.src.models import (
    COUNTING_STATS,
    FINISHED_STATUS,
    PERCENTAGE_FIELDS,
    REQUIRED_STATS,
    SHOOTING_PAIRS,
    SourceBoxMeta,
    SourceBoxScore,
    SourceMatch,
    SourcePlayer,
)

ERROR = "error"
WARNING = "warning"
SIDES = ("home", "away")

# Player stat -> archive_stats team-total key. Only these are compared (as warnings);
# rebounds/turnovers have team-level semantics (team rebounds/turnovers) that are not
# verified, so they are intentionally not reconciled.
TEAM_TOTAL_KEYS: dict[str, str] = {
    "assists": "ast",
    "steals": "stl",
    "blocks": "blk",
    "three_pointers_made": "fg3m",
}
_PCT_RE = re.compile(r"^\s*\d+(\.\d+)?\s*$")


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    severity: str = ERROR
    side: str | None = None
    player_id: str | None = None
    field: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


class BoxScoreOutcome(StrEnum):
    VALID = "VALID"
    UNAVAILABLE = "UNAVAILABLE"
    INVALID = "INVALID"


@dataclass
class MatchValidation:
    match: SourceMatch | None
    errors: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return self.match is not None and not self.errors


@dataclass
class BoxScoreValidation:
    outcome: BoxScoreOutcome
    errors: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)
    home_players: list[SourcePlayer] = field(default_factory=list)
    away_players: list[SourcePlayer] = field(default_factory=list)
    meta: SourceBoxMeta | None = None

    @property
    def is_valid(self) -> bool:
        return self.outcome is BoxScoreOutcome.VALID

    @property
    def player_count(self) -> int:
        return len(self.home_players) + len(self.away_players)

    def diagnostics(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome.value,
            "errors": [i.to_dict() for i in self.errors],
            "warnings": [i.to_dict() for i in self.warnings],
        }

    def error_summary(self, limit: int = 5) -> str:
        codes = Counter(i.code for i in self.errors)
        return ", ".join(f"{code}x{n}" for code, n in codes.most_common(limit))


def _pydantic_issues(
    exc: ValidationError, code: str, *, side: str | None = None, player_id: str | None = None
) -> list[ValidationIssue]:
    issues = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ()))
        issues.append(
            ValidationIssue(
                code=code,
                message=f"{loc}: {err.get('msg')}",
                side=side,
                player_id=player_id,
                field=loc or None,
            )
        )
    return issues


# --------------------------------------------------------------------------- matches


def validate_match_record(record: Any, expected_season: int) -> MatchValidation:
    """Validate one ``/v1/matches`` record: schema first, then business rules."""
    if not isinstance(record, dict):
        return MatchValidation(
            None, [ValidationIssue("match_schema", f"record is {type(record).__name__}, not an object")]
        )
    try:
        match = SourceMatch.model_validate(record)
    except ValidationError as exc:
        return MatchValidation(None, _pydantic_issues(exc, "match_schema"))

    result = MatchValidation(match)
    if match.season != expected_season:
        result.errors.append(
            ValidationIssue(
                "season_mismatch",
                f"season {match.season} does not match requested season {expected_season}",
                field="season",
            )
        )
    if match.status.strip().lower() != FINISHED_STATUS:
        result.errors.append(
            ValidationIssue("unexpected_status", f"status {match.status!r} is not 'finished'", field="status")
        )
    if match.home.id == match.away.id:
        result.errors.append(
            ValidationIssue("teams_not_distinct", "home and away team ids are identical", field="home.id")
        )
    if match.match_id is not None and match.match_id != match.id:
        result.warnings.append(
            ValidationIssue("match_id_differs", f"match_id {match.match_id!r} differs from id {match.id!r}", WARNING)
        )
    if match.home_score is None or match.away_score is None:
        result.warnings.append(
            ValidationIssue(
                "final_score_missing",
                "final score not available; points reconciliation will fail until it is",
                WARNING,
                field="score",
            )
        )
    if match.season_type is None or not match.season_type.strip():
        result.warnings.append(
            ValidationIssue("season_type_unknown", "season_type not provided; recorded as 'unknown'", WARNING)
        )
    return result


# --------------------------------------------------------------------------- box scores


def parse_percentage(value: Any) -> float | None:
    """Explicitly convert a source percentage (e.g. ``"0.4762"``) to float in [0, 1]."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("percentage must not be a boolean")
    if isinstance(value, int | float):
        number = Decimal(str(value))
    elif isinstance(value, str) and _PCT_RE.match(value):
        try:
            number = Decimal(value.strip())
        except InvalidOperation as exc:  # pragma: no cover - regex guards this
            raise ValueError(f"percentage {value!r} is not numeric") from exc
    else:
        raise ValueError(f"percentage {value!r} is not a numeric value")
    if number < 0 or number > 1:
        raise ValueError(f"percentage {value!r} is outside [0, 1]")
    return float(number)


def _precheck_player(raw: Any, side: str) -> list[ValidationIssue]:
    """Clear, specific diagnostics for the most important schema problems."""
    if not isinstance(raw, dict):
        return [ValidationIssue("player_schema", f"player row is {type(raw).__name__}, not an object", side=side)]
    issues: list[ValidationIssue] = []
    pid = raw.get("player_id")
    pid_str = pid if isinstance(pid, str) else None
    if not isinstance(pid, str) or not pid.strip():
        issues.append(
            ValidationIssue("invalid_player_id", f"player_id {pid!r} is missing or not a non-empty string", side=side)
        )
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        issues.append(
            ValidationIssue("missing_player_name", "player name is missing or blank", side=side, player_id=pid_str)
        )
    for stat in REQUIRED_STATS:
        if stat not in raw:
            issues.append(
                ValidationIssue(
                    "missing_required_stat",
                    f"required statistic {stat!r} is missing",
                    side=side,
                    player_id=pid_str,
                    field=stat,
                )
            )
        elif raw[stat] is None:
            issues.append(
                ValidationIssue(
                    "null_required_stat",
                    f"required statistic {stat!r} is null",
                    side=side,
                    player_id=pid_str,
                    field=stat,
                )
            )
    return issues


def _parse_players(rows: list[Any], side: str) -> tuple[list[SourcePlayer], list[ValidationIssue]]:
    players: list[SourcePlayer] = []
    issues: list[ValidationIssue] = []
    for raw in rows:
        pre = _precheck_player(raw, side)
        if pre:
            issues.extend(pre)
            continue
        try:
            players.append(SourcePlayer.model_validate(raw))
        except ValidationError as exc:
            pid = raw.get("player_id") if isinstance(raw, dict) else None
            issues.extend(_pydantic_issues(exc, "invalid_field_type", side=side, player_id=pid))
    return players, issues


def _player_rule_issues(player: SourcePlayer, side: str) -> tuple[list[ValidationIssue], list[ValidationIssue]]:
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []
    pid = player.player_id

    def err(code: str, msg: str, fld: str | None = None) -> None:
        errors.append(ValidationIssue(code, msg, ERROR, side, pid, fld))

    def warn(code: str, msg: str, fld: str | None = None) -> None:
        warnings.append(ValidationIssue(code, msg, WARNING, side, pid, fld))

    for stat in COUNTING_STATS:
        value = getattr(player, stat)
        if value is not None and value < 0:
            err("negative_stat", f"{stat}={value} is negative", stat)

    for made, attempted in SHOOTING_PAIRS:
        m, a = getattr(player, made), getattr(player, attempted)
        if m is not None and a is not None and m > a:
            err("makes_exceed_attempts", f"{made}={m} exceeds {attempted}={a}", made)

    fgm = player.field_goals_made
    if fgm is not None and player.three_pointers_made > fgm:
        err(
            "three_pointers_exceed_field_goals",
            f"three_pointers_made={player.three_pointers_made} exceeds field_goals_made={fgm}",
            "three_pointers_made",
        )

    for pct_field in PERCENTAGE_FIELDS:
        try:
            parse_percentage(getattr(player, pct_field))
        except ValueError as exc:
            err("invalid_percentage", str(exc), pct_field)

    oreb, dreb = player.offensive_rebounds, player.defensive_rebounds
    if oreb is not None and dreb is not None and oreb + dreb != player.rebounds:
        warn("rebound_components_mismatch", f"offensive {oreb} + defensive {dreb} != rebounds {player.rebounds}")

    ftm = player.free_throws_made
    if fgm is not None and ftm is not None:
        expected_points = 2 * fgm + player.three_pointers_made + ftm
        if expected_points != player.points:
            warn("points_components_mismatch", f"2*FGM + 3PM + FTM = {expected_points} != points {player.points}")

    seconds = player.seconds_played
    if seconds is None:
        warn("unknown_participation", "seconds_played is missing; participation is UNKNOWN", "seconds_played")
    elif seconds == 0:
        nonzero = [s for s in REQUIRED_STATS if getattr(player, s)]
        if nonzero:
            warn(
                "zero_seconds_with_stats",
                f"seconds_played=0 but nonzero statistics: {', '.join(nonzero)}",
                "seconds_played",
            )
    return errors, warnings


def _team_total(archive_stats: dict[str, Any] | None, side: str, key: str) -> int | None:
    if not isinstance(archive_stats, dict):
        return None
    team = archive_stats.get(side)
    if not isinstance(team, dict):
        return None
    value = team.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def validate_box_score(payload: Any, match: SourceMatch) -> BoxScoreValidation:
    """Validate a box-score payload for ``match``.

    Returns UNAVAILABLE for the valid "no data yet" response (``box_available``
    false with empty arrays), INVALID if any error was found, otherwise VALID.
    """
    if not isinstance(payload, dict):
        return BoxScoreValidation(
            BoxScoreOutcome.INVALID,
            [ValidationIssue("box_schema", f"payload is {type(payload).__name__}, not an object")],
        )
    try:
        envelope = SourceBoxScore.model_validate(payload)
    except ValidationError as exc:
        return BoxScoreValidation(BoxScoreOutcome.INVALID, _pydantic_issues(exc, "box_schema"))

    meta = envelope.meta
    home_rows, away_rows = envelope.data.home, envelope.data.away
    result = BoxScoreValidation(BoxScoreOutcome.VALID, meta=meta)

    if not meta.box_available:
        if home_rows or away_rows:
            result.outcome = BoxScoreOutcome.INVALID
            result.errors.append(
                ValidationIssue("unavailable_box_with_players", "box_available is false but player rows were returned")
            )
        else:
            result.outcome = BoxScoreOutcome.UNAVAILABLE
        return result

    # box_available is true from here on.
    if not home_rows:
        result.errors.append(ValidationIssue("empty_team_players", "home player array is empty", side="home"))
    if not away_rows:
        result.errors.append(ValidationIssue("empty_team_players", "away player array is empty", side="away"))

    parsed: dict[str, list[SourcePlayer]] = {}
    schema_ok: dict[str, bool] = {}
    for side, rows in (("home", home_rows), ("away", away_rows)):
        players, issues = _parse_players(rows, side)
        parsed[side] = players
        schema_ok[side] = not issues
        result.errors.extend(issues)
    result.home_players, result.away_players = parsed["home"], parsed["away"]

    for side in SIDES:
        for player in parsed[side]:
            errs, warns = _player_rule_issues(player, side)
            result.errors.extend(errs)
            result.warnings.extend(warns)

    # Uniqueness within and across arrays.
    side_ids: dict[str, set[str]] = {}
    for side in SIDES:
        counts = Counter(p.player_id for p in parsed[side])
        side_ids[side] = set(counts)
        for pid, n in counts.items():
            if n > 1:
                result.errors.append(
                    ValidationIssue(
                        "duplicate_player_id", f"player appears {n} times in {side} array", side=side, player_id=pid
                    )
                )
    for pid in sorted(side_ids["home"] & side_ids["away"]):
        result.errors.append(
            ValidationIssue("player_in_both_teams", "player appears in both home and away arrays", player_id=pid)
        )

    # Source-reported counts.
    total_rows = len(home_rows) + len(away_rows)
    if meta.players_returned is not None and meta.players_returned != total_rows:
        result.errors.append(
            ValidationIssue(
                "players_returned_mismatch",
                f"meta.players_returned={meta.players_returned} but arrays contain {total_rows} rows",
            )
        )
    if meta.players_unassigned:
        result.errors.append(
            ValidationIssue(
                "unassigned_players",
                f"source reports {meta.players_unassigned} player(s) not assigned to a team; box score is incomplete",
            )
        )

    # Points reconciliation against the match's final score.
    expected = {"home": match.home_score, "away": match.away_score}
    if expected["home"] is None or expected["away"] is None:
        result.errors.append(
            ValidationIssue("missing_final_score", "match final score unavailable; cannot reconcile points")
        )
    else:
        for side in SIDES:
            if not schema_ok[side] or not parsed[side]:
                continue  # sums would be meaningless; schema errors already block publication
            actual = sum(p.points for p in parsed[side])
            if actual != expected[side]:
                result.errors.append(
                    ValidationIssue(
                        f"{side}_points_mismatch",
                        f"sum of {side} player points {actual} != final {side} score {expected[side]}",
                        side=side,
                    )
                )

    # Team-total reconciliation (warnings only; unverified semantics).
    for side in SIDES:
        if not schema_ok[side]:
            continue
        for stat, key in TEAM_TOTAL_KEYS.items():
            team_value = _team_total(match.archive_stats, side, key)
            if team_value is None:
                continue
            player_sum = sum(getattr(p, stat) for p in parsed[side])
            if player_sum != team_value:
                result.warnings.append(
                    ValidationIssue(
                        "team_total_mismatch",
                        f"sum of {side} {stat} {player_sum} != archive team total {team_value}",
                        WARNING,
                        side=side,
                        field=stat,
                    )
                )

    if result.errors:
        result.outcome = BoxScoreOutcome.INVALID
    return result
