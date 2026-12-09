import { describe, expect, it } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { BoardCard } from "./BoardCard";
import { fixtureDoc } from "../test/fixture";

const board = fixtureDoc().boards[0]!;

describe("BoardCard", () => {
  it("draws one bar per leader, longest for the leader, value at the tip", () => {
    const { container } = render(<BoardCard stat="points" period="latest_game_day" board={board} />);
    const rows = screen.getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(within(rows[0]!).getByText("Jayson Tatum")).toBeTruthy();
    expect(within(rows[0]!).getByText("27")).toBeTruthy();
    const widths = [...container.querySelectorAll<HTMLElement>(".bar")].map((b) => parseFloat(b.style.width));
    expect(widths[0]).toBeCloseTo(78);
    expect(widths[1]).toBeLessThan(widths[0]!);
  });

  it("colors the card by its stat and marks the leader", () => {
    const { container } = render(<BoardCard stat="rebounds" period="latest_game_day" board={board} index={2} />);
    const card = container.querySelector<HTMLElement>(".card")!;
    expect(card.dataset.slot).toBe("2");
    expect(card.style.getPropertyValue("--i")).toBe("2");
    expect(container.querySelectorAll(".row.leader")).toHaveLength(1);
  });

  it("marks ties", () => {
    render(<BoardCard stat="points" period="latest_game_day" board={board} />);
    expect(screen.getAllByText("T-2")).toHaveLength(2);
  });

  it("shows a tooltip on keyboard focus", () => {
    render(<BoardCard stat="points" period="latest_game_day" board={board} />);
    fireEvent.focus(screen.getAllByRole("listitem")[0]!);
    expect(screen.getByRole("tooltip").textContent).toContain("Rank 1. Jayson Tatum, Boston Celtics. 27 points. 1 game");
  });

  it("switches to a table with games played", () => {
    render(<BoardCard stat="points" period="latest_game_day" board={board} />);
    fireEvent.click(screen.getByRole("button", { name: "Table" }));
    const table = screen.getByRole("table");
    expect(within(table).getAllByRole("row")).toHaveLength(4);
    expect(within(table).getByText("Boston Celtics")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Chart" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("says so when a board has no leaders", () => {
    render(<BoardCard stat="blocks" period="latest_game_day" board={undefined} />);
    expect(screen.getByText("No leaders for this period yet.")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });
});
