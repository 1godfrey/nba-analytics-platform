"""Read-only inspection of local ingestion metadata and files.

    python -m ingestion.src.report                      # overview: coverage summary, statuses, API usage, runs
    python -m ingestion.src.report --coverage           # coverage by season/season type, gaps, timeline
    python -m ingestion.src.report --daily-coverage     # coverage per game date (eligible games)
    python -m ingestion.src.report --failures           # unresolved games by reason, points detail, retries
    python -m ingestion.src.report --integrity          # missing referenced files / unreferenced files
    python -m ingestion.src.report --game-id <uuid>     # one game: state, attempts, versions
    python -m ingestion.src.report --latest-versions    # current published normalized file per game

Never makes API calls and never writes: SQLite is opened with ``mode=ro`` and files
are only read. Does not print configuration values or secrets.

Definitions (see README "Coverage definitions"):

* discovered  - games stored from ``/v1/matches`` (status=finished). Coverage is
  relative to what the source API lists, not proof that every real game exists.
* excluded    - season type in ``BOX_SCORE_EXCLUDED_SEASON_TYPES`` (derived from
  configuration at report time; never written into metadata).
* eligible    - discovered and not excluded.
* published   - has a latest successfully published version (normalized file +
  content hash), regardless of the outcome of the most recent attempt.
* awaiting / failed / pending / processing - the *latest attempt* status of
  eligible games. A published game whose latest refresh failed is counted both
  as published and as failed (reported as "published, latest attempt unresolved").
* coverage %  - published eligible / eligible x 100.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, TextIO

from ingestion.src.config import DEFAULT_PROJECT_ROOT, load_settings
from ingestion.src.exceptions import ConfigurationError
from ingestion.src.metadata import GameRecord, SQLiteMetadataStore
from ingestion.src.models import GameStatus, SourceMatch, is_season_type_excluded
from ingestion.src.storage import LocalStorage, S3Storage, Storage, create_s3_client
from ingestion.src.timeutils import to_utc_iso, utc_date, utc_now

# --------------------------------------------------------------------------- configuration


@dataclass(frozen=True)
class ReportConfig:
    """Non-secret settings the report needs (the API key is never loaded)."""

    db_path: Path
    project_root: Path
    raw_dir: Path
    normalized_dir: Path
    quarantine_dir: Path
    excluded_season_types: tuple[str, ...] = ()
    daily_request_budget: int | None = None
    note: str | None = None
    storage_mode: str = "local"
    s3_bucket_name: str | None = None
    aws_region: str | None = None


def load_report_config(environ: Mapping[str, str] | None = None, env_file: Path | bool | None = True) -> ReportConfig:
    """Settings without requiring ``BBS_API_KEY``; falls back to defaults if configuration is invalid."""
    try:
        s = load_settings(environ, env_file, require_api_key=False)
    except ConfigurationError:
        root = DEFAULT_PROJECT_ROOT
        return ReportConfig(
            db_path=root / "data" / "metadata" / "ingestion.db",
            project_root=root,
            raw_dir=root / "data" / "raw",
            normalized_dir=root / "data" / "normalized",
            quarantine_dir=root / "data" / "quarantine",
            note="configuration could not be loaded; using default paths, no season-type exclusions, budget unknown",
        )
    return ReportConfig(
        db_path=s.metadata_db_path,
        project_root=s.project_root,
        raw_dir=s.raw_dir,
        normalized_dir=s.normalized_dir,
        quarantine_dir=s.quarantine_dir,
        excluded_season_types=s.excluded_season_types,
        daily_request_budget=s.daily_request_budget,
        storage_mode=s.storage_mode,
        s3_bucket_name=s.s3_bucket_name,
        aws_region=s.aws_region,
    )


# --------------------------------------------------------------------------- derived views


@dataclass(frozen=True)
class GameView:
    rec: GameRecord
    excluded: bool
    match: SourceMatch | None

    @property
    def published(self) -> bool:
        return self.rec.has_published_version

    @property
    def eligible(self) -> bool:
        return not self.excluded

    @property
    def unresolved(self) -> bool:
        """Eligible and without any published version."""
        return self.eligible and not self.published

    def teams(self) -> str:
        if self.match is None:
            return "?"
        away = self.match.away.short_name or self.match.away.name
        home = self.match.home.short_name or self.match.home.name
        return f"{away} @ {home}"


def build_views(games: Iterable[GameRecord], excluded_season_types: Iterable[str]) -> list[GameView]:
    excluded = tuple(excluded_season_types)
    views = []
    for g in games:
        try:
            match = g.source_match()
        except ValueError:  # pragma: no cover - stored match JSON is validated on discovery
            match = None
        views.append(GameView(g, is_season_type_excluded(g.season_type, excluded), match))
    return views


@dataclass
class CoverageRow:
    season: int
    season_type: str
    discovered: int = 0
    eligible: int = 0
    published: int = 0
    awaiting: int = 0
    failed: int = 0
    pending: int = 0
    processing: int = 0
    excluded: int = 0
    excluded_published: int = 0
    published_with_unresolved_attempt: int = 0

    @property
    def unpublished(self) -> int:
        return self.eligible - self.published

    @property
    def coverage_pct(self) -> float | None:
        return round(100.0 * self.published / self.eligible, 2) if self.eligible else None


def coverage_rows(views: Sequence[GameView]) -> list[CoverageRow]:
    """One row per (season, season_type). Status columns count eligible games only."""
    rows: dict[tuple[int, str], CoverageRow] = {}
    for v in views:
        key = (v.rec.season, v.rec.season_type)
        row = rows.setdefault(key, CoverageRow(*key))
        row.discovered += 1
        if v.excluded:
            row.excluded += 1
            row.excluded_published += int(v.published)
            continue
        row.eligible += 1
        row.published += int(v.published)
        status = v.rec.status
        row.awaiting += int(status is GameStatus.AWAITING_DATA)
        row.failed += int(status is GameStatus.FAILED)
        row.pending += int(status is GameStatus.PENDING)
        row.processing += int(status is GameStatus.PROCESSING)
        if v.published and status is not GameStatus.SUCCESS:
            row.published_with_unresolved_attempt += 1
    return [rows[k] for k in sorted(rows)]


def total_row(rows: Sequence[CoverageRow]) -> CoverageRow:
    total = CoverageRow(0, "TOTAL")
    for r in rows:
        for name in (
            "discovered",
            "eligible",
            "published",
            "awaiting",
            "failed",
            "pending",
            "processing",
            "excluded",
            "excluded_published",
            "published_with_unresolved_attempt",
        ):
            setattr(total, name, getattr(total, name) + getattr(r, name))
    return total


@dataclass(frozen=True)
class DuplicateGroup:
    """Games the source lists more than once for the same fixture (see README "Known source limitations")."""

    game_ids: tuple[str, ...]
    game_date: date
    description: str


def suspected_duplicates(views: Sequence[GameView]) -> list[DuplicateGroup]:
    """Games sharing date, kickoff and final score with at least one common team id.

    The source has been observed listing a fixture twice under two different team
    records (e.g. two "Portland" teams). This is a *heuristic* for reporting only;
    nothing is filtered or modified.
    """
    buckets: dict[tuple[Any, ...], list[GameView]] = defaultdict(list)
    for v in views:
        m = v.match
        if m is None or m.home_score is None or m.away_score is None:
            continue
        buckets[(m.game_date, m.kickoff_utc, m.home_score, m.away_score)].append(v)
    groups = []
    for members in buckets.values():
        if len(members) < 2:
            continue
        # keep members connected through a shared team id
        linked = [
            a
            for a in members
            if any(
                b is not a
                and b.match is not None
                and a.match is not None
                and (a.match.home.id == b.match.home.id or a.match.away.id == b.match.away.id)
                for b in members
            )
        ]
        if len(linked) >= 2:
            first = linked[0]
            groups.append(
                DuplicateGroup(
                    tuple(sorted(v.rec.game_id for v in linked)),
                    first.rec.game_date,
                    f"{first.teams()} {first.match.away_score if first.match else '?'}-"
                    f"{first.match.home_score if first.match else '?'}",
                )
            )
    return sorted(groups, key=lambda g: (g.game_date, g.game_ids))


def duplicates_of_published(views: Sequence[GameView], groups: Sequence[DuplicateGroup]) -> dict[str, str]:
    """Unresolved eligible game id -> id of a published game in the same suspected-duplicate group."""
    by_id = {v.rec.game_id: v for v in views}
    result: dict[str, str] = {}
    for g in groups:
        published = [gid for gid in g.game_ids if by_id[gid].published and by_id[gid].eligible]
        if not published:
            continue
        for gid in g.game_ids:
            if by_id[gid].unresolved:
                result[gid] = published[0]
    return result


@dataclass
class Timeline:
    season_type: str
    latest_discovered: date | None = None
    latest_fully_published: date | None = None
    complete_through: date | None = None
    first_gap: date | None = None
    oldest_unresolved: GameView | None = None
    latest_publication: datetime | None = None
    latest_successful_attempt: datetime | None = None


def timelines(views: Sequence[GameView]) -> list[Timeline]:
    by_type: dict[str, list[GameView]] = defaultdict(list)
    for v in views:
        if v.eligible:
            by_type[v.rec.season_type].append(v)
    result = []
    for season_type in sorted(by_type):
        members = by_type[season_type]
        t = Timeline(season_type)
        by_date: dict[date, list[GameView]] = defaultdict(list)
        for v in members:
            by_date[v.rec.game_date].append(v)
        t.latest_discovered = max(by_date)
        fully = [d for d, vs in by_date.items() if all(v.published for v in vs)]
        t.latest_fully_published = max(fully) if fully else None
        for d in sorted(by_date):
            if all(v.published for v in by_date[d]):
                t.complete_through = d
            else:
                t.first_gap = d
                break
        unresolved = sorted((v for v in members if v.unresolved), key=lambda v: (v.rec.game_date, v.rec.game_id))
        t.oldest_unresolved = unresolved[0] if unresolved else None
        published_at = [v.rec.published_at for v in members if v.published and v.rec.published_at]
        t.latest_publication = max(published_at) if published_at else None
        success_at = [v.rec.last_success_at for v in members if v.rec.last_success_at]
        t.latest_successful_attempt = max(success_at) if success_at else None
        result.append(t)
    return result


@dataclass
class DailyRow:
    game_date: date
    eligible: int = 0
    published: int = 0
    duplicates_of_published: int = 0

    @property
    def missing(self) -> int:
        return self.eligible - self.published

    @property
    def coverage_pct(self) -> float:
        return round(100.0 * self.published / self.eligible, 2) if self.eligible else 0.0


def daily_coverage(views: Sequence[GameView], dup_map: Mapping[str, str] | None = None) -> list[DailyRow]:
    rows: dict[date, DailyRow] = {}
    for v in views:
        if not v.eligible:
            continue
        row = rows.setdefault(v.rec.game_date, DailyRow(v.rec.game_date))
        row.eligible += 1
        row.published += int(v.published)
        row.duplicates_of_published += int(bool(dup_map and v.rec.game_id in dup_map))
    return [rows[d] for d in sorted(rows)]


# failure categorisation ---------------------------------------------------------------

CATEGORY_BY_CODE = {
    "home_points_mismatch": "points_reconciliation",
    "away_points_mismatch": "points_reconciliation",
    "empty_team_players": "empty_player_arrays",
    "box_schema": "invalid_source_schema",
    "player_schema": "invalid_source_schema",
    "invalid_field_type": "invalid_source_schema",
    "missing_required_stat": "invalid_source_schema",
    "null_required_stat": "invalid_source_schema",
    "unavailable_box_with_players": "invalid_source_schema",
    "duplicate_player_id": "duplicate_player_ids",
    "player_in_both_teams": "duplicate_player_ids",
    "invalid_player_id": "missing_player_identifiers",
    "missing_player_name": "missing_player_identifiers",
    "negative_stat": "invalid_statistics",
    "makes_exceed_attempts": "invalid_statistics",
    "three_pointers_exceed_field_goals": "invalid_statistics",
    "invalid_percentage": "invalid_statistics",
    "players_returned_mismatch": "player_count_mismatch",
    "unassigned_players": "player_count_mismatch",
    "missing_final_score": "missing_final_score",
}
_CODE_RE = re.compile(r"([a-z][a-z0-9_]*)x(\d+)")


def failure_codes(last_error: str | None) -> list[str]:
    if not last_error or "validation failed:" not in last_error:
        return []
    return [m.group(1) for m in _CODE_RE.finditer(last_error.split("validation failed:", 1)[1])]


def categorize(rec: GameRecord) -> str:
    """Primary reason a game has no successful latest attempt."""
    if rec.status is GameStatus.AWAITING_DATA:
        return "box_score_unavailable"
    if rec.status is GameStatus.PENDING:
        return "pending_extraction"
    if rec.status is GameStatus.PROCESSING:
        return "processing_or_interrupted"
    error = rec.last_error or ""
    codes = failure_codes(error)
    if codes:
        return CATEGORY_BY_CODE.get(codes[0], "other_validation")
    if rec.last_attempt_outcome == "INTERRUPTED" or error.startswith("interrupted"):
        return "interrupted"
    error_class = error.split(":", 1)[0]
    if error_class == "ApiNotFoundError":
        return "http_not_found"
    if error_class.startswith("Api") or "Retry" in error_class:
        return "http_or_network"
    if error_class in ("StorageError", "OSError", "PermissionError"):
        return "storage"
    return "other"


@dataclass
class PointsDetail:
    view: GameView
    expected_home: int | None
    expected_away: int | None
    calculated_home: int | None = None
    calculated_away: int | None = None
    request_id: str | None = None
    note: str | None = None

    @staticmethod
    def _diff(calculated: int | None, expected: int | None) -> int | None:
        return calculated - expected if calculated is not None and expected is not None else None

    @property
    def diff_home(self) -> int | None:
        return self._diff(self.calculated_home, self.expected_home)

    @property
    def diff_away(self) -> int | None:
        return self._diff(self.calculated_away, self.expected_away)


def _side_points(players: Any) -> int | None:
    if not isinstance(players, list):
        return None
    total = 0
    for p in players:
        value = p.get("points") if isinstance(p, dict) else None
        if isinstance(value, int) and not isinstance(value, bool):
            total += value
    return total


def points_details(views: Sequence[GameView], storage: Storage) -> list[PointsDetail]:
    details = []
    for v in views:
        if v.rec.status is not GameStatus.FAILED or categorize(v.rec) != "points_reconciliation":
            continue
        d = PointsDetail(v, v.rec.expected_home_points, v.rec.expected_away_points)
        qdir = v.rec.last_quarantine_path
        payload_location = qdir + "/response.json" if qdir else None
        diag_location = qdir + "/validation_errors.json" if qdir else None
        try:
            if payload_location and storage.exists(payload_location):
                data = storage.read_json(payload_location).get("data", {})
            elif v.rec.last_attempt_raw_path and storage.exists(v.rec.last_attempt_raw_path):
                data = storage.read_json(v.rec.last_attempt_raw_path).get("data", {})
            else:
                data = None
                d.note = "no quarantine or raw payload available"
            if isinstance(data, dict):
                d.calculated_home = _side_points(data.get("home"))
                d.calculated_away = _side_points(data.get("away"))
            if diag_location and storage.exists(diag_location):
                d.request_id = storage.read_json(diag_location).get("request_id")
        except (OSError, ValueError, AttributeError) as exc:
            d.note = f"could not read stored payload: {type(exc).__name__}"
        details.append(d)
    return details


# --------------------------------------------------------------------------- output helpers


def _fmt_pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}%"


def _fmt_dt(value: datetime | None) -> str:
    return to_utc_iso(value) if value else "-"


def _print_json(value: object, out: TextIO) -> None:
    out.write(json.dumps(value, indent=2, default=str) + "\n")


def _header(out: TextIO, title: str) -> None:
    out.write(f"\n== {title} ==\n")


COVERAGE_COLUMNS = (
    ("Season", 6),
    ("Season type", 16),
    ("Discovered", 10),
    ("Eligible", 8),
    ("Published", 9),
    ("Unpublished", 11),
    ("Awaiting", 8),
    ("Failed", 6),
    ("Pending", 7),
    ("Excluded", 8),
    ("Coverage", 8),
)


def _coverage_line(r: CoverageRow) -> str:
    cells = [
        "" if r.season == 0 else str(r.season),
        r.season_type,
        str(r.discovered),
        str(r.eligible),
        str(r.published),
        str(r.unpublished),
        str(r.awaiting),
        str(r.failed),
        str(r.pending),
        str(r.excluded),
        _fmt_pct(r.coverage_pct) if r.eligible else "excluded",
    ]
    pairs = enumerate(zip(cells, COVERAGE_COLUMNS, strict=True))
    return "  ".join(c.ljust(w) if i < 2 else c.rjust(w) for i, (c, (_, w)) in pairs)


def write_coverage_table(rows: Sequence[CoverageRow], out: TextIO) -> None:
    out.write("  ".join(n.ljust(w) if i < 2 else n.rjust(w) for i, (n, w) in enumerate(COVERAGE_COLUMNS)) + "\n")
    for r in rows:
        out.write(_coverage_line(r) + "\n")
    if len(rows) > 1:
        out.write(_coverage_line(total_row(rows)) + "\n")


# --------------------------------------------------------------------------- sections


@dataclass
class ReportContext:
    store: SQLiteMetadataStore
    config: ReportConfig
    now: datetime
    season: int | None = None
    views: list[GameView] = field(default_factory=list)
    storage: Storage | None = None

    def load(self) -> ReportContext:
        self.views = build_views(self.store.list_games(season=self.season), self.config.excluded_season_types)
        if self.storage is None:
            self.storage = report_storage(self.config)
        return self

    def area_locations(self) -> tuple[str, str]:
        """(raw, normalized) area locations for listing files in the active storage."""
        if isinstance(self.storage, LocalStorage):
            return self.storage.location_for(self.config.raw_dir), self.storage.location_for(self.config.normalized_dir)
        return "data/raw", "data/normalized"


def report_storage(config: ReportConfig) -> Storage:
    """Read access to the configured storage (S3 reads use the default AWS credential chain)."""
    if config.storage_mode == "s3" and config.s3_bucket_name:
        return S3Storage(config.s3_bucket_name, create_s3_client(config.aws_region))
    return LocalStorage(config.raw_dir, config.normalized_dir, config.quarantine_dir, config.project_root)


def write_config_notes(ctx: ReportContext, out: TextIO) -> None:
    if ctx.config.note:
        out.write(f"Note: {ctx.config.note}\n")
    excluded = ", ".join(ctx.config.excluded_season_types) or "none"
    out.write(f"Excluded season types (BOX_SCORE_EXCLUDED_SEASON_TYPES): {excluded}\n")


def write_api_usage(ctx: ReportContext, out: TextIO) -> None:
    today = utc_date(ctx.now).isoformat()
    used = ctx.store.get_api_usage(today)
    out.write(f"API requests used today (UTC {today}): {used}\n")
    if ctx.config.daily_request_budget is not None:
        remaining = max(0, ctx.config.daily_request_budget - used)
        out.write(
            f"Application request budget remaining today: {remaining} of {ctx.config.daily_request_budget} "
            "(counts this application's requests only)\n"
        )


def overview(ctx: ReportContext, out: TextIO) -> None:
    views = ctx.views
    out.write(f"Games tracked: {len(views)}\n")
    out.write(f"Status counts: {ctx.store.status_counts(ctx.season)}\n")
    season_types: dict[str, int] = dict(Counter(v.rec.season_type for v in views))
    out.write(f"Season types: {season_types}\n")
    published = [v for v in views if v.published]
    out.write(f"Games with a published version: {len(published)}\n")
    out.write(f"Player-game rows in published versions: {sum(v.rec.player_count or 0 for v in published)}\n")
    write_config_notes(ctx, out)
    write_api_usage(ctx, out)
    if views:
        _header(out, "Coverage (eligible = discovered and not excluded)")
        write_coverage_table(coverage_rows(views), out)
    unresolved = sorted((v for v in views if v.unresolved), key=lambda v: (v.rec.game_date, v.rec.game_id))
    if unresolved:
        out.write(f"Unresolved eligible games (first 15 of {len(unresolved)}):\n")
        for v in unresolved[:15]:
            g = v.rec
            out.write(
                f"  {g.game_date} {g.game_id} {g.status.value} attempts={g.attempt_count} "
                f"next_retry_at={_fmt_dt(g.next_retry_at)} error={(g.last_error or '')[:80]}\n"
            )
    out.write("Recent runs:\n")
    for run in ctx.store.list_runs(limit=10):
        out.write(
            f"  {run['started_at']} {run['mode']:<12} {run['status']:<16} exit={run['exit_code']} "
            f"selected={run['games_selected']} new={run['games_succeeded']} unchanged={run['games_unchanged']} "
            f"updated={run['games_updated']} awaiting={run['games_awaiting_data']} failed={run['games_failed']} "
            f"requests={run['api_requests']}\n"
        )


def coverage_report(ctx: ReportContext, out: TextIO) -> None:
    views = ctx.views
    write_config_notes(ctx, out)
    out.write(
        "Coverage is measured against games discovered from the BBS /v1/matches endpoint; it is not proof "
        "that the source lists every real-world NBA game.\n"
    )
    if not views:
        out.write("No games tracked.\n")
        return
    rows = coverage_rows(views)
    _header(out, "Coverage by season and season type")
    write_coverage_table(rows, out)
    total = total_row(rows)
    out.write(
        "Status columns show the latest attempt of eligible games. "
        f"Published games whose latest attempt is not SUCCESS (counted in both): "
        f"{total.published_with_unresolved_attempt}.\n"
    )
    if total.excluded:
        excluded_status = Counter(v.rec.status.value for v in views if v.excluded)
        out.write(
            f"Excluded games: {total.excluded} (latest attempt status before exclusion: {dict(excluded_status)}; "
            f"with a retained published version: {total.excluded_published}). They are not extracted.\n"
        )

    groups = suspected_duplicates(views)
    dup_map = duplicates_of_published(views, groups)
    _header(out, "Suspected duplicate fixtures in the source")
    if not groups:
        out.write("None detected.\n")
    else:
        out.write(
            f"{len(groups)} group(s) of games share date, kickoff, final score and a team id "
            f"({len(dup_map)} unresolved game(s) duplicate a published game). Heuristic only; nothing is filtered.\n"
        )
        for g in groups:
            out.write(f"  {g.game_date} {g.description}: {', '.join(g.game_ids)}\n")
        for row in rows:
            dups = sum(
                1
                for v in views
                if v.rec.game_id in dup_map and (v.rec.season, v.rec.season_type) == (row.season, row.season_type)
            )
            if dups and row.eligible:
                adjusted = row.eligible - dups
                out.write(
                    f"  {row.season} {row.season_type}: coverage excluding {dups} duplicate(s) of published games = "
                    f"{_fmt_pct(round(100.0 * row.published / adjusted, 2) if adjusted else None)} "
                    f"({row.published}/{adjusted})\n"
                )

    _header(out, "Timeline (eligible season types)")
    for t in timelines(views):
        out.write(f"{t.season_type}:\n")
        out.write(f"  Latest discovered completed game date: {t.latest_discovered or '-'}\n")
        out.write(f"  Latest fully published game date: {t.latest_fully_published or '-'}\n")
        gap = f" (first gap: {t.first_gap})" if t.first_gap else ""
        out.write(f"  Every game published through: {t.complete_through or '-'}{gap}\n")
        if t.oldest_unresolved:
            o = t.oldest_unresolved
            out.write(
                f"  Oldest unresolved game: {o.rec.game_date} {o.rec.game_id} {o.teams()} ({o.rec.status.value})\n"
            )
        else:
            out.write("  Oldest unresolved game: -\n")
        out.write(f"  Latest new version published at: {_fmt_dt(t.latest_publication)}\n")
        out.write(f"  Latest successful attempt at: {_fmt_dt(t.latest_successful_attempt)}\n")

    _header(out, "Games missing published data, by date")
    by_date: dict[date, list[GameView]] = defaultdict(list)
    for v in views:
        if v.unresolved:
            by_date[v.rec.game_date].append(v)
    if not by_date:
        out.write("None.\n")
    for d in sorted(by_date):
        out.write(f"  {d} ({len(by_date[d])}):\n")
        for v in sorted(by_date[d], key=lambda v: v.rec.game_id):
            dup = f" [duplicate of published {dup_map[v.rec.game_id]}]" if v.rec.game_id in dup_map else ""
            out.write(f"    {v.rec.game_id} {v.teams()} {v.rec.status.value} {categorize(v.rec)}{dup}\n")
    _header(out, "API usage")
    write_api_usage(ctx, out)


def daily_coverage_report(ctx: ReportContext, out: TextIO) -> None:
    write_config_notes(ctx, out)
    dup_map = duplicates_of_published(ctx.views, suspected_duplicates(ctx.views))
    rows = daily_coverage(ctx.views, dup_map)
    if not rows:
        out.write("No eligible games tracked.\n")
        return
    out.write(f"{'Game date':<10}  {'Eligible':>8}  {'Published':>9}  {'Missing':>7}  {'Dup*':>4}  {'Coverage':>8}\n")
    for r in rows:
        out.write(
            f"{r.game_date.isoformat():<10}  {r.eligible:>8}  {r.published:>9}  {r.missing:>7}  "
            f"{r.duplicates_of_published:>4}  {_fmt_pct(r.coverage_pct):>8}\n"
        )
    complete = sum(1 for r in rows if r.missing == 0)
    out.write(f"Dates fully published: {complete} of {len(rows)}\n")
    out.write("* Dup = missing games that look like source duplicates of a published game on the same date.\n")


def failures_report(ctx: ReportContext, out: TextIO) -> None:
    write_config_notes(ctx, out)
    assert ctx.storage is not None
    unresolved = [v for v in ctx.views if v.eligible and v.rec.status is not GameStatus.SUCCESS]
    dup_map = duplicates_of_published(ctx.views, suspected_duplicates(ctx.views))
    _header(out, "Eligible games whose latest attempt is not SUCCESS, by reason")
    if not unresolved:
        out.write("None.\n")
    by_cat: dict[str, list[GameView]] = defaultdict(list)
    for v in unresolved:
        by_cat[categorize(v.rec)].append(v)
    for cat in sorted(by_cat, key=lambda c: (-len(by_cat[c]), c)):
        members = sorted(by_cat[cat], key=lambda v: (v.rec.game_date, v.rec.game_id))
        out.write(f"{cat}: {len(members)}\n")
        for v in members:
            g = v.rec
            flags = []
            if v.published:
                flags.append("has published version")
            if g.game_id in dup_map:
                flags.append(f"duplicate of published {dup_map[g.game_id]}")
            codes = ",".join(failure_codes(g.last_error))
            out.write(
                f"  {g.game_date} {g.game_id} {v.teams()} {g.season_type} {g.status.value} "
                f"attempts={g.attempt_count} next_retry_at={_fmt_dt(g.next_retry_at)}"
                f"{' codes=' + codes if codes else ''}{' [' + '; '.join(flags) + ']' if flags else ''}\n"
            )

    dq = Counter(code for v in unresolved for code in failure_codes(v.rec.last_error))
    _header(out, "Data-quality failures grouped by validation code")
    out.write((", ".join(f"{c}={n}" for c, n in dq.most_common()) or "None") + "\n")

    details = points_details(ctx.views, ctx.storage)
    _header(out, "Points reconciliation failures")
    if not details:
        out.write("None.\n")
    for d in details:
        g = d.view.rec
        out.write(
            f"  {g.game_id} {g.game_date} {d.view.teams()}\n"
            f"    expected home/away: {d.expected_home}/{d.expected_away}  "
            f"player points home/away: {d.calculated_home}/{d.calculated_away}  "
            f"difference home/away: {d.diff_home}/{d.diff_away}\n"
            f"    request_id={d.request_id or '-'} status={g.status.value} "
            f"published_version={'yes' if d.view.published else 'no'} next_retry_at={_fmt_dt(g.next_retry_at)}"
            f"{' note=' + d.note if d.note else ''}\n"
        )

    _header(out, f"Retry eligibility at {to_utc_iso(ctx.now)}")
    retryable = [v for v in unresolved if v.rec.status in (GameStatus.FAILED, GameStatus.AWAITING_DATA)]
    due = [v for v in retryable if v.rec.is_due(ctx.now)]
    later = sorted((v for v in retryable if not v.rec.is_due(ctx.now)), key=lambda v: v.rec.next_retry_at or ctx.now)
    pending = [v for v in unresolved if v.rec.status is GameStatus.PENDING]
    out.write(f"Due now (retry-failed / incremental / backfill would select): {len(due)}\n")
    for v in sorted(due, key=lambda v: (v.rec.game_date, v.rec.game_id)):
        out.write(f"  {v.rec.game_date} {v.rec.game_id} {v.rec.status.value}\n")
    out.write(f"Not yet due: {len(later)}\n")
    for v in later:
        retry_at = _fmt_dt(v.rec.next_retry_at)
        out.write(f"  {v.rec.game_date} {v.rec.game_id} {v.rec.status.value} next_retry_at={retry_at}\n")
    out.write(f"Pending (never attempted or re-queued; selected by backfill/incremental): {len(pending)}\n")
    excluded = [v for v in ctx.views if v.excluded and not v.published]
    if excluded:
        out.write(f"Excluded by season type (never retried while excluded): {len(excluded)}\n")


def config_is_s3(config: ReportConfig) -> bool:
    return config.storage_mode == "s3"


def integrity_report(ctx: ReportContext, out: TextIO) -> int:
    """Missing referenced files and unreferenced files. Returns 1 if a referenced file is missing."""
    assert ctx.storage is not None
    storage = ctx.storage
    refs = ctx.store.referenced_locations()
    missing: list[tuple[str, str]] = []
    for role, locations in refs.items():
        for loc in sorted(locations):
            exists = storage.exists_prefix(loc) if role == "quarantine" else storage.exists(loc)
            if not exists:
                missing.append((role, loc))
    _header(out, "Files referenced by metadata")
    for role in refs:
        out.write(f"  {role}: {len(refs[role])}\n")
    out.write(f"Missing referenced files: {len(missing)}\n")
    for role, loc in missing:
        out.write(f"  [{role}] {loc}\n")

    raw_area, normalized_area = ctx.area_locations()
    raw = storage.list_locations(f"{raw_area}/box_scores", ".json")
    normalized = storage.list_locations(normalized_area, ".jsonl")
    pages = storage.list_locations(f"{raw_area}/matches", ".json")
    temp = [
        storage.location_for(p) if isinstance(storage, LocalStorage) else str(p)
        for p in storage.find_orphaned_temp_files()
    ]
    raw_refs = refs["current_raw"] | refs["version_raw"] | refs["attempt_raw"]
    _header(out, "Files in storage" if config_is_s3(ctx.config) else "Files on disk")
    out.write(f"Raw box-score payloads: {len(raw)}\n")
    out.write(f"Normalized versions: {len(normalized)}\n")
    out.write(f"Discovery pages (audit trail; not referenced per file by design): {len(pages)}\n")
    historical = [p for p in normalized if p in refs["version_normalized"] and p not in refs["current_normalized"]]
    out.write(f"Historical normalized versions (legitimate, superseded): {len(historical)}\n")
    unref_norm = [p for p in normalized if p not in refs["version_normalized"] and p not in refs["current_normalized"]]
    unref_raw = [p for p in raw if p not in raw_refs]
    out.write(f"Unexpected unreferenced normalized files: {len(unref_norm)}\n")
    for p in unref_norm[:20]:
        out.write(f"  {p}\n")
    out.write(f"Unexpected unreferenced raw payloads: {len(unref_raw)}\n")
    for p in unref_raw[:20]:
        out.write(f"  {p}\n")
    out.write(f"Leftover temp files from interrupted writes (safe to ignore): {len(temp)}\n")
    out.write("Nothing is deleted by this report.\n")
    return 1 if missing else 0


def game_detail(store: SQLiteMetadataStore, game_id: str, out: TextIO) -> bool:
    game = store.get_game(game_id)
    if game is None:
        out.write(f"Game {game_id} is not in the metadata store\n")
        return False
    detail = {k: v for k, v in vars(game).items() if k != "match_json"}
    _print_json(
        {"game": detail, "attempts": store.list_attempts(game_id), "versions": store.list_versions(game_id)}, out
    )
    return True


def latest_versions(store: SQLiteMetadataStore, season: int | None, out: TextIO) -> None:
    """Manifest of the current published version per game (what downstream should load)."""
    for g in store.list_games(season=season):
        if g.has_published_version:
            out.write(f"{g.game_date}\t{g.game_id}\t{g.player_count}\t{g.normalized_file_path}\n")


# --------------------------------------------------------------------------- CLI


def build_parser(config: ReportConfig) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ingestion.src.report",
        description=(__doc__ or "").splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--db", type=Path, default=config.db_path, help="Metadata DB (default: METADATA_DB_PATH).")
    parser.add_argument("--season", type=int)
    parser.add_argument(
        "--excluded-season-types",
        help="Comma-separated override of BOX_SCORE_EXCLUDED_SEASON_TYPES for this report ('' = none).",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--game-id")
    group.add_argument("--latest-versions", action="store_true")
    group.add_argument("--coverage", action="store_true", help="Coverage by season type, gaps, timeline.")
    group.add_argument("--daily-coverage", action="store_true", help="Coverage per game date.")
    group.add_argument("--failures", action="store_true", help="Unresolved games by reason and retry eligibility.")
    group.add_argument("--integrity", action="store_true", help="Missing referenced files and unreferenced files.")
    return parser


def main(
    argv: Sequence[str] | None = None,
    out: TextIO = sys.stdout,
    *,
    config: ReportConfig | None = None,
    now: datetime | None = None,
) -> int:
    config = config or load_report_config()
    args = build_parser(config).parse_args(argv)
    if args.excluded_season_types is not None:
        override = tuple(sorted({s.strip() for s in args.excluded_season_types.split(",") if s.strip()}))
        config = ReportConfig(**{**vars(config), "excluded_season_types": override})
    if not args.db.is_file():
        out.write(f"Metadata database not found: {args.db}\n")
        return 1
    store = SQLiteMetadataStore(args.db, read_only=True)
    try:
        if args.game_id:
            return 0 if game_detail(store, args.game_id, out) else 1
        if args.latest_versions:
            latest_versions(store, args.season, out)
            return 0
        ctx = ReportContext(store, config, now or utc_now(), args.season).load()
        if args.coverage:
            coverage_report(ctx, out)
        elif args.daily_coverage:
            daily_coverage_report(ctx, out)
        elif args.failures:
            failures_report(ctx, out)
        elif args.integrity:
            return integrity_report(ctx, out)
        else:
            overview(ctx, out)
        return 0
    except sqlite3.DatabaseError as exc:
        out.write(f"Cannot read metadata database {args.db}: {exc}\n")
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
