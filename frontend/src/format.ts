import type { Leader } from "./types";

export const PERIODS = ["latest_game_day", "last_7_days", "season_total", "season_per_game"] as const;

export const STATS = ["points", "rebounds", "assists", "steals", "blocks", "turnovers", "three_pointers_made"] as const;

const PERIOD_LABELS: Record<string, string> = {
  latest_game_day: "Latest game day",
  last_7_days: "Last 7 days",
  season_total: "Season totals",
  season_per_game: "Per game",
};

const STAT_LABELS: Record<string, { name: string; abbr: string }> = {
  points: { name: "Points", abbr: "PTS" },
  rebounds: { name: "Rebounds", abbr: "REB" },
  assists: { name: "Assists", abbr: "AST" },
  steals: { name: "Steals", abbr: "STL" },
  blocks: { name: "Blocks", abbr: "BLK" },
  turnovers: { name: "Turnovers", abbr: "TOV" },
  three_pointers_made: { name: "3-pointers made", abbr: "3PM" },
};

/** "season_per_game" -> "Per game"; unknown keys -> "Some new period". */
export function periodLabel(period: string): string {
  return PERIOD_LABELS[period] ?? humanize(period);
}

export function statLabel(stat: string): { name: string; abbr: string } {
  return STAT_LABELS[stat] ?? { name: humanize(stat), abbr: stat.toUpperCase().slice(0, 4) };
}

function humanize(key: string): string {
  const s = key.replace(/_/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Known periods first, in display order, then any new ones in document order. */
export function orderedPeriods(present: string[]): string[] {
  const known = PERIODS.filter((p) => present.includes(p));
  const extra = present.filter((p, i) => !(PERIODS as readonly string[]).includes(p) && present.indexOf(p) === i);
  return [...known, ...extra];
}

/** Known stats first, in display order, then any new ones in document order. */
export function orderedStats(present: string[]): string[] {
  const extra = present.filter((s, i) => !(STATS as readonly string[]).includes(s) && present.indexOf(s) === i);
  return [...STATS, ...extra];
}

/**
 * Fixed accent slot (1-8) per statistic, the same on every tab: color follows
 * the stat, never its position. Slots map to the validated categorical palette
 * in styles.css. New stats share slot 8.
 */
export function statSlot(stat: string): number {
  const i = (STATS as readonly string[]).indexOf(stat);
  return i === -1 ? 8 : i + 1;
}

export function isPerGame(period: string): boolean {
  return period === "season_per_game";
}

const whole = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const oneDecimal = new Intl.NumberFormat("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 });

/** Totals are whole numbers; per-game averages always show one decimal (27.0). */
export function formatValue(value: number, period: string): string {
  return isPerGame(period) ? oneDecimal.format(value) : whole.format(value);
}

/** ESPN-style: tied ranks read "T-4". */
export function rankLabel(leader: Pick<Leader, "rank" | "tied">): string {
  return leader.tied ? `T-${leader.rank}` : String(leader.rank);
}

const MONTH_DAY = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const FULL_DATE = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });

/** YYYY-MM-DD is a calendar date: format it in UTC so no time zone shifts the day. */
function utcDate(isoDate: string): Date {
  return new Date(`${isoDate}T00:00:00Z`);
}

export function formatDate(isoDate: string): string {
  return FULL_DATE.format(utcDate(isoDate));
}

/** "Dec 5, 2026" or "Nov 29 – Dec 5, 2026" (or across years: "Dec 28, 2026 – Jan 3, 2027"). */
export function formatRange(start: string, end: string): string {
  if (start === end) return formatDate(end);
  const sameYear = start.slice(0, 4) === end.slice(0, 4);
  const left = sameYear ? MONTH_DAY.format(utcDate(start)) : formatDate(start);
  return `${left} – ${formatDate(end)}`;
}

/** Local date and time of the export, for "Updated ...". */
export function formatTimestamp(iso: string, locale?: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(d);
}

export function teamLabel(leader: Pick<Leader, "team" | "team_name">): string {
  return leader.team ?? leader.team_name ?? "";
}

/** Sentence used for tooltips and screen readers. */
export function describeLeader(leader: Leader, stat: string, period: string): string {
  const { name } = statLabel(stat);
  const unit = isPerGame(period) ? `${name.toLowerCase()} per game` : name.toLowerCase();
  const team = leader.team_name ?? leader.team;
  const games = `${leader.games_played} ${leader.games_played === 1 ? "game" : "games"}`;
  return [
    `${leader.tied ? "Tied for rank" : "Rank"} ${leader.rank}`,
    team ? `${leader.player_name}, ${team}` : leader.player_name,
    `${formatValue(leader.value, period)} ${unit}`,
    games,
  ].join(". ");
}
