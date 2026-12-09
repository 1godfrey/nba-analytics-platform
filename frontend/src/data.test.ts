import { describe, expect, it, vi } from "vitest";
import { fetchLeaderboards, parseLeaderboards, SchemaError } from "./data";
import { fixtureDoc } from "./test/fixture";

describe("parseLeaderboards", () => {
  it("accepts a valid v1 document", () => {
    const doc = parseLeaderboards(fixtureDoc());
    expect(doc.data_through).toBe("2026-12-05");
    expect(doc.boards).toHaveLength(2);
    expect(doc.boards[0]?.leaders[1]?.tied).toBe(true);
  });

  it("ignores fields added later to v1", () => {
    const raw = { ...fixtureDoc(), new_top_level: 1 } as Record<string, unknown>;
    const doc = parseLeaderboards(raw);
    expect("new_top_level" in doc).toBe(false);
  });

  it("rejects another schema_version", () => {
    expect(() => parseLeaderboards({ ...fixtureDoc(), schema_version: "2" })).toThrow(SchemaError);
  });

  it("rejects a leader with a missing value, naming where", () => {
    const raw = fixtureDoc() as unknown as { boards: { leaders: Record<string, unknown>[] }[] };
    delete raw.boards[0]!.leaders[0]!.value;
    expect(() => parseLeaderboards(raw)).toThrow("boards[0].leaders[0].value must be a number");
  });

  it("rejects a malformed date", () => {
    expect(() => parseLeaderboards({ ...fixtureDoc(), data_through: "Dec 5" })).toThrow("YYYY-MM-DD");
  });

  it("allows a missing team", () => {
    const raw = fixtureDoc();
    raw.boards[0]!.leaders[0]!.team = null;
    expect(parseLeaderboards(raw).boards[0]?.leaders[0]?.team).toBeNull();
  });
});

describe("fetchLeaderboards", () => {
  it("parses a successful response", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(fixtureDoc()), { status: 200 })));
    const doc = await fetchLeaderboards("https://example.test/v1/leaderboards.json");
    expect(doc.season).toBe(2026);
    vi.unstubAllGlobals();
  });

  it("reports the HTTP status on failure", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("denied", { status: 403 })));
    await expect(fetchLeaderboards("https://example.test/x.json")).rejects.toThrow("HTTP 403");
    vi.unstubAllGlobals();
  });

  it("reports invalid JSON as a schema error", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("<html>", { status: 200 })));
    await expect(fetchLeaderboards("https://example.test/x.json")).rejects.toThrow(SchemaError);
    vi.unstubAllGlobals();
  });
});
