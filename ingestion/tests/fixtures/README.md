# Test fixtures — SYNTHETIC DATA

**Every file in this directory is synthetic.** None is a captured API response.
Team names, player names and all UUIDs are made up. The files contain no
credentials, headers or personal data.

The *structure* (field names, nesting, value types) copies the real Big Balls
Sports Data API responses inspected on 2026-12-06:

- `GET /v1/matches?league=nba&season=2026&status=finished&limit=…&offset=…`
  - `pagination = {total, limit, offset}`
  - `score.home` / `score.away` are numeric **strings**
  - `archive_stats.{home,away}` hold team totals (`ast`, `stl`, `blk`, `fg3m`, …)
- `GET /v1/nba/games/{id}/box`
  - `data.home[]`, `data.away[]` player rows; `meta.box_available`, `players_returned`, …
  - percentages are numeric strings such as `"0.4762"`

| File | Scenario |
|---|---|
| `matches_page_1.json` | Page 1 of 2 (offset 0, limit 3, total 5): games 1–3 |
| `matches_page_2.json` | Final partial page (offset 3): games 4–5 (game 5 has `archive_stats: null`) |
| `matches_empty.json` | Season with no completed games (`total: 0`) |
| `box_score_valid.json` | 8 home + 8 away players; sums to 100–110. Includes a zero-point player who played |
| `box_score_unavailable.json` | `box_available: false`, empty arrays (same shape as a real response) |
| `box_score_corrected.json` | Valid payload with one rebound corrected and a later `box_last_updated_at` |
| `box_score_invalid_points.json` | A home player has 2 extra points, so the home total does not reconcile |
| `box_score_duplicate_player.json` | Two away rows share a `player_id` |
| `box_score_missing_stat.json` | A home player has no `steals` key |
| `box_score_zero_minutes.json` | Valid payload plus a player with `seconds_played: 0` and all-zero stats |

All five synthetic games have the final score **home 100, away 110**. This lets any
box-score fixture reconcile against any match fixture. The fixtures were produced by
a one-off deterministic generator, and they are committed as static files.
