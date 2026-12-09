import type { LeaderboardsDoc } from "../types";

/** A small valid schema_version "1" document (shape of the real export). */
export function fixtureDoc(): LeaderboardsDoc {
  return {
    schema_version: "1",
    generated_at: "2026-12-09T04:57:13Z",
    season: 2026,
    season_type: "Regular Season",
    data_through: "2026-12-05",
    rules: {
      min_games_pct: 0.7,
      leaderboard_size: 5,
      last_n_days: 7,
      ties: "shared rank; all players tied at the cutoff are shown",
    },
    boards: [
      {
        period: "latest_game_day",
        stat: "points",
        period_start: "2026-12-05",
        period_end: "2026-12-05",
        leaders: [
          { rank: 1, tied: false, player_id: "p1", player_name: "Jayson Tatum", team: "BOS", team_name: "Boston Celtics", value: 27, games_played: 1 },
          { rank: 2, tied: true, player_id: "p2", player_name: "Player Two", team: "LAL", team_name: "Los Angeles Lakers", value: 25, games_played: 1 },
          { rank: 2, tied: true, player_id: "p3", player_name: "Player Three", team: "NYK", team_name: "New York Knicks", value: 25, games_played: 1 },
        ],
      },
      {
        period: "season_per_game",
        stat: "points",
        period_start: "2026-10-20",
        period_end: "2026-12-05",
        leaders: [
          { rank: 1, tied: false, player_id: "p9", player_name: "Luka Doncic", team: "LAL", team_name: "Los Angeles Lakers", value: 36.3, games_played: 20 },
          { rank: 2, tied: false, player_id: "p8", player_name: "Scottie Barnes", team: "TOR", team_name: "Toronto Raptors", value: 27, games_played: 20 },
        ],
      },
    ],
  };
}
