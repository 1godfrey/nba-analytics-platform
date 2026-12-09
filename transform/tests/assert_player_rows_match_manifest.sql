-- Every kept game has exactly the manifest's player_count rows.
select g.game_id, g.player_count, count(p.player_id) as loaded_rows
from {{ ref('stg_games') }} as g
join {{ ref('int_games_deduplicated') }} as d on d.game_id = g.game_id and d.is_kept
left join {{ ref('fct_player_games') }} as p on p.game_id = g.game_id
group by g.game_id, g.player_count
having count(p.player_id) <> g.player_count
