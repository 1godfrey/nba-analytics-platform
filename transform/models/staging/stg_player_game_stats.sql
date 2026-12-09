-- Regular Season player-game rows with canonical teams and an APPEARED flag.
--
-- APPEARED: PLAYED (seconds_played > 0), or UNKNOWN (seconds_played missing)
-- with minutes > 0. Some payloads omit seconds_played for every player (40 of
-- 323 games on 2026-12-08), while minutes is always present and matches seconds
-- in every row where both are known. Ingestion never infers participation; this
-- is an analytics rule only.

with src as (
    select * from {{ source('analytics', 'player_game_stats_current') }}
    where season_type = 'Regular Season'
),

aliases as (
    select source_team_name, canonical_team_name from {{ ref('team_aliases') }}
)

select
    src.game_id,
    src.player_id,
    src.player_name,
    src.game_date,
    src.season,
    src.season_type,

    src.team_id as source_team_id,
    coalesce(team_alias.canonical_team_name, src.team_name) as team_name,
    src.team_abbreviation,
    src.opponent_team_id as source_opponent_team_id,
    coalesce(opp_alias.canonical_team_name, src.opponent_team_name) as opponent_team_name,
    src.is_home,

    src.starter,
    src.minutes,
    src.seconds_played,
    src.participation_status,
    (src.participation_status = 'PLAYED'
        or (src.participation_status = 'UNKNOWN' and coalesce(src.minutes, 0) > 0)) as appeared,

    src.points,
    src.rebounds,
    src.offensive_rebounds,
    src.defensive_rebounds,
    src.assists,
    src.steals,
    src.blocks,
    src.turnovers,
    src.fouls,
    src.plus_minus,
    src.field_goals_made,
    src.field_goals_attempted,
    src.three_pointers_made,
    src.three_pointers_attempted,
    src.free_throws_made,
    src.free_throws_attempted,

    src.normalized_hash,
    src.published_at
from src
left join aliases as team_alias on team_alias.source_team_name = src.team_name
left join aliases as opp_alias on opp_alias.source_team_name = src.opponent_team_name
