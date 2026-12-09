-- The public static JSON export: ONE row, ONE column (doc), shaped for a
-- browser frontend. A Snowflake task (infrastructure/snowflake, EXPORT_LEADERBOARDS)
-- unloads it daily to S3, served through CloudFront as v1/leaderboards.json.
--
-- schema_version "1" is a public contract: only ADD fields. Renaming or
-- removing a field needs schema_version "2" under a new v2/ prefix.
--
-- Boards are ordered by period then stat; leaders by display_order (rank, then
-- name). A board with no non-zero values has no leaders and is omitted.
-- Totals are whole numbers; per-game values have one decimal.

{% set periods = ['latest_game_day', 'last_7_days', 'season_total', 'season_per_game'] %}
{% set stats = ['points', 'rebounds', 'assists', 'steals', 'blocks', 'turnovers', 'three_pointers_made'] %}

with leaders as (
    select * from {{ ref('leaderboards') }}
),

boards as (
    select
        period,
        stat,
        min(period_start) as period_start,
        max(period_end) as period_end,
        array_agg(
            object_construct_keep_null(
                'rank', rank,
                'tied', is_tied,
                'player_id', player_id,
                'player_name', player_name,
                'team', team_abbreviation,
                'team_name', team_name,
                'value', iff(period = 'season_per_game', value::number(12, 1), value::number(12, 0)),
                'games_played', games_played
            )
        ) within group (order by display_order) as leaders
    from leaders
    group by period, stat
),

season as (
    select max(season) as season, max(season_type) as season_type
    from {{ ref('fct_player_games') }}
)

select
    object_construct_keep_null(
        'schema_version', '1',
        'generated_at', to_char(convert_timezone('UTC', current_timestamp()), 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
        'season', s.season,
        'season_type', s.season_type,
        'data_through', to_char(max(b.period_end), 'YYYY-MM-DD'),
        'rules', object_construct(
            'min_games_pct', {{ var('min_games_pct') }},
            'leaderboard_size', {{ var('leaderboard_size') }},
            'last_n_days', {{ var('last_n_days') }},
            'ties', 'shared rank; all players tied at the cutoff are shown',
            'per_game_qualification', 'appeared in at least min_games_pct of their team''s games'
        ),
        'boards', array_agg(
            object_construct_keep_null(
                'period', b.period,
                'stat', b.stat,
                'period_start', to_char(b.period_start, 'YYYY-MM-DD'),
                'period_end', to_char(b.period_end, 'YYYY-MM-DD'),
                'leaders', b.leaders
            )
        ) within group (
            order by
                case b.period {% for p in periods %}when '{{ p }}' then {{ loop.index }} {% endfor %}end,
                case b.stat {% for st in stats %}when '{{ st }}' then {{ loop.index }} {% endfor %}end
        )
    )::variant as doc
from boards as b
cross join season as s
group by s.season, s.season_type
