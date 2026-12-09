-- One row per player per published Regular Season game, after removing
-- duplicate copies of the same game.
select
    p.*
from {{ ref('stg_player_game_stats') }} as p
join {{ ref('int_games_deduplicated') }} as g
    on g.game_id = p.game_id
where g.is_kept
