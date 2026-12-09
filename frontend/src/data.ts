import type { Board, Leader, LeaderboardsDoc, Rules } from "./types";

export const DEFAULT_DATA_URL = "https://dx2ukvabsm3wd.cloudfront.net/v1/leaderboards.json";

export const DATA_URL: string = import.meta.env.VITE_DATA_URL || DEFAULT_DATA_URL;

/** Thrown when the document doesn't match schema_version "1". */
export class SchemaError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SchemaError";
  }
}

type Json = Record<string, unknown>;

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

function isObject(v: unknown): v is Json {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function str(o: Json, key: string, where: string): string {
  const v = o[key];
  if (typeof v !== "string") throw new SchemaError(`${where}.${key} must be a string`);
  return v;
}

function optStr(o: Json, key: string, where: string): string | null {
  const v = o[key];
  if (v === undefined || v === null) return null;
  if (typeof v !== "string") throw new SchemaError(`${where}.${key} must be a string or null`);
  return v;
}

function num(o: Json, key: string, where: string): number {
  const v = o[key];
  if (typeof v !== "number" || !Number.isFinite(v)) throw new SchemaError(`${where}.${key} must be a number`);
  return v;
}

function date(o: Json, key: string, where: string): string {
  const v = str(o, key, where);
  if (!DATE_RE.test(v)) throw new SchemaError(`${where}.${key} must be YYYY-MM-DD`);
  return v;
}

function parseLeader(v: unknown, where: string): Leader {
  if (!isObject(v)) throw new SchemaError(`${where} must be an object`);
  const tied = v.tied;
  if (typeof tied !== "boolean") throw new SchemaError(`${where}.tied must be a boolean`);
  return {
    rank: num(v, "rank", where),
    tied,
    player_id: str(v, "player_id", where),
    player_name: str(v, "player_name", where),
    team: optStr(v, "team", where),
    team_name: optStr(v, "team_name", where),
    value: num(v, "value", where),
    games_played: num(v, "games_played", where),
  };
}

function parseBoard(v: unknown, where: string): Board {
  if (!isObject(v)) throw new SchemaError(`${where} must be an object`);
  const leaders = v.leaders;
  if (!Array.isArray(leaders)) throw new SchemaError(`${where}.leaders must be an array`);
  return {
    period: str(v, "period", where),
    stat: str(v, "stat", where),
    period_start: date(v, "period_start", where),
    period_end: date(v, "period_end", where),
    leaders: leaders.map((l, i) => parseLeader(l, `${where}.leaders[${i}]`)),
  };
}

function parseRules(v: unknown): Rules {
  if (!isObject(v)) throw new SchemaError("rules must be an object");
  return {
    min_games_pct: num(v, "min_games_pct", "rules"),
    leaderboard_size: num(v, "leaderboard_size", "rules"),
    last_n_days: num(v, "last_n_days", "rules"),
    ties: str(v, "ties", "rules"),
  };
}

/** Validates an untrusted JSON value against schema_version "1". */
export function parseLeaderboards(raw: unknown): LeaderboardsDoc {
  if (!isObject(raw)) throw new SchemaError("document must be a JSON object");
  if (raw.schema_version !== "1") {
    throw new SchemaError(`unsupported schema_version ${JSON.stringify(raw.schema_version)} (expected "1")`);
  }
  const boards = raw.boards;
  if (!Array.isArray(boards)) throw new SchemaError("boards must be an array");
  return {
    schema_version: "1",
    generated_at: str(raw, "generated_at", "document"),
    season: num(raw, "season", "document"),
    season_type: str(raw, "season_type", "document"),
    data_through: date(raw, "data_through", "document"),
    rules: parseRules(raw.rules),
    boards: boards.map((b, i) => parseBoard(b, `boards[${i}]`)),
  };
}

export async function fetchLeaderboards(url: string = DATA_URL, signal?: AbortSignal): Promise<LeaderboardsDoc> {
  const res = await fetch(url, { signal, headers: { Accept: "application/json" } });
  if (!res.ok) throw new Error(`Could not load leaderboards (HTTP ${res.status})`);
  let raw: unknown;
  try {
    raw = await res.json();
  } catch {
    throw new SchemaError("response is not valid JSON");
  }
  return parseLeaderboards(raw);
}
