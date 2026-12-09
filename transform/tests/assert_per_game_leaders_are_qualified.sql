-- Per-game boards list only qualified players.
select l.player_id, l.stat
from {{ ref('leaderboards') }} as l
join {{ ref('player_season_stats') }} as p on p.player_id = l.player_id
where l.period = 'season_per_game' and not p.qualified
