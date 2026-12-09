-- One row per published Regular Season game, flagging suspected duplicates.
--
-- The source has duplicate team entities (e.g. "Portland Trailblazers" next to
-- "Portland Trail Blazers"), so one real game can be published twice under two
-- game IDs. Two games are the same game when they share the date, the same two
-- canonical teams and the same score (summed from player points, with the score
-- attached to the right team). The earliest-published copy is kept.
-- On 2026-12-08 no published duplicates existed; this guards future publishes.

with team_scores as (
    select
        game_id,
        team_name,
        sum(points) as team_points,
        -- order the two teams by name so (A vs B) and (B vs A) compare equal
        row_number() over (partition by game_id order by team_name) as team_slot
    from {{ ref('stg_player_game_stats') }}
    group by game_id, team_name
),

games as (
    select
        g.game_id,
        g.game_date,
        g.published_at,
        max(iff(s.team_slot = 1, s.team_name, null)) as team_a,
        max(iff(s.team_slot = 2, s.team_name, null)) as team_b,
        max(iff(s.team_slot = 1, s.team_points, null)) as team_a_points,
        max(iff(s.team_slot = 2, s.team_points, null)) as team_b_points,
        count(*) as team_count
    from {{ ref('stg_games') }} as g
    join team_scores as s on s.game_id = g.game_id
    group by g.game_id, g.game_date, g.published_at
),

ranked as (
    select
        games.*,
        row_number() over (
            partition by game_date, team_a, team_b, team_a_points, team_b_points
            order by published_at, game_id
        ) as copy_number,
        first_value(game_id) over (
            partition by game_date, team_a, team_b, team_a_points, team_b_points
            order by published_at, game_id
        ) as kept_game_id
    from games
)

select
    game_id,
    game_date,
    published_at,
    team_a,
    team_b,
    team_a_points,
    team_b_points,
    team_count,
    copy_number = 1 as is_kept,
    iff(copy_number = 1, null, kept_game_id) as duplicate_of_game_id
from ranked
