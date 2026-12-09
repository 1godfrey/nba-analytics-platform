import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { App } from "./App";
import { fixtureDoc } from "./test/fixture";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

function okResponse() {
  return new Response(JSON.stringify(fixtureDoc()), { status: 200 });
}

describe("App", () => {
  it("loads the document and shows the first period", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(okResponse()));
    render(<App />);
    expect(screen.getByRole("status").textContent).toContain("Loading");
    expect(await screen.findByText("Jayson Tatum")).toBeTruthy();
    expect(screen.getByText(/Games through Dec 5, 2026/)).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Latest game day" }).getAttribute("aria-selected")).toBe("true");
    // all seven stat cards render, empty ones say so
    expect(screen.getAllByRole("heading", { level: 3 })).toHaveLength(7);
  });

  it("switches period with the keyboard and remembers it in the URL", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(okResponse()));
    render(<App />);
    const tab = await screen.findByRole("tab", { name: "Latest game day" });
    fireEvent.keyDown(tab, { key: "ArrowRight" });
    expect(screen.getByRole("tab", { name: "Per game" }).getAttribute("aria-selected")).toBe("true");
    expect(screen.getByText("Luka Doncic")).toBeTruthy();
    expect(screen.getByText("36.3")).toBeTruthy();
    expect(window.location.hash).toBe("#period=season_per_game");
  });

  it("follows the URL hash when it changes", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(okResponse()));
    render(<App />);
    await screen.findByText("Jayson Tatum");
    window.location.hash = "#period=season_per_game";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
    expect(await screen.findByText("Luka Doncic")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Per game" }).getAttribute("aria-selected")).toBe("true");
  });

  it("shows an error with a working retry", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response("nope", { status: 503 }))
      .mockResolvedValueOnce(okResponse());
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);
    expect((await screen.findByRole("alert")).textContent).toContain("HTTP 503");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Jayson Tatum")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
