import { useId, useMemo, useRef, useState } from "react";
import { scaleLinear } from "d3-scale";
import type { Board, Leader } from "../types";
import { describeLeader, formatValue, isPerGame, rankLabel, statLabel, teamLabel } from "../format";

// Bars take at most this share of the track; the rest is room for the value
// label at the bar tip, so a label never overflows the card.
const MAX_BAR_PCT = 78;

interface Props {
  stat: string;
  period: string;
  board: Board | undefined;
}

interface Tip {
  leader: Leader;
  x: number;
  y: number;
}

/**
 * One leaderboard: a ranked horizontal bar chart (one series, one color),
 * value at each bar tip, a tooltip on hover and keyboard focus, and a table
 * view with every value (including games played).
 */
export function BoardCard({ stat, period, board }: Props) {
  const titleId = useId();
  const tipId = useId();
  const cardRef = useRef<HTMLElement>(null);
  const [view, setView] = useState<"chart" | "table">("chart");
  const [tip, setTip] = useState<Tip | null>(null);
  const { name, abbr } = statLabel(stat);
  const leaders = useMemo(() => board?.leaders ?? [], [board]);

  const x = useMemo(() => {
    const max = Math.max(0, ...leaders.map((l) => l.value));
    return scaleLinear()
      .domain([0, max || 1])
      .range([0, MAX_BAR_PCT]);
  }, [leaders]);

  function showTip(leader: Leader, clientX: number, clientY: number) {
    const box = cardRef.current?.getBoundingClientRect();
    if (!box) return;
    setTip({ leader, x: clientX - box.left, y: clientY - box.top });
  }

  function showTipForRow(leader: Leader, row: HTMLElement) {
    const r = row.getBoundingClientRect();
    showTip(leader, r.left + r.width / 2, r.top);
  }

  return (
    <section className="card" aria-labelledby={titleId} ref={cardRef}>
      <header className="card-head">
        <h3 id={titleId}>
          {name}
          {isPerGame(period) ? " per game" : ""} <abbr title={name}>{abbr}</abbr>
        </h3>
        {leaders.length > 0 && (
          <button
            type="button"
            className="view-toggle"
            aria-pressed={view === "table"}
            onClick={() => setView(view === "chart" ? "table" : "chart")}
          >
            {view === "chart" ? "Table" : "Chart"}
          </button>
        )}
      </header>

      {leaders.length === 0 ? (
        <p className="empty">No leaders for this period yet.</p>
      ) : view === "chart" ? (
        <ol className="bars" onPointerLeave={() => setTip(null)}>
          {leaders.map((l) => (
            <li
              key={l.player_id}
              className={tip?.leader.player_id === l.player_id ? "row active" : "row"}
              tabIndex={0}
              aria-describedby={tip?.leader.player_id === l.player_id ? tipId : undefined}
              onPointerMove={(e) => showTip(l, e.clientX, e.clientY)}
              onFocus={(e) => showTipForRow(l, e.currentTarget)}
              onBlur={() => setTip(null)}
            >
              <div className="row-label">
                <span className="rank">{rankLabel(l)}</span>
                <span className="player">{l.player_name}</span>
                <span className="team">{teamLabel(l)}</span>
              </div>
              <div className="track">
                <div className="bar" style={{ width: `${x(l.value)}%` }} />
                <span className="value">{formatValue(l.value, period)}</span>
              </div>
            </li>
          ))}
        </ol>
      ) : (
        <table className="board-table">
          <caption className="visually-hidden">
            {name} leaders{isPerGame(period) ? " per game" : ""}
          </caption>
          <thead>
            <tr>
              <th scope="col">Rank</th>
              <th scope="col">Player</th>
              <th scope="col">Team</th>
              <th scope="col" className="num">
                {abbr}
              </th>
              <th scope="col" className="num">
                <abbr title="Games played">GP</abbr>
              </th>
            </tr>
          </thead>
          <tbody>
            {leaders.map((l) => (
              <tr key={l.player_id}>
                <td>{rankLabel(l)}</td>
                <th scope="row">{l.player_name}</th>
                <td>{l.team_name ?? l.team ?? ""}</td>
                <td className="num">{formatValue(l.value, period)}</td>
                <td className="num">{l.games_played}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {tip && view === "chart" && (
        <div id={tipId} role="tooltip" className="tooltip" style={{ left: tip.x, top: tip.y }}>
          <strong className="tip-value" aria-hidden="true">
            {formatValue(tip.leader.value, period)} {abbr}
            {isPerGame(period) ? " per game" : ""}
          </strong>
          <span className="tip-name" aria-hidden="true">{tip.leader.player_name}</span>
          <span className="tip-meta" aria-hidden="true">
            {[tip.leader.team_name ?? tip.leader.team, `${tip.leader.games_played} GP`, tip.leader.tied ? "tied" : null]
              .filter(Boolean)
              .join(" · ")}
          </span>
          <span className="visually-hidden">{describeLeader(tip.leader, stat, period)}</span>
        </div>
      )}
    </section>
  );
}
