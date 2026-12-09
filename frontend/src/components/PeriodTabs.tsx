import { useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { periodLabel } from "../format";

interface Props {
  periods: string[];
  selected: string;
  onSelect: (period: string) => void;
  panelId: string;
}

export function tabId(period: string): string {
  return `tab-${period}`;
}

interface Indicator {
  x: number;
  y: number;
  w: number;
  h: number;
}

/**
 * WAI-ARIA tabs (arrow keys, Home/End, roving tabindex) drawn as a segmented
 * control. A pill slides under the selected tab; its position is measured, so
 * it follows wrapping and resizing.
 */
export function PeriodTabs({ periods, selected, onSelect, panelId }: Props) {
  const listRef = useRef<HTMLDivElement>(null);
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});
  const [ind, setInd] = useState<Indicator | null>(null);

  useLayoutEffect(() => {
    const measure = () => {
      const el = refs.current[selected];
      if (!el || el.offsetWidth === 0) return;
      setInd({ x: el.offsetLeft, y: el.offsetTop, w: el.offsetWidth, h: el.offsetHeight });
    };
    measure();
    if (typeof ResizeObserver === "undefined" || !listRef.current) return;
    const ro = new ResizeObserver(measure);
    ro.observe(listRef.current);
    return () => ro.disconnect();
  }, [selected, periods]);

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const i = periods.indexOf(selected);
    let next: number | null = null;
    if (e.key === "ArrowRight") next = (i + 1) % periods.length;
    else if (e.key === "ArrowLeft") next = (i - 1 + periods.length) % periods.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = periods.length - 1;
    if (next === null) return;
    e.preventDefault();
    const p = periods[next];
    if (p === undefined) return;
    onSelect(p);
    refs.current[p]?.focus();
  }

  const indicatorStyle: CSSProperties | undefined = ind
    ? { width: ind.w, height: ind.h, transform: `translate(${ind.x}px, ${ind.y}px)` }
    : undefined;

  return (
    <div className="tabs" role="tablist" aria-label="Period" onKeyDown={onKeyDown} ref={listRef}>
      {ind && <span className="tab-indicator" aria-hidden="true" style={indicatorStyle} />}
      {periods.map((p) => (
        <button
          key={p}
          ref={(el) => {
            refs.current[p] = el;
          }}
          id={tabId(p)}
          type="button"
          role="tab"
          aria-selected={p === selected}
          aria-controls={panelId}
          tabIndex={p === selected ? 0 : -1}
          className="tab"
          onClick={() => onSelect(p)}
        >
          {periodLabel(p)}
        </button>
      ))}
    </div>
  );
}
