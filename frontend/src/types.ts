// Contract: schema_version "1" of v1/leaderboards.json (dbt model
// marts/leaderboards_export). The producer only ever ADDS fields to v1, so
// unknown fields are ignored here.

export interface Leader {
  rank: number;
  tied: boolean;
  player_id: string;
  player_name: string;
  team: string | null;
  team_name: string | null;
  value: number;
  games_played: number;
}

export interface Board {
  period: string;
  stat: string;
  period_start: string; // YYYY-MM-DD
  period_end: string; // YYYY-MM-DD
  leaders: Leader[];
}

export interface Rules {
  min_games_pct: number;
  leaderboard_size: number;
  last_n_days: number;
  ties: string;
}

export interface LeaderboardsDoc {
  schema_version: "1";
  generated_at: string; // UTC ISO timestamp
  season: number;
  season_type: string;
  data_through: string; // YYYY-MM-DD
  rules: Rules;
  boards: Board[];
}
