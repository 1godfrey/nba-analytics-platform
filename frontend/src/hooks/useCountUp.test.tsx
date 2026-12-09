import { describe, expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import { useCountUp } from "./useCountUp";

describe("useCountUp", () => {
  it("returns the final value at once when motion is reduced", () => {
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("reduce"), media: q }));
    const { result } = renderHook(() => useCountUp(36.3, 500));
    expect(result.current).toBe(36.3);
    vi.unstubAllGlobals();
  });

  it("returns the final value when matchMedia is unavailable", () => {
    const { result } = renderHook(() => useCountUp(726));
    expect(result.current).toBe(726);
  });

  it("starts from zero when motion is allowed", () => {
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: false, media: q }));
    const { result } = renderHook(() => useCountUp(10, 10_000));
    expect(result.current).toBe(0);
    vi.unstubAllGlobals();
  });
});
