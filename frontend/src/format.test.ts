import { describe, expect, it } from "vitest";
import {
  describeLeader,
  formatDate,
  formatRange,
  formatValue,
  orderedPeriods,
  orderedStats,
  periodLabel,
  rankLabel,
  statLabel,
  statSlot,
} from "./format";

describe("format", () => {
  it("shows totals whole and per-game averages with one decimal", () => {
    expect(formatValue(726, "season_total")).toBe("726");
    expect(formatValue(1234, "season_total")).toBe("1,234");
    expect(formatValue(27, "season_per_game")).toBe("27.0");
    expect(formatValue(36.3, "season_per_game")).toBe("36.3");
  });

  it("labels ties ESPN-style", () => {
    expect(rankLabel({ rank: 4, tied: true })).toBe("T-4");
    expect(rankLabel({ rank: 1, tied: false })).toBe("1");
  });

  it("formats calendar dates without a time-zone shift", () => {
    expect(formatDate("2026-12-05")).toBe("Dec 5, 2026");
    expect(formatRange("2026-11-29", "2026-12-05")).toBe("Nov 29 – Dec 5, 2026");
    expect(formatRange("2026-12-05", "2026-12-05")).toBe("Dec 5, 2026");
    expect(formatRange("2026-12-28", "2027-01-03")).toBe("Dec 28, 2026 – Jan 3, 2027");
  });

  it("orders known periods and stats first and keeps new ones", () => {
    expect(orderedPeriods(["season_total", "brand_new", "latest_game_day"])).toEqual([
      "latest_game_day",
      "season_total",
      "brand_new",
    ]);
    expect(orderedStats(["points", "dunks"]).slice(-2)).toEqual(["three_pointers_made", "dunks"]);
  });

  it("falls back to readable labels for unknown keys", () => {
    expect(periodLabel("last_30_days")).toBe("Last 30 days");
    expect(statLabel("dunks")).toEqual({ name: "Dunks", abbr: "DUNK" });
  });

  it("describes a leader in one sentence", () => {
    const s = describeLeader(
      { rank: 2, tied: true, player_id: "p", player_name: "A Player", team: "BOS", team_name: "Boston Celtics", value: 27, games_played: 20 },
      "points",
      "season_per_game",
    );
    expect(s).toBe("Tied for rank 2. A Player, Boston Celtics. 27.0 points per game. 20 games");
  });

  it("gives every stat its own fixed accent slot", () => {
    expect(statSlot("points")).toBe(1);
    expect(statSlot("three_pointers_made")).toBe(7);
    expect(statSlot("dunks")).toBe(8);
  });
});
