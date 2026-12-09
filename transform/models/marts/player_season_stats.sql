-- Season totals and per-game averages per player (Regular Season).
--
-- games_played counts APPEARED rows. A player's team is the team of their most
-- recent game (players traded mid-season keep one row, under the new team).
-- qualified: appeared in at least var('min_games_pct') of that team's games,
-- like the minimum-games rule on NBA/ESPN stat leaderboards.

{% set stats = ['points', 'rebounds', 'assists', 'steals', 'blocks', 'turnovers', 'three_pointers_made'] %}

with games as (
    select * from {{ ref('fct_player_games') }}
),

latest_team as (
    select player_id, player_name, team_name
    from games
    qualify row_number() over (partition by player_id order by game_date desc, game_id desc) = 1
),

totals as (
    select
        player_id,
        count_if(appeared) as games_played,
        sum(iff(appeared, coalesce(minutes, 0), 0)) as minutes,
        {%- for s in stats %}
        sum(coalesce({{ s }}, 0)) as {{ s }}{{ "," if not loop.last }}
        {%- endfor %}
    from games
    group by player_id
)

select
    t.player_id,
    l.player_name,
    l.team_name,
    d.team_abbreviation,
    d.games_played as team_games_played,
    t.games_played,
    t.games_played >= ceil({{ var('min_games_pct') }} * d.games_played) and t.games_played > 0 as qualified,
    t.minutes,
    {%- for s in stats %}
    t.{{ s }},
    {%- endfor %}
    {%- for s in stats %}
    round(t.{{ s }} / nullif(t.games_played, 0), 1) as {{ s }}_per_game{{ "," if not loop.last }}
    {%- endfor %}
from totals as t
join latest_team as l on l.player_id = t.player_id
join {{ ref('dim_teams') }} as d on d.team_name = l.team_name
