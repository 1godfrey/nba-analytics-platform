-- Season totals equal the sum over all player games (nothing lost or doubled).
with f as (
    select sum(points) as pts, sum(rebounds) as reb, sum(assists) as ast
    from {{ ref('fct_player_games') }}
),
s as (
    select sum(points) as pts, sum(rebounds) as reb, sum(assists) as ast
    from {{ ref('player_season_stats') }}
)
select * from f cross join s
where f.pts <> s.pts or f.reb <> s.reb or f.ast <> s.ast
