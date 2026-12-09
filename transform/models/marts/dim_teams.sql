-- One row per canonical team: its usual abbreviation (the source has variants
-- such as GS/GSW) and how many games it has played (for the games qualifier).
with team_rows as (
    select team_name, team_abbreviation, game_id
    from {{ ref('fct_player_games') }}
),

abbreviations as (
    select
        team_name,
        team_abbreviation,
        row_number() over (
            partition by team_name
            order by count(distinct game_id) desc, team_abbreviation
        ) as rn
    from team_rows
    group by team_name, team_abbreviation
)

select
    t.team_name,
    a.team_abbreviation,
    count(distinct t.game_id) as games_played
from team_rows as t
join abbreviations as a on a.team_name = t.team_name and a.rn = 1
group by t.team_name, a.team_abbreviation
