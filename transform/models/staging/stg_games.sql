-- Published Regular Season games (analytics scope: Regular Season only).
select
    game_id,
    season,
    season_type,
    game_date,
    normalized_hash,
    publication_revision,
    published_at,
    player_count
from {{ source('analytics', 'current_manifest') }}
where season_type = 'Regular Season'
