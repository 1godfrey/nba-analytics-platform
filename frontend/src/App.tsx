import { useCallback, useEffect, useMemo, useState } from "react";
import { BoardCard } from "./components/BoardCard";
import { PeriodTabs, tabId } from "./components/PeriodTabs";
import { DATA_URL, fetchLeaderboards } from "./data";
import { formatDate, formatRange, formatTimestamp, isPerGame, orderedPeriods, orderedStats, periodLabel } from "./format";
import type { LeaderboardsDoc } from "./types";

type State =
  | { status: "loading"; doc: LeaderboardsDoc | null }
  | { status: "error"; doc: LeaderboardsDoc | null; message: string }
  | { status: "ready"; doc: LeaderboardsDoc };

const PANEL_ID = "period-panel";

function periodFromHash(): string | null {
  const m = /period=([a-z0-9_]+)/.exec(window.location.hash);
  return m?.[1] ?? null;
}

export function App() {
  const [state, setState] = useState<State>({ status: "loading", doc: null });
  const [period, setPeriod] = useState<string | null>(periodFromHash);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const ctrl = new AbortController();
    fetchLeaderboards(DATA_URL, ctrl.signal)
      .then((doc) => setState({ status: "ready", doc }))
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        const message = err instanceof Error ? err.message : "Could not load leaderboards";
        setState((s) => ({ status: "error", doc: s.doc, message }));
      });
    return () => ctrl.abort();
  }, [attempt]);

  // Follow #period=... when it changes without a reload (back/forward, edited links).
  useEffect(() => {
    const onHash = () => setPeriod(periodFromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const retry = useCallback(() => {
    setState((s) => ({ status: "loading", doc: s.doc }));
    setAttempt((a) => a + 1);
  }, []);

  const doc = state.doc;
  const periods = useMemo(() => (doc ? orderedPeriods(doc.boards.map((b) => b.period)) : []), [doc]);
  const selected = period && periods.includes(period) ? period : (periods[0] ?? null);

  const selectPeriod = useCallback((p: string) => {
    setPeriod(p);
    window.history.replaceState(null, "", `#period=${p}`);
  }, []);

  const boards = useMemo(() => (doc && selected ? doc.boards.filter((b) => b.period === selected) : []), [doc, selected]);
  const stats = useMemo(() => orderedStats(boards.map((b) => b.stat)), [boards]);
  const range = boards[0] ? formatRange(boards[0].period_start, boards[0].period_end) : null;

  return (
    <div className="page">
      <header className="masthead">
        <p className="eyebrow">{doc ? `${doc.season} ${doc.season_type}` : "NBA stat leaders"}</p>
        <h1>
          <span className="title-solid">NBA</span> <span className="title-outline">Leaderboards</span>
        </h1>
        {doc && (
          <p className="meta">
            <span className="chip">
              <span className="pulse" aria-hidden="true" />
              Games through {formatDate(doc.data_through)}
            </span>
            <span className="updated">Updated {formatTimestamp(doc.generated_at)}</span>
          </p>
        )}
      </header>

      {state.status === "error" && (
        <div className="notice" role="alert">
          <p>
            {doc ? "Could not refresh the leaderboards. Showing the last loaded data." : "The leaderboards could not be loaded."}{" "}
            <span className="notice-detail">({state.message})</span>
          </p>
          <button type="button" onClick={retry}>
            Try again
          </button>
        </div>
      )}

      {!doc && state.status === "loading" && (
        <div className="loading" role="status">
          <span className="ball" aria-hidden="true" />
          <span className="ball-shadow" aria-hidden="true" />
          <span>Loading leaderboards…</span>
        </div>
      )}

      {doc && selected && (
        <main className={state.status === "loading" ? "refreshing" : undefined}>
          <PeriodTabs periods={periods} selected={selected} onSelect={selectPeriod} panelId={PANEL_ID} />
          <div id={PANEL_ID} role="tabpanel" aria-labelledby={tabId(selected)} className="panel">
            <p className="panel-meta" key={selected}>
              <span className="panel-title">{periodLabel(selected)}</span>
              {range && <span> · {range}</span>}
              {isPerGame(selected) && (
                <span>
                  {" "}
                  · Qualified players only (appeared in at least {Math.round(doc.rules.min_games_pct * 100)}% of their team&apos;s
                  games)
                </span>
              )}
            </p>
            <div className="grid">
              {stats.map((s, i) => (
                <BoardCard
                  key={`${selected}-${s}`}
                  index={i}
                  stat={s}
                  period={selected}
                  board={boards.find((b) => b.stat === s)}
                />
              ))}
            </div>
          </div>
        </main>
      )}

      <footer className="footer">
        {doc && (
          <p>
            Top {doc.rules.leaderboard_size} per statistic. Ties share a rank (shown as T-4) and every player tied at the
            cutoff is listed, so a board can show more than {doc.rules.leaderboard_size}. Last 7 days ends on the latest game
            day.
          </p>
        )}
        <p>
          Data: Big Balls Sports Data API, refreshed daily. <a href={DATA_URL}>Download the JSON</a>.
        </p>
      </footer>
    </div>
  );
}
