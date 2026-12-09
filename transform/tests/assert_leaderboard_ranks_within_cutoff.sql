-- Ranks start at 1 and never exceed the board size; ties are the only reason a
-- board has more than leaderboard_size rows.
select period, stat, min(rank) as min_rank, max(rank) as max_rank,
       count(*) as n_rows, count_if(not is_tied) as untied_rows
from {{ ref('leaderboards') }}
group by period, stat
having min(rank) <> 1
    or max(rank) > {{ var('leaderboard_size') }}
    or (count(*) > {{ var('leaderboard_size') }} and count_if(is_tied) = 0)
