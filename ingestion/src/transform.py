"""Normalization of validated box scores into one record per (game_id, player_id).

Team attribution comes exclusively from the game-specific ``home``/``away`` array
in which a player appears, combined with the match's home/away team metadata.
Rosters are never consulted.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ingestion.src.exceptions import IngestionError
from ingestion.src.models import (
    NormalizedPlayerGame,
    ParticipationStatus,
    SourceMatch,
    SourcePlayer,
    SourceTeam,
)
from ingestion.src.timeutils import to_utc_iso
from ingestion.src.validate import BoxScoreValidation, parse_percentage


class TransformError(IngestionError):
    """Raised when normalization is attempted on data that has not passed validation."""


def participation_status(seconds_played: int | None) -> ParticipationStatus:
    """Classify participation from ``seconds_played`` (never inferring missing as zero)."""
    if seconds_played is None:
        return ParticipationStatus.UNKNOWN
    if seconds_played > 0:
        return ParticipationStatus.PLAYED
    return ParticipationStatus.DID_NOT_PLAY


def _player_record(
    player: SourcePlayer,
    *,
    match: SourceMatch,
    team: SourceTeam,
    opponent: SourceTeam,
    is_home: bool,
    validation: BoxScoreValidation,
    extracted_at: str,
    run_id: str,
) -> dict[str, Any]:
    meta = validation.meta
    record = NormalizedPlayerGame(
        game_id=match.id,
        player_id=player.player_id,
        player_name=player.name,
        game_date=match.game_date.isoformat(),
        season=match.season,
        season_type=match.season_type_or_unknown,
        team_id=team.id,
        team_name=team.name,
        team_abbreviation=team.short_name,
        opponent_team_id=opponent.id,
        opponent_team_name=opponent.name,
        opponent_team_abbreviation=opponent.short_name,
        is_home=is_home,
        game_status=match.status,
        starter=player.starter,
        minutes=player.minutes,
        seconds_played=player.seconds_played,
        participation_status=participation_status(player.seconds_played),
        points=player.points,
        rebounds=player.rebounds,
        offensive_rebounds=player.offensive_rebounds,
        defensive_rebounds=player.defensive_rebounds,
        assists=player.assists,
        steals=player.steals,
        blocks=player.blocks,
        turnovers=player.turnovers,
        fouls=player.fouls,
        plus_minus=player.plus_minus,
        field_goals_made=player.field_goals_made,
        field_goals_attempted=player.field_goals_attempted,
        field_goal_pct=parse_percentage(player.field_goal_pct),
        three_pointers_made=player.three_pointers_made,
        three_pointers_attempted=player.three_pointers_attempted,
        three_point_pct=parse_percentage(player.three_point_pct),
        free_throws_made=player.free_throws_made,
        free_throws_attempted=player.free_throws_attempted,
        free_throw_pct=parse_percentage(player.free_throw_pct),
        source_first_written_at=to_utc_iso(meta.box_first_written_at) if meta else None,
        source_last_updated_at=to_utc_iso(meta.box_last_updated_at) if meta else None,
        extracted_at=extracted_at,
        ingestion_run_id=run_id,
    )
    return record.model_dump(mode="json")


def normalize_box_score(
    match: SourceMatch,
    validation: BoxScoreValidation,
    *,
    extracted_at: datetime,
    run_id: str,
) -> list[dict[str, Any]]:
    """Flatten a VALID box score into normalized player-game dicts.

    Records are ordered home-first, then by ``player_id`` for deterministic output.
    """
    if not validation.is_valid:
        raise TransformError(f"Refusing to normalize game {match.id}: validation outcome {validation.outcome}")
    extracted = to_utc_iso(extracted_at) or ""
    records: list[dict[str, Any]] = []
    sides = (
        (validation.home_players, match.home, match.away, True),
        (validation.away_players, match.away, match.home, False),
    )
    for players, team, opponent, is_home in sides:
        for player in sorted(players, key=lambda p: p.player_id):
            records.append(
                _player_record(
                    player,
                    match=match,
                    team=team,
                    opponent=opponent,
                    is_home=is_home,
                    validation=validation,
                    extracted_at=extracted,
                    run_id=run_id,
                )
            )
    keys = [(r["game_id"], r["player_id"]) for r in records]
    if len(keys) != len(set(keys)):  # validation should have caught this already
        raise TransformError(f"Duplicate (game_id, player_id) keys produced for game {match.id}")
    return records
