-- Top players per statistic and period (the README goal).
--
-- Statistics: points, rebounds, assists, steals, blocks, turnovers, 3PM.
-- Periods (all end on the latest game day in the data):
--   latest_game_day  totals on the latest game day
--   last_7_days      totals over the last var('last_n_days') calendar days
--   season_total     season totals
--   season_per_game  season per-game averages, qualified players only
--
-- Ties work like ESPN/NBA.com stat leaders: equal values share a rank (RANK),
-- and every player tied at the cutoff is shown, so a board can have more than
-- var('leaderboard_size') rows. Averages are ranked on the exact value and
-- shown rounded to one decimal. Zero values are never listed.

{% set stats = ['points', 'rebounds', 'assists', 'steals', 'blocks', 'turnovers', 'three_pointers_made'] %}

with games as (
    select * from {{ ref('fct_player_games') }}
),

bounds as (
    select
        min(game_date) as season_start,
        max(game_date) as latest_date,
        dateadd(day, -({{ var('last_n_days') }} - 1), max(game_date)) as window_start
    from games
),

windowed as (
    select 'latest_game_day' as period, b.latest_date as period_start, b.latest_date as period_end, g.*
    from games as g cross join bounds as b
    where g.game_date = b.latest_date

    union all

    select 'last_7_days', b.window_start, b.latest_date, g.*
    from games as g cross join bounds as b
    where g.game_date >= b.window_start

    union all

    select 'season_total', b.season_start, b.latest_date, g.*
    from games as g cross join bounds as b
),

period_totals as (
    select
        period,
        period_start,
        period_end,
        player_id,
        count_if(appeared) as games_played,
        {%- for s in stats %}
        sum(coalesce({{ s }}, 0)) as {{ s }}{{ "," if not loop.last }}
        {%- endfor %}
    from windowed
    group by period, period_start, period_end, player_id
),

season_per_game as (
    select
        'season_per_game' as period,
        b.season_start as period_start,
        b.latest_date as period_end,
        p.player_id,
        p.games_played,
        {%- for s in stats %}
        p.{{ s }} / p.games_played as {{ s }}{{ "," if not loop.last }}
        {%- endfor %}
    from {{ ref('player_season_stats') }} as p
    cross join bounds as b
    where p.qualified
),

long as (
    {%- for s in stats %}
    select period, period_start, period_end, player_id, games_played,
           '{{ s }}' as stat, {{ s }}::float as value_exact
    from period_totals
    union all
    select period, period_start, period_end, player_id, games_played,
           '{{ s }}' as stat, {{ s }}::float as value_exact
    from season_per_game
    {{ "union all" if not loop.last }}
    {%- endfor %}
),

ranked as (
    select
        long.*,
        rank() over (partition by period, stat order by value_exact desc) as rank
    from long
    where value_exact > 0
)

select
    r.period,
    r.stat,
    r.rank,
    count(*) over (partition by r.period, r.stat, r.rank) > 1 as is_tied,
    row_number() over (partition by r.period, r.stat order by r.rank, p.player_name, r.player_id) as display_order,
    r.player_id,
    p.player_name,
    p.team_name,
    p.team_abbreviation,
    iff(r.period = 'season_per_game', round(r.value_exact, 1), r.value_exact) as value,
    r.value_exact,
    r.games_played,
    r.period_start,
    r.period_end
from ranked as r
join {{ ref('player_season_stats') }} as p on p.player_id = r.player_id
where r.rank <= {{ var('leaderboard_size') }}
