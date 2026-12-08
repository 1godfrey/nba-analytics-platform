"""Persistent ingestion metadata (SQLite implementation).

The :class:`MetadataStore` protocol is the contract; :class:`SQLiteMetadataStore`
is the Phase 1 implementation. A Snowflake implementation (``METADATA`` schema,
e.g. ``METADATA.NBA_GAME_INGESTION_LOG``) can later implement the same protocol.

Tables
------
``games``           one row per game_id: discovery metadata, current ingestion
                    status (outcome of the *latest attempt*), and the *latest
                    successfully published version* (``latest_content_hash``,
                    ``raw_file_path``, ``normalized_file_path``). A failed or
                    unavailable refresh changes ``status`` but never clears the
                    published-version columns.
``game_versions``   every published (game_id, content_hash) version.
``game_attempts``   every extraction attempt with its outcome.
``ingestion_runs``  run history and counters.
``api_usage``       persistent per-UTC-day request counter (budget enforcement).
``run_lock``        single-row lock preventing concurrent ingestion runs.

Each write happens inside ``BEGIN IMMEDIATE`` ... ``COMMIT``; failures roll back.
Connections are opened per operation, which keeps Windows file handles short-lived
and makes the store safe to use from multiple processes.

Files and SQLite are *not* one distributed transaction. Files are always written
first (immutable, content-addressed, atomic), metadata second. If the process dies
in between, the game remains ``PROCESSING``; :meth:`recover_interrupted` marks it
``FAILED`` (immediately retryable) and the retry re-uses the already written files.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, fields
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from ingestion.src.exceptions import BudgetExhaustedError, ConcurrentRunError, MetadataError
from ingestion.src.models import AttemptOutcome, GameStatus, RunStatus, SourceMatch
from ingestion.src.timeutils import parse_utc_iso, to_utc_iso

SCHEMA_VERSION = 1
LOCK_NAME = "ingestion"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_info (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS games (
    game_id TEXT PRIMARY KEY,
    game_date TEXT NOT NULL,
    season INTEGER NOT NULL,
    season_type TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING','PROCESSING','SUCCESS','AWAITING_DATA','FAILED')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    expected_home_points INTEGER,
    expected_away_points INTEGER,
    player_count INTEGER,
    first_attempt_at TEXT,
    last_attempt_at TEXT,
    last_success_at TEXT,
    source_first_written_at TEXT,
    source_last_updated_at TEXT,
    latest_content_hash TEXT,
    normalized_hash TEXT,
    raw_file_path TEXT,
    normalized_file_path TEXT,
    published_at TEXT,
    last_error TEXT,
    next_retry_at TEXT,
    last_attempt_outcome TEXT,
    last_attempt_content_hash TEXT,
    last_attempt_raw_path TEXT,
    last_quarantine_path TEXT,
    home_team_id TEXT,
    home_team_name TEXT,
    home_team_abbreviation TEXT,
    away_team_id TEXT,
    away_team_name TEXT,
    away_team_abbreviation TEXT,
    kickoff_utc TEXT,
    match_json TEXT NOT NULL,
    discovered_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_games_season_status ON games (season, status);
CREATE INDEX IF NOT EXISTS idx_games_date ON games (game_date);

CREATE TABLE IF NOT EXISTS game_versions (
    game_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    normalized_hash TEXT NOT NULL,
    raw_file_path TEXT NOT NULL,
    normalized_file_path TEXT NOT NULL,
    player_count INTEGER NOT NULL,
    source_first_written_at TEXT,
    source_last_updated_at TEXT,
    published_at TEXT NOT NULL,
    run_id TEXT NOT NULL,
    PRIMARY KEY (game_id, content_hash)
);

CREATE TABLE IF NOT EXISTS game_attempts (
    attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    game_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    outcome TEXT,
    content_hash TEXT,
    request_id TEXT,
    error_class TEXT,
    error_message TEXT,
    raw_file_path TEXT,
    quarantine_path TEXT
);
CREATE INDEX IF NOT EXISTS idx_attempts_game ON game_attempts (game_id);
CREATE INDEX IF NOT EXISTS idx_attempts_run ON game_attempts (run_id);

CREATE TABLE IF NOT EXISTS ingestion_runs (
    run_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    season INTEGER,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    status TEXT NOT NULL,
    games_discovered INTEGER NOT NULL DEFAULT 0,
    games_selected INTEGER NOT NULL DEFAULT 0,
    games_processed INTEGER NOT NULL DEFAULT 0,
    games_succeeded INTEGER NOT NULL DEFAULT 0,
    games_unchanged INTEGER NOT NULL DEFAULT 0,
    games_updated INTEGER NOT NULL DEFAULT 0,
    games_skipped INTEGER NOT NULL DEFAULT 0,
    games_awaiting_data INTEGER NOT NULL DEFAULT 0,
    games_failed INTEGER NOT NULL DEFAULT 0,
    api_requests INTEGER NOT NULL DEFAULT 0,
    duration_seconds REAL,
    exit_code INTEGER,
    options_json TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS api_usage (
    usage_date TEXT PRIMARY KEY,
    request_count INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_lock (
    lock_name TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    acquired_at TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL,
    pid INTEGER,
    hostname TEXT
);
"""

RUN_COUNTER_FIELDS = (
    "games_discovered",
    "games_selected",
    "games_processed",
    "games_succeeded",
    "games_unchanged",
    "games_updated",
    "games_skipped",
    "games_awaiting_data",
    "games_failed",
    "api_requests",
)


@dataclass(frozen=True)
class GameRecord:
    """A row of the ``games`` table."""

    game_id: str
    game_date: date
    season: int
    season_type: str
    status: GameStatus
    attempt_count: int = 0
    consecutive_failures: int = 0
    expected_home_points: int | None = None
    expected_away_points: int | None = None
    player_count: int | None = None
    first_attempt_at: datetime | None = None
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    source_first_written_at: datetime | None = None
    source_last_updated_at: datetime | None = None
    latest_content_hash: str | None = None
    normalized_hash: str | None = None
    raw_file_path: str | None = None
    normalized_file_path: str | None = None
    published_at: datetime | None = None
    last_error: str | None = None
    next_retry_at: datetime | None = None
    last_attempt_outcome: str | None = None
    match_json: str | None = None
    last_attempt_raw_path: str | None = None
    last_quarantine_path: str | None = None

    @property
    def has_published_version(self) -> bool:
        return self.normalized_file_path is not None and self.latest_content_hash is not None

    def is_due(self, now: datetime) -> bool:
        return self.next_retry_at is None or self.next_retry_at <= now

    def source_match(self) -> SourceMatch | None:
        if not self.match_json:
            return None
        return SourceMatch.model_validate(json.loads(self.match_json))

    @classmethod
    def pending_from_match(cls, match: SourceMatch) -> GameRecord:
        """In-memory record for a discovered game not yet stored (used by dry runs)."""
        return cls(
            game_id=match.id,
            game_date=match.game_date,
            season=match.season,
            season_type=match.season_type_or_unknown,
            status=GameStatus.PENDING,
            expected_home_points=match.home_score,
            expected_away_points=match.away_score,
            match_json=match.model_dump_json(),
        )


_GAME_RECORD_FIELDS = {f.name for f in fields(GameRecord)}
_DATETIME_FIELDS = {
    "first_attempt_at",
    "last_attempt_at",
    "last_success_at",
    "source_first_written_at",
    "source_last_updated_at",
    "published_at",
    "next_retry_at",
}


def _row_to_game(row: sqlite3.Row) -> GameRecord:
    values: dict[str, Any] = {}
    for key in row.keys():  # noqa: SIM118 - sqlite3.Row iterates values, not keys
        if key not in _GAME_RECORD_FIELDS:
            continue
        value = row[key]
        if key in _DATETIME_FIELDS:
            value = parse_utc_iso(value)
        elif key == "game_date":
            value = date.fromisoformat(value)
        elif key == "status":
            value = GameStatus(value)
        values[key] = value
    return GameRecord(**values)


@dataclass(frozen=True)
class AttemptHandle:
    attempt_id: int
    game_id: str
    run_id: str
    previous_status: GameStatus


@dataclass(frozen=True)
class PublishedVersion:
    content_hash: str
    normalized_hash: str
    raw_file_path: str
    normalized_file_path: str
    player_count: int
    source_first_written_at: datetime | None
    source_last_updated_at: datetime | None


@dataclass(frozen=True)
class UpsertStats:
    inserted: int
    updated: int
    score_changed: list[str]


class MetadataStore(Protocol):
    """Contract shared by the SQLite (Phase 1) and future Snowflake implementations."""

    def initialize(self) -> None: ...
    def acquire_run_lock(self, run_id: str, now: datetime, stale_after: timedelta) -> None: ...
    def heartbeat_run_lock(self, run_id: str, now: datetime) -> None: ...
    def release_run_lock(self, run_id: str) -> None: ...
    def recover_interrupted(self, now: datetime) -> list[str]: ...
    def upsert_discovered_games(self, matches: Sequence[SourceMatch], now: datetime) -> UpsertStats: ...
    def get_game(self, game_id: str) -> GameRecord | None: ...
    def list_games(
        self, season: int | None = None, statuses: Sequence[GameStatus] | None = None
    ) -> list[GameRecord]: ...
    def mark_processing(self, game_id: str, run_id: str, now: datetime) -> AttemptHandle: ...
    def record_success(
        self,
        handle: AttemptHandle,
        version: PublishedVersion,
        outcome: AttemptOutcome,
        now: datetime,
        request_id: str | None,
    ) -> None: ...
    def record_unchanged(
        self, handle: AttemptHandle, now: datetime, request_id: str | None, source_last_updated_at: datetime | None
    ) -> None: ...
    def record_awaiting_data(
        self,
        handle: AttemptHandle,
        now: datetime,
        next_retry_at: datetime,
        raw_file_path: str | None,
        content_hash: str | None,
        request_id: str | None,
    ) -> None: ...
    def record_failure(
        self,
        handle: AttemptHandle,
        now: datetime,
        error_class: str,
        error_message: str,
        next_retry_at: datetime | None,
        *,
        raw_file_path: str | None = None,
        quarantine_path: str | None = None,
        content_hash: str | None = None,
        request_id: str | None = None,
    ) -> None: ...
    def revert_processing(self, handle: AttemptHandle, now: datetime, reason: str) -> None: ...
    def flag_for_reextraction(self, game_id: str, reason: str, now: datetime) -> None: ...
    def start_run(
        self, run_id: str, mode: str, season: int | None, started_at: datetime, options: dict[str, Any]
    ) -> None: ...
    def finish_run(
        self,
        run_id: str,
        status: RunStatus,
        completed_at: datetime,
        counters: dict[str, int],
        duration_seconds: float,
        exit_code: int,
        error: str | None,
    ) -> None: ...
    def reserve_api_request(self, usage_date: str, limit: int, now: datetime) -> int: ...
    def get_api_usage(self, usage_date: str) -> int: ...
    def version_counts(self) -> dict[str, int]: ...


class SQLiteMetadataStore:
    """SQLite-backed :class:`MetadataStore`."""

    def __init__(self, db_path: Path, *, busy_timeout_seconds: float = 30.0, read_only: bool = False) -> None:
        """``read_only=True`` opens SQLite with ``mode=ro``: every write fails at the SQLite level
        (used by the report CLI so inspection can never modify ingestion state)."""
        self.db_path = Path(db_path)
        self._timeout = busy_timeout_seconds
        self.read_only = read_only

    # ------------------------------------------------------------------ connections

    def _connect(self) -> sqlite3.Connection:
        if self.read_only:
            uri = f"{self.db_path.resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, timeout=self._timeout, isolation_level=None, uri=True)
        else:
            conn = sqlite3.connect(self.db_path, timeout=self._timeout, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """``BEGIN IMMEDIATE`` transaction; commits on success, rolls back on any exception."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def backup_to(self, destination: Path) -> Path:
        """Write a transactionally consistent copy of the database to ``destination``.

        Uses SQLite's online backup API (never a raw file copy of a live database).
        ``destination`` must not exist yet.
        """
        destination = Path(destination)
        if destination.exists():
            raise MetadataError(f"Backup destination already exists: {destination}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        source = self._connect()
        try:
            target = sqlite3.connect(destination)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
        return destination

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.executescript(_SCHEMA)
            conn.execute(
                "INSERT OR IGNORE INTO schema_info (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
        finally:
            conn.close()

    # ------------------------------------------------------------------ run lock

    def acquire_run_lock(self, run_id: str, now: datetime, stale_after: timedelta) -> None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM run_lock WHERE lock_name = ?", (LOCK_NAME,)).fetchone()
            if row is not None and row["run_id"] != run_id:
                heartbeat = parse_utc_iso(row["heartbeat_at"])
                if heartbeat is not None and heartbeat > now - stale_after:
                    raise ConcurrentRunError(
                        f"Another ingestion run ({row['run_id']}, pid {row['pid']} on "
                        f"{row['hostname']}) holds the lock since {row['acquired_at']}"
                    )
            conn.execute(
                "INSERT OR REPLACE INTO run_lock (lock_name, run_id, acquired_at, heartbeat_at, pid, hostname) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (LOCK_NAME, run_id, to_utc_iso(now), to_utc_iso(now), os.getpid(), socket.gethostname()),
            )

    def get_lock_holder(self) -> str | None:
        with self._read() as conn:
            row = conn.execute("SELECT run_id FROM run_lock WHERE lock_name = ?", (LOCK_NAME,)).fetchone()
        return row["run_id"] if row else None

    def heartbeat_run_lock(self, run_id: str, now: datetime) -> None:
        with self.transaction() as conn:
            cur = conn.execute(
                "UPDATE run_lock SET heartbeat_at = ? WHERE lock_name = ? AND run_id = ?",
                (to_utc_iso(now), LOCK_NAME, run_id),
            )
            if cur.rowcount != 1:
                raise ConcurrentRunError(f"Run {run_id} no longer holds the ingestion lock")

    def release_run_lock(self, run_id: str) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM run_lock WHERE lock_name = ? AND run_id = ?", (LOCK_NAME, run_id))

    # ------------------------------------------------------------------ recovery

    def recover_interrupted(self, now: datetime) -> list[str]:
        """Mark games/attempts/runs left in-flight by a dead process. Call while holding the lock."""
        ts = to_utc_iso(now)
        with self.transaction() as conn:
            ids = [r["game_id"] for r in conn.execute("SELECT game_id FROM games WHERE status = 'PROCESSING'")]
            conn.execute(
                "UPDATE games SET status = 'FAILED', next_retry_at = ?, last_attempt_outcome = ?, "
                "last_error = 'interrupted: previous run ended while this game was PROCESSING' "
                "WHERE status = 'PROCESSING'",
                (ts, AttemptOutcome.INTERRUPTED.value),
            )
            conn.execute(
                "UPDATE game_attempts SET outcome = ?, completed_at = ?, error_class = 'Interrupted' "
                "WHERE completed_at IS NULL",
                (AttemptOutcome.INTERRUPTED.value, ts),
            )
            conn.execute(
                "UPDATE ingestion_runs SET status = ?, completed_at = ? WHERE status = ?",
                (RunStatus.INTERRUPTED.value, ts, RunStatus.RUNNING.value),
            )
        return ids

    # ------------------------------------------------------------------ games

    def upsert_discovered_games(self, matches: Sequence[SourceMatch], now: datetime) -> UpsertStats:
        """Insert new games as PENDING; refresh metadata of known games without touching status.

        If the final score of a previously SUCCESS game changes, the game is moved to
        PENDING so it is re-validated (its published version is kept until then).
        """
        ts = to_utc_iso(now)
        inserted = updated = 0
        score_changed: list[str] = []
        with self.transaction() as conn:
            for m in matches:
                existing = conn.execute(
                    "SELECT status, expected_home_points, expected_away_points FROM games WHERE game_id = ?",
                    (m.id,),
                ).fetchone()
                params = {
                    "game_id": m.id,
                    "game_date": m.game_date.isoformat(),
                    "season": m.season,
                    "season_type": m.season_type_or_unknown,
                    "home_pts": m.home_score,
                    "away_pts": m.away_score,
                    "home_team_id": m.home.id,
                    "home_team_name": m.home.name,
                    "home_team_abbreviation": m.home.short_name,
                    "away_team_id": m.away.id,
                    "away_team_name": m.away.name,
                    "away_team_abbreviation": m.away.short_name,
                    "kickoff_utc": to_utc_iso(m.kickoff_utc) if m.kickoff_utc else None,
                    "match_json": m.model_dump_json(),
                    "ts": ts,
                }
                if existing is None:
                    conn.execute(
                        "INSERT INTO games (game_id, game_date, season, season_type, status, "
                        "expected_home_points, expected_away_points, home_team_id, home_team_name, "
                        "home_team_abbreviation, away_team_id, away_team_name, away_team_abbreviation, "
                        "kickoff_utc, match_json, discovered_at, last_seen_at) VALUES (:game_id, :game_date, "
                        ":season, :season_type, 'PENDING', :home_pts, :away_pts, :home_team_id, :home_team_name, "
                        ":home_team_abbreviation, :away_team_id, :away_team_name, :away_team_abbreviation, "
                        ":kickoff_utc, :match_json, :ts, :ts)",
                        params,
                    )
                    inserted += 1
                    continue
                changed = (existing["expected_home_points"], existing["expected_away_points"]) != (
                    m.home_score,
                    m.away_score,
                )
                conn.execute(
                    "UPDATE games SET game_date = :game_date, season = :season, season_type = :season_type, "
                    "expected_home_points = :home_pts, expected_away_points = :away_pts, "
                    "home_team_id = :home_team_id, home_team_name = :home_team_name, "
                    "home_team_abbreviation = :home_team_abbreviation, away_team_id = :away_team_id, "
                    "away_team_name = :away_team_name, away_team_abbreviation = :away_team_abbreviation, "
                    "kickoff_utc = :kickoff_utc, match_json = :match_json, last_seen_at = :ts "
                    "WHERE game_id = :game_id",
                    params,
                )
                if changed and existing["status"] == GameStatus.SUCCESS.value:
                    conn.execute(
                        "UPDATE games SET status = 'PENDING', next_retry_at = NULL, last_error = ? WHERE game_id = ?",
                        ("match final score changed in source; revalidation required", m.id),
                    )
                    score_changed.append(m.id)
                updated += 1
        return UpsertStats(inserted, updated, score_changed)

    def get_game(self, game_id: str) -> GameRecord | None:
        with self._read() as conn:
            row = conn.execute("SELECT * FROM games WHERE game_id = ?", (game_id,)).fetchone()
        return _row_to_game(row) if row else None

    def list_games(self, season: int | None = None, statuses: Sequence[GameStatus] | None = None) -> list[GameRecord]:
        sql = "SELECT * FROM games WHERE 1 = 1"
        params: list[Any] = []
        if season is not None:
            sql += " AND season = ?"
            params.append(season)
        if statuses:
            sql += f" AND status IN ({','.join('?' for _ in statuses)})"
            params.extend(s.value for s in statuses)
        sql += " ORDER BY game_date, game_id"
        with self._read() as conn:
            return [_row_to_game(r) for r in conn.execute(sql, params)]

    def status_counts(self, season: int | None = None) -> dict[str, int]:
        sql = "SELECT status, COUNT(*) AS n FROM games"
        params: list[Any] = []
        if season is not None:
            sql += " WHERE season = ?"
            params.append(season)
        sql += " GROUP BY status"
        with self._read() as conn:
            return {r["status"]: r["n"] for r in conn.execute(sql, params)}

    # ------------------------------------------------------------------ attempts

    def mark_processing(self, game_id: str, run_id: str, now: datetime) -> AttemptHandle:
        ts = to_utc_iso(now)
        with self.transaction() as conn:
            row = conn.execute("SELECT status FROM games WHERE game_id = ?", (game_id,)).fetchone()
            if row is None:
                raise MetadataError(f"Cannot process unknown game {game_id}; it must be discovered first")
            previous = GameStatus(row["status"])
            if previous is GameStatus.PROCESSING:
                raise MetadataError(f"Game {game_id} is already PROCESSING")
            conn.execute(
                "UPDATE games SET status = 'PROCESSING', attempt_count = attempt_count + 1, "
                "first_attempt_at = COALESCE(first_attempt_at, ?), last_attempt_at = ? WHERE game_id = ?",
                (ts, ts, game_id),
            )
            cur = conn.execute(
                "INSERT INTO game_attempts (run_id, game_id, started_at) VALUES (?, ?, ?)",
                (run_id, game_id, ts),
            )
            attempt_id = int(cur.lastrowid or 0)
        return AttemptHandle(attempt_id, game_id, run_id, previous)

    def _complete_attempt(
        self,
        conn: sqlite3.Connection,
        handle: AttemptHandle,
        now: datetime,
        outcome: AttemptOutcome,
        **values: Any,
    ) -> None:
        conn.execute(
            "UPDATE game_attempts SET completed_at = ?, outcome = ?, content_hash = ?, request_id = ?, "
            "error_class = ?, error_message = ?, raw_file_path = ?, quarantine_path = ? WHERE attempt_id = ?",
            (
                to_utc_iso(now),
                outcome.value,
                values.get("content_hash"),
                values.get("request_id"),
                values.get("error_class"),
                values.get("error_message"),
                values.get("raw_file_path"),
                values.get("quarantine_path"),
                handle.attempt_id,
            ),
        )

    def _assert_processing(self, conn: sqlite3.Connection, handle: AttemptHandle) -> None:
        row = conn.execute("SELECT status FROM games WHERE game_id = ?", (handle.game_id,)).fetchone()
        if row is None or row["status"] != GameStatus.PROCESSING.value:
            raise MetadataError(f"Game {handle.game_id} is not PROCESSING; cannot complete attempt")

    def record_success(
        self,
        handle: AttemptHandle,
        version: PublishedVersion,
        outcome: AttemptOutcome,
        now: datetime,
        request_id: str | None,
    ) -> None:
        """Publish ``version`` as the game's current successful version (atomic)."""
        ts = to_utc_iso(now)
        with self.transaction() as conn:
            self._assert_processing(conn, handle)
            conn.execute(
                "INSERT OR IGNORE INTO game_versions (game_id, content_hash, normalized_hash, raw_file_path, "
                "normalized_file_path, player_count, source_first_written_at, source_last_updated_at, "
                "published_at, run_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    handle.game_id,
                    version.content_hash,
                    version.normalized_hash,
                    version.raw_file_path,
                    version.normalized_file_path,
                    version.player_count,
                    to_utc_iso(version.source_first_written_at),
                    to_utc_iso(version.source_last_updated_at),
                    ts,
                    handle.run_id,
                ),
            )
            conn.execute(
                "UPDATE games SET status = 'SUCCESS', consecutive_failures = 0, last_success_at = ?, "
                "latest_content_hash = ?, normalized_hash = ?, raw_file_path = ?, normalized_file_path = ?, "
                "published_at = CASE WHEN latest_content_hash IS ? AND normalized_file_path IS ? "
                "THEN published_at ELSE ? END, "
                "player_count = ?, source_first_written_at = ?, source_last_updated_at = ?, last_error = NULL, "
                "next_retry_at = NULL, last_attempt_outcome = ?, last_attempt_content_hash = ?, "
                "last_attempt_raw_path = ? WHERE game_id = ?",
                (
                    ts,
                    version.content_hash,
                    version.normalized_hash,
                    version.raw_file_path,
                    version.normalized_file_path,
                    version.content_hash,
                    version.normalized_file_path,
                    ts,
                    version.player_count,
                    to_utc_iso(version.source_first_written_at),
                    to_utc_iso(version.source_last_updated_at),
                    outcome.value,
                    version.content_hash,
                    version.raw_file_path,
                    handle.game_id,
                ),
            )
            self._complete_attempt(
                conn,
                handle,
                now,
                outcome,
                content_hash=version.content_hash,
                request_id=request_id,
                raw_file_path=version.raw_file_path,
            )

    def record_unchanged(
        self,
        handle: AttemptHandle,
        now: datetime,
        request_id: str | None,
        source_last_updated_at: datetime | None,
    ) -> None:
        ts = to_utc_iso(now)
        with self.transaction() as conn:
            self._assert_processing(conn, handle)
            row = conn.execute(
                "SELECT latest_content_hash, raw_file_path FROM games WHERE game_id = ?", (handle.game_id,)
            ).fetchone()
            conn.execute(
                "UPDATE games SET status = 'SUCCESS', consecutive_failures = 0, last_success_at = ?, "
                "last_error = NULL, next_retry_at = NULL, last_attempt_outcome = ?, "
                "last_attempt_content_hash = latest_content_hash, last_attempt_raw_path = raw_file_path, "
                "source_last_updated_at = COALESCE(?, source_last_updated_at) WHERE game_id = ?",
                (ts, AttemptOutcome.UNCHANGED.value, to_utc_iso(source_last_updated_at), handle.game_id),
            )
            self._complete_attempt(
                conn,
                handle,
                now,
                AttemptOutcome.UNCHANGED,
                content_hash=row["latest_content_hash"],
                request_id=request_id,
                raw_file_path=row["raw_file_path"],
            )

    def record_awaiting_data(
        self,
        handle: AttemptHandle,
        now: datetime,
        next_retry_at: datetime,
        raw_file_path: str | None,
        content_hash: str | None,
        request_id: str | None,
    ) -> None:
        with self.transaction() as conn:
            self._assert_processing(conn, handle)
            conn.execute(
                "UPDATE games SET status = 'AWAITING_DATA', consecutive_failures = consecutive_failures + 1, "
                "next_retry_at = ?, last_error = 'box score not yet available (box_available=false)', "
                "last_attempt_outcome = ?, last_attempt_content_hash = ?, last_attempt_raw_path = ? "
                "WHERE game_id = ?",
                (
                    to_utc_iso(next_retry_at),
                    AttemptOutcome.AWAITING_DATA.value,
                    content_hash,
                    raw_file_path,
                    handle.game_id,
                ),
            )
            self._complete_attempt(
                conn,
                handle,
                now,
                AttemptOutcome.AWAITING_DATA,
                content_hash=content_hash,
                request_id=request_id,
                raw_file_path=raw_file_path,
            )

    def record_failure(
        self,
        handle: AttemptHandle,
        now: datetime,
        error_class: str,
        error_message: str,
        next_retry_at: datetime | None,
        *,
        raw_file_path: str | None = None,
        quarantine_path: str | None = None,
        content_hash: str | None = None,
        request_id: str | None = None,
    ) -> None:
        """Record a failed attempt. The previously published version (if any) is untouched."""
        message = f"{error_class}: {error_message}"[:2000]
        with self.transaction() as conn:
            self._assert_processing(conn, handle)
            conn.execute(
                "UPDATE games SET status = 'FAILED', consecutive_failures = consecutive_failures + 1, "
                "next_retry_at = ?, last_error = ?, last_attempt_outcome = ?, last_attempt_content_hash = ?, "
                "last_attempt_raw_path = ?, last_quarantine_path = COALESCE(?, last_quarantine_path) "
                "WHERE game_id = ?",
                (
                    to_utc_iso(next_retry_at),
                    message,
                    AttemptOutcome.FAILED.value,
                    content_hash,
                    raw_file_path,
                    quarantine_path,
                    handle.game_id,
                ),
            )
            self._complete_attempt(
                conn,
                handle,
                now,
                AttemptOutcome.FAILED,
                content_hash=content_hash,
                request_id=request_id,
                error_class=error_class,
                error_message=error_message[:2000],
                raw_file_path=raw_file_path,
                quarantine_path=quarantine_path,
            )

    def revert_processing(self, handle: AttemptHandle, now: datetime, reason: str) -> None:
        """Abandon an attempt without judging the game (e.g. budget ran out before the request)."""
        with self.transaction() as conn:
            conn.execute(
                "UPDATE games SET status = ? WHERE game_id = ? AND status = 'PROCESSING'",
                (handle.previous_status.value, handle.game_id),
            )
            self._complete_attempt(conn, handle, now, AttemptOutcome.SKIPPED, error_message=reason)

    def flag_for_reextraction(self, game_id: str, reason: str, now: datetime) -> None:
        """Mark a game for re-extraction (e.g. its published file is missing) without deleting history."""
        with self.transaction() as conn:
            conn.execute(
                "UPDATE games SET status = 'PENDING', next_retry_at = NULL, last_error = ? WHERE game_id = ?",
                (f"{reason} (flagged {to_utc_iso(now)})", game_id),
            )

    def list_attempts(self, game_id: str) -> list[dict[str, Any]]:
        with self._read() as conn:
            return [
                dict(r)
                for r in conn.execute("SELECT * FROM game_attempts WHERE game_id = ? ORDER BY attempt_id", (game_id,))
            ]

    def list_versions(self, game_id: str) -> list[dict[str, Any]]:
        with self._read() as conn:
            return [
                dict(r)
                for r in conn.execute("SELECT * FROM game_versions WHERE game_id = ? ORDER BY published_at", (game_id,))
            ]

    def version_counts(self) -> dict[str, int]:
        """Number of published versions per game (games with none are absent)."""
        with self._read() as conn:
            return {
                r["game_id"]: r["n"]
                for r in conn.execute("SELECT game_id, COUNT(*) AS n FROM game_versions GROUP BY game_id")
            }

    def referenced_locations(self) -> dict[str, set[str]]:
        """Every storage location the metadata refers to, grouped by role (read-only; for integrity checks).

        Roles: ``current_raw`` / ``current_normalized`` (the latest published version per game),
        ``version_raw`` / ``version_normalized`` (every published version, including historical ones),
        ``attempt_raw`` (payloads of any attempt, e.g. unavailable or invalid responses) and
        ``quarantine`` (quarantine *directories*).
        """
        refs: dict[str, set[str]] = {
            k: set()
            for k in (
                "current_raw",
                "current_normalized",
                "version_raw",
                "version_normalized",
                "attempt_raw",
                "quarantine",
            )
        }

        def add(role: str, value: str | None) -> None:
            if value:
                refs[role].add(value)

        with self._read() as conn:
            for r in conn.execute(
                "SELECT raw_file_path, normalized_file_path, last_attempt_raw_path, last_quarantine_path FROM games"
            ):
                add("current_raw", r["raw_file_path"])
                add("current_normalized", r["normalized_file_path"])
                add("attempt_raw", r["last_attempt_raw_path"])
                add("quarantine", r["last_quarantine_path"])
            for r in conn.execute("SELECT raw_file_path, normalized_file_path FROM game_versions"):
                add("version_raw", r["raw_file_path"])
                add("version_normalized", r["normalized_file_path"])
            for r in conn.execute("SELECT raw_file_path, quarantine_path FROM game_attempts"):
                add("attempt_raw", r["raw_file_path"])
                add("quarantine", r["quarantine_path"])
        return refs

    # ------------------------------------------------------------------ runs

    def start_run(
        self,
        run_id: str,
        mode: str,
        season: int | None,
        started_at: datetime,
        options: dict[str, Any],
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO ingestion_runs (run_id, mode, season, started_at, status, options_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    mode,
                    season,
                    to_utc_iso(started_at),
                    RunStatus.RUNNING.value,
                    json.dumps(options, default=str),
                ),
            )

    def finish_run(
        self,
        run_id: str,
        status: RunStatus,
        completed_at: datetime,
        counters: dict[str, int],
        duration_seconds: float,
        exit_code: int,
        error: str | None,
    ) -> None:
        assignments = ", ".join(f"{name} = ?" for name in RUN_COUNTER_FIELDS)
        values = [int(counters.get(name, 0)) for name in RUN_COUNTER_FIELDS]
        with self.transaction() as conn:
            conn.execute(
                f"UPDATE ingestion_runs SET status = ?, completed_at = ?, duration_seconds = ?, exit_code = ?, "
                f"error = ?, {assignments} WHERE run_id = ?",
                [status.value, to_utc_iso(completed_at), duration_seconds, exit_code, error, *values, run_id],
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._read() as conn:
            row = conn.execute("SELECT * FROM ingestion_runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._read() as conn:
            return [
                dict(r) for r in conn.execute("SELECT * FROM ingestion_runs ORDER BY started_at DESC LIMIT ?", (limit,))
            ]

    # ------------------------------------------------------------------ API usage

    def reserve_api_request(self, usage_date: str, limit: int, now: datetime) -> int:
        """Atomically consume one request from the daily budget; raise if exhausted."""
        with self.transaction() as conn:
            row = conn.execute("SELECT request_count FROM api_usage WHERE usage_date = ?", (usage_date,)).fetchone()
            used = row["request_count"] if row else 0
            if used >= limit:
                raise BudgetExhaustedError(
                    f"Daily application request budget exhausted: {used}/{limit} requests used on {usage_date} (UTC)"
                )
            conn.execute(
                "INSERT INTO api_usage (usage_date, request_count, updated_at) VALUES (?, 1, ?) "
                "ON CONFLICT(usage_date) DO UPDATE SET request_count = request_count + 1, "
                "updated_at = excluded.updated_at",
                (usage_date, to_utc_iso(now)),
            )
            return used + 1

    def get_api_usage(self, usage_date: str) -> int:
        with self._read() as conn:
            row = conn.execute("SELECT request_count FROM api_usage WHERE usage_date = ?", (usage_date,)).fetchone()
        return int(row["request_count"]) if row else 0


def compute_next_retry(now: datetime, consecutive_failures: int, base_minutes: float, max_hours: float) -> datetime:
    """Exponential retry schedule: base * 2^(n-1), capped at ``max_hours``.

    ``consecutive_failures`` counts the failure being recorded (1 for the first).
    With the defaults (60 min base, 20 h cap) a game is retried at most roughly
    once per daily run after a few failures - never hammered.
    """
    n = max(1, consecutive_failures)
    delay_minutes = min(base_minutes * (2 ** min(n - 1, 16)), max_hours * 60)
    return now + timedelta(minutes=delay_minutes)
