import { useEffect, useState } from "react";

function prefersMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
  return !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

const easeOutCubic = (t: number) => 1 - (1 - t) ** 3;

/**
 * Animates a number from 0 to `target` after `delayMs`. Returns the target
 * straight away when motion is reduced or unavailable (tests, old browsers),
 * so the final value is never gated on the animation.
 */
export function useCountUp(target: number, delayMs = 0, durationMs = 800): number {
  const [animate] = useState(prefersMotion);
  const [value, setValue] = useState(animate ? 0 : target);

  useEffect(() => {
    if (!animate) {
      setValue(target);
      return;
    }
    let frame = 0;
    let start: number | null = null;
    const tick = (now: number) => {
      if (start === null) start = now + delayMs;
      const t = Math.min(1, Math.max(0, (now - start) / durationMs));
      setValue(target * easeOutCubic(t));
      if (t < 1) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [animate, target, delayMs, durationMs]);

  return value;
}
