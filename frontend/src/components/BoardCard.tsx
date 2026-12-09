import { useId, useMemo, useRef, useState, type CSSProperties, type FocusEvent, type PointerEvent } from "react";
import { scaleLinear } from "d3-scale";
import type { Board, Leader } from "../types";
import { describeLeader, formatValue, isPerGame, rankLabel, statLabel, statSlot, teamLabel } from "../format";
import { useCountUp } from "../hooks/useCountUp";

// Bars take at most this share of the track; the rest is room for the value
// label at the bar tip, so a label never overflows the card.
const MAX_BAR_PCT = 78;

// Entrance choreography (ms). CSS uses the same numbers through --i / --r.
const CARD_STAGGER = 70;
const ROW_START = 250;
const ROW_STAGGER = 80;
const BAR_GROW = 700;

interface Props {
  stat: string;
  period: string;
  board: Board | undefined;
  /** Position in the grid, for the staggered entrance. */
  index?: number;
}

interface Tip {
  leader: Leader;
  x: number;
  y: number;
}

type Vars = CSSProperties & Record<`--${string}`, string | number>;

/**
 * One leaderboard: a ranked horizontal bar chart (one series in the stat's own
 * accent color), value at each bar tip, a tooltip on hover and keyboard focus,
 * and a table view with every value (including games played).
 */
export function BoardCard({ stat, period, board, index = 0 }: Props) {
  const titleId = useId();
  const tipId = useId();
  const cardRef = useRef<HTMLElement>(null);
  const [view, setView] = useState<"chart" | "table">("chart");
  const [tip, setTip] = useState<Tip | null>(null);
  const { name, abbr } = statLabel(stat);
  const leaders = useMemo(() => board?.leaders ?? [], [board]);
  const perGame = isPerGame(period);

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

  const cardStyle: Vars = { "--i": index };

  return (
    <section className="card" data-slot={statSlot(stat)} aria-labelledby={titleId} ref={cardRef} style={cardStyle}>
      <header className="card-head">
        <h3 id={titleId}>
          <span className="stat-badge" aria-hidden="true">
            {abbr}
          </span>
          <span className="stat-name">
            {name}
            {perGame ? " per game" : ""}
          </span>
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
          {leaders.map((l, r) => (
            <BarRow
              key={l.player_id}
              leader={l}
              row={r}
              card={index}
              period={period}
              width={x(l.value)}
              active={tip?.leader.player_id === l.player_id}
              tipId={tipId}
              onPointerMove={(e) => showTip(l, e.clientX, e.clientY)}
              onFocus={(e) => {
                const rect = e.currentTarget.getBoundingClientRect();
                showTip(l, rect.left + rect.width / 2, rect.top);
              }}
              onBlur={() => setTip(null)}
            />
          ))}
        </ol>
      ) : (
        <table className="board-table">
          <caption className="visually-hidden">
            {name} leaders{perGame ? " per game" : ""}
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
            {perGame ? " per game" : ""}
          </strong>
          <span className="tip-name" aria-hidden="true">
            {tip.leader.player_name}
          </span>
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

interface RowProps {
  leader: Leader;
  row: number;
  card: number;
  period: string;
  width: number;
  active: boolean;
  tipId: string;
  onPointerMove: (e: PointerEvent<HTMLLIElement>) => void;
  onFocus: (e: FocusEvent<HTMLLIElement>) => void;
  onBlur: () => void;
}

function BarRow({ leader, row, card, period, width, active, tipId, onPointerMove, onFocus, onBlur }: RowProps) {
  // The number counts up while its bar grows (final value straight away when
  // motion is reduced).
  const shown = useCountUp(leader.value, card * CARD_STAGGER + ROW_START + row * ROW_STAGGER, BAR_GROW);
  const classes = ["row", active ? "active" : "", leader.rank === 1 ? "leader" : ""].filter(Boolean).join(" ");
  const style: Vars = { "--r": row };

  return (
    <li
      className={classes}
      style={style}
      tabIndex={0}
      aria-describedby={active ? tipId : undefined}
      onPointerMove={onPointerMove}
      onFocus={onFocus}
      onBlur={onBlur}
    >
      <div className="row-label">
        <span className="rank">{rankLabel(leader)}</span>
        <span className="player">{leader.player_name}</span>
        <span className="team">{teamLabel(leader)}</span>
      </div>
      <div className="track">
        <div className="bar" style={{ width: `${width}%` }} />
        <span className="value">{formatValue(shown, period)}</span>
      </div>
    </li>
  );
}
