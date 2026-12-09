import { useRef, type KeyboardEvent } from "react";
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

/** WAI-ARIA tabs: arrow keys move between tabs, Home/End jump, roving tabindex. */
export function PeriodTabs({ periods, selected, onSelect, panelId }: Props) {
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});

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

  return (
    <div className="tabs" role="tablist" aria-label="Period" onKeyDown={onKeyDown}>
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
