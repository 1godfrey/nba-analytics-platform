# transform/: dbt models

dbt Core 1.12 on Snowflake. It turns the published data into the project's
leaderboards. It reads only the two Terraform views in `NBA.ANALYTICS` and
builds into `NBA.STAGING` and `NBA.MARTS`.

```text
ANALYTICS.PLAYER_GAME_STATS_CURRENT ─┐
ANALYTICS.CURRENT_MANIFEST ──────────┼─► STAGING: stg_games, stg_player_game_stats, int_games_deduplicated, team_aliases (seed)
                                     └─► MARTS:   fct_player_games, dim_teams, player_season_stats, leaderboards
```

**All models are views.** Each daily 09:45 Snowflake load updates the results
automatically. dbt runs only when the models change.

## Rules

| Rule | Where |
|---|---|
| **Regular Season only.** | `stg_*` |
| **Appearances.** A row counts as a game played when it is `PLAYED`, or `UNKNOWN` with `minutes > 0`. Some payloads omit `seconds_played` for every player, but `minutes` is always present and agrees with seconds wherever both are known. This rule exists only in analytics; ingestion never infers participation. | `stg_player_game_stats.appeared` |
| **Duplicate team entities** ("Portland Trailblazers") map to the canonical team. | `seeds/team_aliases.csv` |
| **Duplicate games.** Games are duplicates when they share the date, the same two canonical teams and the same score (summed from player points). The earliest-published copy is kept. | `int_games_deduplicated` |
| **Traded players** appear once, under their most recent team. | `player_season_stats` |
| **Per-game qualification.** A player must appear in at least `min_games_pct` (70%) of their team's games. | `player_season_stats.qualified` |
| **Leaderboards.** Points, rebounds, assists, steals, blocks, turnovers and 3PM, over the latest game day, the last 7 days, season totals and season per-game averages. They show the top `leaderboard_size` (5), and "last 7 days" means calendar days ending on the latest game day. | `leaderboards` |
| **Ties** work like the ESPN and NBA.com stat leaders: equal values share a rank, and every player tied at the cutoff is listed. Order rows by `display_order`. Averages are ranked on the exact value and shown to one decimal place. Zero values are never listed. | `leaderboards` |

Tests cover uniqueness and nulls, that each game's row count matches the
manifest's `player_count`, two teams per game, no repeated player in a game,
that season totals reconcile, rank limits, and that per-game leaders are
qualified.

## Setup (once)

1. **Key pair.** The private key stays in `~/.snowflake/`; see
   [infrastructure/snowflake/README.md](../infrastructure/snowflake/README.md#dbt-service-user).
2. **Service user.** Run `infrastructure/snowflake/setup/dbt_user.sql` as
   ACCOUNTADMIN, then apply `infrastructure/snowflake`. The apply creates role
   `NBA_TRANSFORMER`, schemas `STAGING` and `MARTS`, and the grants.
3. **Python environment:**

   ```bash
   python -m venv transform/.venv
   transform/.venv/Scripts/python -m pip install -r transform/requirements.txt
   ```

## Run (Git Bash, from `transform/`)

```bash
export DBT_SNOWFLAKE_ACCOUNT="<org>-<account>"                       # not a secret
export DBT_SNOWFLAKE_PRIVATE_KEY_PATH="$HOME/.snowflake/nba_dbt_rsa_key.p8"
.venv/Scripts/dbt debug --profiles-dir .   # connection check
.venv/Scripts/dbt build --profiles-dir .   # seeds + models + tests
```

`profiles.yml` contains only `env_var()` references. CI runs `dbt parse`
without a connection, and no Snowflake credentials exist in GitHub.

**Querying the results** (`NBA_READER` or SYSADMIN):

```sql
SELECT * FROM NBA.MARTS.LEADERBOARDS
WHERE period = 'season_per_game' AND stat = 'points'
ORDER BY display_order;
```
