"""CLI entry point and importable orchestration for NBA box-score ingestion.

Usage::

    python -m ingestion.src.main --mode backfill --season 2026
    python -m ingestion.src.main --mode incremental --season 2026 --lookback-days 7
    python -m ingestion.src.main --mode single-game --game-id <uuid>
    python -m ingestion.src.main --mode retry-failed --season 2026
    python -m ingestion.src.main --mode discover --season 2026

Airflow (later) should call :func:`run_ingestion` with :class:`RunOptions` and
inspect the returned :class:`RunSummary` (``status``/``exit_code``).

Exit codes:
    0  success (unavailable box scores are reported but are not failures)
    1  partial: one or more games failed, or discovery could not complete
    2  fatal: invalid arguments/configuration, authentication/authorization failure
    3  API budget/quota exhausted; remaining work is preserved for the next run
    4  another ingestion run holds the lock
"""

from __future__ import annotations

import argparse
import logging
import sys
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from ingestion.src.api_client import BBSApiClient, PersistentRequestBudget
from ingestion.src.config import Settings, load_settings
from ingestion.src.exceptions import (
    BUDGET_ERRORS,
    FATAL_API_ERRORS,
    ApiError,
    ApiNotFoundError,
    BudgetExhaustedError,
    ConcurrentRunError,
    ConfigurationError,
    GameNotFoundError,
    IngestionError,
    PaginationError,
    StorageError,
)
from ingestion.src.extract import (
    DiscoveryResult,
    SelectedGame,
    discover_games,
    fetch_box_score,
    incremental_window,
    select_games,
)
from ingestion.src.logging_config import configure_logging, get_logger, log_event, set_run_id
from ingestion.src.metadata import (
    AttemptHandle,
    GameRecord,
    MetadataStore,
    PublishedVersion,
    SQLiteMetadataStore,
    compute_next_retry,
)
from ingestion.src.models import (
    SAFE_ID_RE,
    AttemptOutcome,
    Mode,
    RunStatus,
    SourceMatch,
    is_season_type_excluded,
)
from ingestion.src.storage import (
    MANIFEST_SCHEMA_VERSION,
    Storage,
    box_score_content_hash,
    create_storage,
    normalized_content_hash,
    s3_key_for_location,
)
from ingestion.src.timeutils import Clock, local_date, to_utc_iso, utc_date, utc_now
from ingestion.src.transform import normalize_box_score
from ingestion.src.validate import BoxScoreOutcome, validate_box_score

logger = get_logger("main")

EXIT_SUCCESS = 0
EXIT_PARTIAL = 1
EXIT_FATAL = 2
EXIT_BUDGET_EXHAUSTED = 3
EXIT_LOCKED = 4


@dataclass(frozen=True)
class RunOptions:
    """Validated options for one ingestion run."""

    mode: Mode
    season: int
    game_id: str | None = None
    lookback_days: int = 7
    as_of_date: date | None = None
    max_games: int | None = None
    dry_run: bool = False
    force_refresh: bool = False


@dataclass
class RunSummary:
    """Outcome of an ingestion run. Counter names mirror the ``ingestion_runs`` table."""

    run_id: str
    mode: str
    season: int
    started_at: datetime
    dry_run: bool = False
    completed_at: datetime | None = None
    status: RunStatus = RunStatus.RUNNING
    exit_code: int = EXIT_SUCCESS
    games_discovered: int = 0
    games_selected: int = 0
    games_processed: int = 0
    games_succeeded: int = 0
    games_unchanged: int = 0
    games_updated: int = 0
    games_skipped: int = 0
    games_awaiting_data: int = 0
    games_failed: int = 0
    api_requests: int = 0
    games_excluded: int = 0  # by BOX_SCORE_EXCLUDED_SEASON_TYPES; not a DB column (derived each run)
    duration_seconds: float = 0.0
    error: str | None = None
    discovery: dict[str, Any] = field(default_factory=dict)
    selection_reasons: dict[str, int] = field(default_factory=dict)
    planned_games: list[dict[str, str]] = field(default_factory=list)
    failed_games: list[dict[str, str]] = field(default_factory=list)
    awaiting_games: list[str] = field(default_factory=list)
    updated_games: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    manifest_location: str | None = None
    metadata_backup_location: str | None = None

    def counters(self) -> dict[str, int]:
        return {
            name: getattr(self, name)
            for name in (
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
        }

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["started_at"] = to_utc_iso(self.started_at)
        data["completed_at"] = to_utc_iso(self.completed_at)
        data["status"] = self.status.value
        return data

    def format(self) -> str:
        lines = [
            "INGESTION RUN SUMMARY" + (" (DRY RUN)" if self.dry_run else ""),
            f"Run ID: {self.run_id}",
            f"Mode: {self.mode}",
            f"Season: {self.season}",
            f"Status: {self.status.value} (exit code {self.exit_code})",
        ]
        if self.discovery:
            d = self.discovery
            lines.append(
                f"Discovery: {d.get('games', 0)} games, total reported {d.get('total_reported', 0)}, "
                f"{d.get('pages', 0)} page(s), {d.get('duplicates', 0)} duplicate(s), "
                f"{d.get('rejected', 0)} rejected"
            )
            if d.get("date_range"):
                lines.append(f"Game date range: {d['date_range'][0]} to {d['date_range'][1]}")
            if d.get("season_types"):
                types = ", ".join(f"{k}={v}" for k, v in sorted(d["season_types"].items()))
                lines.append(f"Season types: {types}")
        lines += [
            f"Games discovered: {self.games_discovered}",
            f"Games selected: {self.games_selected}",
            f"Games processed: {self.games_processed}",
            f"Games succeeded (new): {self.games_succeeded}",
            f"Games unchanged: {self.games_unchanged}",
            f"Games updated (corrections): {self.games_updated}",
            f"Games awaiting data: {self.games_awaiting_data}",
            f"Games failed: {self.games_failed}",
            f"Games skipped: {self.games_skipped}",
            f"Games excluded by season type: {self.games_excluded}",
            f"API requests: {self.api_requests}",
            f"Duration: {self.duration_seconds:.1f} seconds",
        ]
        if self.selection_reasons:
            lines.append("Selection: " + ", ".join(f"{k}={v}" for k, v in sorted(self.selection_reasons.items())))
        if self.planned_games:
            lines.append("Planned games (dry run, first 20):")
            lines += [f"  {g['game_date']} {g['game_id']} ({g['reason']})" for g in self.planned_games[:20]]
        if self.awaiting_games:
            lines.append(f"Awaiting data: {', '.join(self.awaiting_games[:10])}")
        if self.failed_games:
            lines.append("Failed games:")
            lines += [f"  {g['game_id']}: {g['error']}" for g in self.failed_games[:10]]
        if self.updated_games:
            lines.append(f"Source corrections: {', '.join(self.updated_games[:10])}")
        if self.manifest_location:
            lines.append(f"Manifest: {self.manifest_location}")
        if self.metadata_backup_location:
            lines.append(f"Metadata backup: {self.metadata_backup_location}")
        for note in self.notes:
            lines.append(f"Note: {note}")
        if self.error:
            lines.append(f"Error: {self.error}")
        return "\n".join(lines)


class IngestionRunner:
    """Coordinates discovery, selection, extraction, validation, storage and metadata."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: BBSApiClient,
        storage: Storage,
        metadata: MetadataStore,
        clock: Clock = utc_now,
    ) -> None:
        self.settings = settings
        self.client = client
        self.storage = storage
        self.metadata = metadata
        self.clock = clock

    # ------------------------------------------------------------------ run

    def run(self, options: RunOptions, run_id: str | None = None) -> RunSummary:
        run_id = run_id or str(uuid.uuid4())
        set_run_id(run_id)
        started = self.clock()
        t0 = time.monotonic()
        requests_before = self.client.request_count
        summary = RunSummary(run_id, options.mode.value, options.season, started, dry_run=options.dry_run)
        log_event(
            logger,
            "run_started",
            mode=options.mode.value,
            season=options.season,
            dry_run=options.dry_run,
            force_refresh=options.force_refresh,
            max_games=options.max_games,
            game_id=options.game_id,
        )
        lock_held = False
        run_recorded = False
        try:
            if not options.dry_run:
                self.metadata.acquire_run_lock(run_id, started, timedelta(minutes=self.settings.run_lock_stale_minutes))
                lock_held = True
                self._recover(started)
                self.metadata.start_run(run_id, options.mode.value, options.season, started, _options_dict(options))
                run_recorded = True
            self._execute(options, summary)
        except ConcurrentRunError as exc:
            summary.status = RunStatus.FAILED
            summary.exit_code = EXIT_LOCKED
            summary.error = str(exc)
            raise
        except BUDGET_ERRORS as exc:
            summary.status = RunStatus.BUDGET_EXHAUSTED
            summary.exit_code = EXIT_BUDGET_EXHAUSTED
            summary.error = str(exc)
            log_event(logger, "budget_exhausted", logging.WARNING, error=str(exc), error_class=type(exc).__name__)
        except FATAL_API_ERRORS as exc:
            summary.status = RunStatus.FAILED
            summary.exit_code = EXIT_FATAL
            summary.error = str(exc)
            log_event(
                logger,
                "fatal_api_error",
                logging.ERROR,
                error=str(exc),
                error_class=type(exc).__name__,
                status_code=exc.status_code,
            )
        except (PaginationError, ApiError, GameNotFoundError, StorageError) as exc:
            summary.status = RunStatus.FAILED
            summary.exit_code = EXIT_PARTIAL
            summary.error = f"{type(exc).__name__}: {exc}"
            log_event(logger, "run_failed", logging.ERROR, error=str(exc), error_class=type(exc).__name__)
        except BaseException as exc:
            summary.status = RunStatus.FAILED
            summary.exit_code = EXIT_FATAL
            summary.error = f"{type(exc).__name__}: {exc}"
            logger.exception("Unexpected error during ingestion run", extra={"event": "run_crashed"})
            raise
        else:
            self._finalize_status(summary)
        finally:
            summary.completed_at = self.clock()
            summary.duration_seconds = round(time.monotonic() - t0, 3)
            summary.api_requests = self.client.request_count - requests_before
            if lock_held and run_recorded:
                self._write_manifest(options.season, summary)
            if run_recorded:
                try:
                    self.metadata.finish_run(
                        run_id,
                        summary.status,
                        summary.completed_at,
                        summary.counters(),
                        summary.duration_seconds,
                        summary.exit_code,
                        summary.error,
                    )
                except IngestionError:  # pragma: no cover - never mask the original outcome
                    logger.exception("Failed to record run completion", extra={"event": "run_record_failed"})
            if lock_held and run_recorded:
                self._backup_metadata(summary)
            if lock_held:
                self.metadata.release_run_lock(run_id)
            log_event(
                logger,
                "run_completed",
                status=summary.status.value,
                exit_code=summary.exit_code,
                **summary.counters(),
                duration_seconds=summary.duration_seconds,
            )
        return summary

    def _finalize_status(self, summary: RunSummary) -> None:
        if summary.status is not RunStatus.RUNNING:
            return
        if summary.games_failed > 0:
            summary.status, summary.exit_code = RunStatus.PARTIAL, EXIT_PARTIAL
        else:
            summary.status, summary.exit_code = RunStatus.SUCCESS, EXIT_SUCCESS
        if summary.games_awaiting_data:
            summary.notes.append(
                f"{summary.games_awaiting_data} game(s) have no box score yet (AWAITING_DATA); "
                "coverage is incomplete and they will be retried."
            )

    def _recover(self, now: datetime) -> None:
        recovered = self.metadata.recover_interrupted(now)
        if recovered:
            log_event(
                logger, "recovered_interrupted_games", logging.WARNING, count=len(recovered), game_ids=recovered[:20]
            )
        for rec in self.metadata.list_games():
            if rec.normalized_file_path and not self.storage.exists(rec.normalized_file_path):
                self.metadata.flag_for_reextraction(rec.game_id, "published normalized file missing", now)
                log_event(
                    logger, "published_file_missing", logging.ERROR, game_id=rec.game_id, path=rec.normalized_file_path
                )
        orphans = self.storage.find_orphaned_temp_files()
        if orphans:
            log_event(
                logger,
                "orphaned_temp_files",
                logging.WARNING,
                count=len(orphans),
                examples=[str(p) for p in orphans[:5]],
            )

    # ------------------------------------------------------------------ run artifacts

    def _write_manifest(self, season: int, summary: RunSummary) -> None:
        """Published-versions manifest for the season (what downstream loads). Never raises.

        A failure marks a successful run PARTIAL: the data is safe, but downstream
        would not see this run's publications until the next manifest.
        """
        if not self.settings.write_manifest:
            return
        try:
            generated_at = self.clock()
            rows = build_manifest_rows(self.metadata, season, generated_at, summary.run_id)
            stored = self.storage.write_manifest(season, generated_at, summary.run_id, rows)
            summary.manifest_location = stored.location
            log_event(logger, "manifest_written", location=stored.location, games=len(rows))
        except Exception as exc:  # noqa: BLE001 - must not mask the run outcome
            summary.notes.append(f"Manifest was not written: {type(exc).__name__}: {exc}")
            log_event(logger, "manifest_failed", logging.ERROR, error=str(exc), error_class=type(exc).__name__)
            if summary.exit_code == EXIT_SUCCESS:
                summary.status, summary.exit_code = RunStatus.PARTIAL, EXIT_PARTIAL

    def _backup_metadata(self, summary: RunSummary) -> None:
        """Consistent SQLite backup to storage (``metadata_backups/``). Never raises; failures are noted."""
        if not self.settings.metadata_backup_enabled:
            return
        backup = getattr(self.metadata, "backup_to", None)
        if backup is None:  # pragma: no cover - non-SQLite stores have nothing to back up
            return
        try:
            taken_at = self.clock()
            with tempfile.TemporaryDirectory(prefix="nba-metadata-backup-") as tmp:
                local_copy = backup(Path(tmp) / "ingestion.db")
                stored = self.storage.write_metadata_backup(local_copy, taken_at, summary.run_id)
            summary.metadata_backup_location = stored.location
            log_event(logger, "metadata_backup_written", location=stored.location)
        except Exception as exc:  # noqa: BLE001 - must not mask the run outcome
            summary.notes.append(f"Metadata backup failed: {type(exc).__name__}: {exc}")
            log_event(logger, "metadata_backup_failed", logging.ERROR, error=str(exc), error_class=type(exc).__name__)

    # ------------------------------------------------------------------ modes

    def _execute(self, options: RunOptions, summary: RunSummary) -> None:
        now = self.clock()
        mode = options.mode
        matches: dict[str, SourceMatch] = {}
        discovered_ids: set[str] | None = None

        if mode in (Mode.BACKFILL, Mode.INCREMENTAL, Mode.DISCOVER):
            discovery = discover_games(
                self.client,
                options.season,
                page_size=self.settings.page_size,
                include_sport_param=self.settings.include_sport_param,
            )
            self._record_discovery(discovery, summary, options)
            matches = {g.id: g for g in discovery.games}
            discovered_ids = set(matches)
            if mode is Mode.DISCOVER:
                return
        elif mode is Mode.SINGLE_GAME:
            match = self._resolve_single_game(options, summary)
            matches = {match.id: match}
            summary.games_discovered = 1

        if mode is Mode.SINGLE_GAME:
            single = next(iter(matches.values()))
            selection = [SelectedGame(single.id, single.game_date, "single_game", 0)]
            if is_season_type_excluded(single.season_type_or_unknown, self.settings.excluded_season_types):
                # An explicit single-game request is an operator override and is honoured.
                summary.notes.append(
                    f"Game {single.id} has season_type {single.season_type_or_unknown!r}, which is excluded "
                    "from scheduled extraction; processing it because it was requested explicitly."
                )
                log_event(
                    logger,
                    "excluded_game_explicitly_requested",
                    logging.WARNING,
                    game_id=single.id,
                    season_type=single.season_type_or_unknown,
                )
        else:
            records = self._candidate_records(options.season, matches)
            as_of = options.as_of_date or local_date(now, self.settings.timezone)
            if mode is Mode.INCREMENTAL:
                start, end = incremental_window(as_of, options.lookback_days)
                summary.notes.append(f"Incremental window (game_date): {start} to {end} (as-of {as_of})")
            selection = select_games(
                mode,
                records,
                now=now,
                as_of=as_of,
                lookback_days=options.lookback_days,
                force_refresh=options.force_refresh,
                max_games=options.max_games,
                discovered_ids=discovered_ids,
                excluded_season_types=self.settings.excluded_season_types,
            )
            if self.settings.excluded_season_types:
                excluded_records = [
                    r for r in records if is_season_type_excluded(r.season_type, self.settings.excluded_season_types)
                ]
                summary.games_excluded = len(excluded_records)
                summary.notes.append(
                    f"{len(excluded_records)} game(s) with season_type in {list(self.settings.excluded_season_types)} "
                    "excluded from box-score extraction (BOX_SCORE_EXCLUDED_SEASON_TYPES); "
                    "their metadata is retained."
                )
                log_event(
                    logger,
                    "selection_excluded",
                    count=len(excluded_records),
                    excluded_season_types=list(self.settings.excluded_season_types),
                    by_status=dict(Counter(r.status.value for r in excluded_records)),
                )
            for rec in records:
                if rec.game_id not in matches and rec.match_json:
                    stored = rec.source_match()
                    if stored is not None:
                        matches[rec.game_id] = stored

        summary.games_selected = len(selection)
        summary.selection_reasons = dict(Counter(s.reason for s in selection))
        log_event(logger, "games_selected", count=len(selection), reasons=summary.selection_reasons)

        if options.dry_run:
            summary.planned_games = [
                {"game_id": s.game_id, "game_date": s.game_date.isoformat(), "reason": s.reason} for s in selection
            ]
            summary.games_skipped = len(selection)
            summary.notes.append("Dry run: no box scores requested and no ingestion data written.")
            return

        for index, selected in enumerate(selection):
            if self.client.budget.remaining() <= 0:
                summary.games_skipped = len(selection) - index
                raise BudgetExhaustedError(
                    f"Daily request budget reached before processing {summary.games_skipped} remaining game(s)"
                )
            match = matches.get(selected.game_id)
            if match is None:
                summary.games_skipped += 1
                summary.notes.append(f"Game {selected.game_id} has no stored match metadata; skipped")
                continue
            try:
                self._process_game(match, summary, options)
            except BUDGET_ERRORS:
                summary.games_skipped = len(selection) - index
                raise
            self.metadata.heartbeat_run_lock(summary.run_id, self.clock())

    def _record_discovery(self, discovery: DiscoveryResult, summary: RunSummary, options: RunOptions) -> None:
        date_range = discovery.date_range()
        summary.games_discovered = len(discovery.games)
        summary.discovery = {
            "games": len(discovery.games),
            "total_reported": discovery.total_reported,
            "records_received": discovery.records_received,
            "pages": len(discovery.pages),
            "duplicates": discovery.duplicate_count,
            "conflicting_duplicates": len(discovery.conflicting_duplicates),
            "rejected": len(discovery.rejected),
            "season_types": discovery.season_type_distribution(),
            "date_range": [date_range[0].isoformat(), date_range[1].isoformat()] if date_range else None,
            "complete": discovery.complete,
        }
        if "unknown" in summary.discovery["season_types"]:
            summary.notes.append("Some games have no season_type; recorded as 'unknown'.")
        if discovery.rejected:
            summary.notes.append(
                f"{len(discovery.rejected)} discovery record(s) failed validation and were quarantined."
            )
        if options.dry_run:
            return
        now = self.clock()
        for page in discovery.pages:
            self.storage.write_matches_page(discovery.season, utc_date(now), summary.run_id, page.offset, page.payload)
        for rejected in discovery.rejected:
            location = self.storage.write_quarantine(
                discovery.season,
                rejected.game_date,
                rejected.game_id,
                summary.run_id,
                rejected.record,
                {"stage": "discovery", "errors": [i.to_dict() for i in rejected.issues]},
            )
            log_event(
                logger,
                "discovery_record_quarantined",
                logging.WARNING,
                game_id=rejected.game_id,
                storage_destination=location.location,
            )
        stats = self.metadata.upsert_discovered_games(discovery.games, now)
        log_event(
            logger,
            "discovery_persisted",
            inserted=stats.inserted,
            updated=stats.updated,
            score_changed=len(stats.score_changed),
        )
        if stats.score_changed:
            summary.notes.append(
                f"{len(stats.score_changed)} game(s) had final-score changes; queued for revalidation."
            )

    def _candidate_records(self, season: int, matches: dict[str, SourceMatch]) -> list[GameRecord]:
        stored = {r.game_id: r for r in self.metadata.list_games(season=season)}
        for game_id, match in matches.items():
            if game_id not in stored:  # only possible in dry-run (discovery not persisted)
                stored[game_id] = GameRecord.pending_from_match(match)
        return list(stored.values())

    def _resolve_single_game(self, options: RunOptions, summary: RunSummary) -> SourceMatch:
        game_id = options.game_id or ""
        record = self.metadata.get_game(game_id)
        if record is not None and not options.force_refresh:
            match = record.source_match()
            if match is not None:
                summary.notes.append("Game metadata taken from the metadata store (no discovery requests).")
                return match
        discovery = discover_games(
            self.client,
            options.season,
            page_size=self.settings.page_size,
            include_sport_param=self.settings.include_sport_param,
            stop_when=lambda m: m.id == game_id,
        )
        summary.discovery = {
            "games": len(discovery.games),
            "total_reported": discovery.total_reported,
            "pages": len(discovery.pages),
            "duplicates": discovery.duplicate_count,
            "rejected": len(discovery.rejected),
            "complete": discovery.complete,
        }
        match = next((g for g in discovery.games if g.id == game_id), None)
        if match is None:
            raise GameNotFoundError(
                f"Game {game_id} not found among finished season-{options.season} games "
                "(checked metadata store and /v1/matches)"
            )
        if not options.dry_run:
            now = self.clock()
            for page in discovery.pages:
                self.storage.write_matches_page(
                    options.season, utc_date(now), summary.run_id, page.offset, page.payload
                )
            self.metadata.upsert_discovered_games([match], now)
        return match

    # ------------------------------------------------------------------ per game

    def _next_retry(self, game_id: str, now: datetime) -> datetime:
        record = self.metadata.get_game(game_id)
        failures = (record.consecutive_failures if record else 0) + 1
        return compute_next_retry(now, failures, self.settings.retry_base_minutes, self.settings.retry_max_hours)

    def _fail(self, handle: AttemptHandle, summary: RunSummary, error_class: str, message: str, **extra: Any) -> None:
        now = self.clock()
        self.metadata.record_failure(handle, now, error_class, message, self._next_retry(handle.game_id, now), **extra)
        summary.games_failed += 1
        summary.failed_games.append({"game_id": handle.game_id, "error": f"{error_class}: {message}"[:300]})
        log_event(
            logger,
            "game_failed",
            logging.ERROR,
            game_id=handle.game_id,
            error_class=error_class,
            error=message[:500],
            storage_destination=extra.get("quarantine_path"),
        )

    def _process_game(self, match: SourceMatch, summary: RunSummary, options: RunOptions) -> AttemptOutcome:
        game_id = match.id
        before = self.metadata.get_game(game_id)
        handle = self.metadata.mark_processing(game_id, summary.run_id, self.clock())
        summary.games_processed += 1
        fetched_at = self.clock()
        try:
            fetch = fetch_box_score(self.client, game_id, fetched_at)
        except BUDGET_ERRORS:
            self.metadata.revert_processing(handle, self.clock(), "request budget/quota exhausted")
            summary.games_processed -= 1
            raise
        except FATAL_API_ERRORS as exc:
            self._fail(handle, summary, type(exc).__name__, str(exc), request_id=exc.request_id)
            raise
        except ApiNotFoundError as exc:
            self._fail(handle, summary, type(exc).__name__, str(exc), request_id=exc.request_id)
            return AttemptOutcome.FAILED
        except ApiError as exc:
            self._fail(handle, summary, type(exc).__name__, str(exc), request_id=exc.request_id)
            return AttemptOutcome.FAILED

        validation = validate_box_score(fetch.payload, match)
        content_hash = box_score_content_hash(fetch.payload)
        log_event(
            logger,
            "box_score_validated",
            game_id=game_id,
            validation_result=validation.outcome.value,
            errors=len(validation.errors),
            warnings=len(validation.warnings),
            players=validation.player_count,
            request_id=fetch.request_id,
            content_hash=content_hash[:16],
        )
        for warning in validation.warnings[:20]:
            log_event(
                logger,
                "validation_warning",
                logging.WARNING,
                game_id=game_id,
                code=warning.code,
                detail=warning.message,
                player_id=warning.player_id,
            )

        try:
            raw = self.storage.write_box_score_raw(match.season, match.game_date, game_id, content_hash, fetch.payload)
        except (StorageError, OSError) as exc:
            self._fail(
                handle,
                summary,
                type(exc).__name__,
                f"raw write failed: {exc}",
                content_hash=content_hash,
                request_id=fetch.request_id,
            )
            return AttemptOutcome.FAILED
        log_event(
            logger, "raw_box_score_stored", game_id=game_id, storage_destination=raw.location, created=raw.created
        )

        if validation.outcome is BoxScoreOutcome.UNAVAILABLE:
            now = self.clock()
            self.metadata.record_awaiting_data(
                handle, now, self._next_retry(game_id, now), raw.location, content_hash, fetch.request_id
            )
            summary.games_awaiting_data += 1
            summary.awaiting_games.append(game_id)
            log_event(logger, "game_awaiting_data", game_id=game_id)
            return AttemptOutcome.AWAITING_DATA

        if validation.outcome is BoxScoreOutcome.INVALID:
            try:
                quarantine = self.storage.write_quarantine(
                    match.season,
                    match.game_date,
                    game_id,
                    summary.run_id,
                    fetch.payload,
                    {
                        "stage": "box_score",
                        "game_id": game_id,
                        "run_id": summary.run_id,
                        "content_hash": content_hash,
                        "request_id": fetch.request_id,
                        "expected_home_points": match.home_score,
                        "expected_away_points": match.away_score,
                        **validation.diagnostics(),
                    },
                ).location
            except (StorageError, OSError) as exc:
                quarantine = None
                log_event(logger, "quarantine_write_failed", logging.ERROR, game_id=game_id, error=str(exc))
            self._fail(
                handle,
                summary,
                "DataQualityError",
                f"validation failed: {validation.error_summary()}",
                raw_file_path=raw.location,
                quarantine_path=quarantine,
                content_hash=content_hash,
                request_id=fetch.request_id,
            )
            return AttemptOutcome.FAILED

        # VALID
        meta = validation.meta
        previous_hash = before.latest_content_hash if before else None
        published_file_ok = bool(
            before and before.normalized_file_path and self.storage.exists(before.normalized_file_path)
        )
        if previous_hash == content_hash and published_file_ok and not options.force_refresh:
            self.metadata.record_unchanged(
                handle, self.clock(), fetch.request_id, meta.box_last_updated_at if meta else None
            )
            summary.games_unchanged += 1
            if (
                before
                and meta
                and before.source_last_updated_at
                and meta.box_last_updated_at
                and meta.box_last_updated_at != before.source_last_updated_at
            ):
                log_event(logger, "source_timestamp_changed_without_content_change", game_id=game_id)
            log_event(logger, "game_unchanged", game_id=game_id)
            return AttemptOutcome.UNCHANGED

        records = normalize_box_score(match, validation, extracted_at=fetched_at, run_id=summary.run_id)
        normalized_hash = normalized_content_hash(records)
        try:
            normalized = self.storage.write_normalized(match.season, match.game_date, game_id, normalized_hash, records)
        except (StorageError, OSError) as exc:
            self._fail(
                handle,
                summary,
                type(exc).__name__,
                f"normalized write failed: {exc}",
                raw_file_path=raw.location,
                content_hash=content_hash,
                request_id=fetch.request_id,
            )
            return AttemptOutcome.FAILED
        log_event(
            logger,
            "normalized_stored",
            game_id=game_id,
            storage_destination=normalized.location,
            created=normalized.created,
            records=len(records),
        )

        if previous_hash is None:
            outcome = AttemptOutcome.NEW
        elif previous_hash != content_hash:
            outcome = AttemptOutcome.UPDATED
        else:
            outcome = AttemptOutcome.UNCHANGED
        version = PublishedVersion(
            content_hash=content_hash,
            normalized_hash=normalized_hash,
            raw_file_path=raw.location,
            normalized_file_path=normalized.location,
            player_count=len(records),
            source_first_written_at=meta.box_first_written_at if meta else None,
            source_last_updated_at=meta.box_last_updated_at if meta else None,
        )
        self.metadata.record_success(handle, version, outcome, self.clock(), fetch.request_id)
        if outcome is AttemptOutcome.NEW:
            summary.games_succeeded += 1
        elif outcome is AttemptOutcome.UPDATED:
            summary.games_updated += 1
            summary.updated_games.append(game_id)
            log_event(
                logger,
                "source_correction_detected",
                logging.WARNING,
                game_id=game_id,
                previous_hash=previous_hash[:16] if previous_hash else None,
                new_hash=content_hash[:16],
            )
        else:
            summary.games_unchanged += 1
        log_event(logger, "game_published", game_id=game_id, outcome=outcome.value, players=len(records))
        return outcome


def _manifest_key(location: str | None) -> str | None:
    """S3 key for a location (the same key in both storage modes); None if not a data/ location."""
    if not location:
        return None
    try:
        return s3_key_for_location(location)
    except StorageError:
        return None


def build_manifest_rows(
    metadata: MetadataStore, season: int, generated_at: datetime, run_id: str
) -> list[dict[str, Any]]:
    """One row per game with a published version: the version downstream must load.

    Snowflake joins its loaded normalized files to the latest manifest on
    ``normalized_key`` (the object key, i.e. ``METADATA$FILENAME``).
    """
    revisions = metadata.version_counts()
    rows: list[dict[str, Any]] = []
    for g in metadata.list_games(season=season):
        if not g.has_published_version:
            continue
        rows.append(
            {
                "game_id": g.game_id,
                "season": g.season,
                "season_type": g.season_type,
                "game_date": g.game_date.isoformat(),
                "content_hash": g.latest_content_hash,
                "normalized_hash": g.normalized_hash,
                "normalized_key": _manifest_key(g.normalized_file_path),
                "raw_key": _manifest_key(g.raw_file_path),
                "published_at": to_utc_iso(g.published_at),
                "publication_revision": revisions.get(g.game_id, 1),
                "player_count": g.player_count,
                "schema_version": MANIFEST_SCHEMA_VERSION,
                "manifest_generated_at": to_utc_iso(generated_at),
                "ingestion_run_id": run_id,
            }
        )
    rows.sort(key=lambda r: (r["game_date"], r["game_id"]))
    return rows


def _options_dict(options: RunOptions) -> dict[str, Any]:
    data = asdict(options)
    data["mode"] = options.mode.value
    data["as_of_date"] = options.as_of_date.isoformat() if options.as_of_date else None
    return data


# --------------------------------------------------------------------------- wiring


def build_runner(settings: Settings, clock: Clock = utc_now) -> IngestionRunner:
    """Construct a runner with production dependencies (STORAGE_MODE storage, SQLite, real HTTP)."""
    metadata = SQLiteMetadataStore(settings.metadata_db_path)
    metadata.initialize()
    budget = PersistentRequestBudget(metadata, settings.daily_request_budget, clock)
    client = BBSApiClient(settings, budget, clock=clock)
    storage = create_storage(settings)
    return IngestionRunner(settings, client=client, storage=storage, metadata=metadata, clock=clock)


def run_ingestion(settings: Settings, options: RunOptions, runner: IngestionRunner | None = None) -> RunSummary:
    """Importable entry point (e.g. for an Airflow PythonOperator)."""
    runner = runner or build_runner(settings)
    try:
        return runner.run(options)
    finally:
        runner.client.close()


# --------------------------------------------------------------------------- CLI


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{value!r} is not an integer") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError(f"{value!r} must be >= 1")
    return parsed


def _iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{value!r} is not a YYYY-MM-DD date") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ingestion.src.main",
        description="NBA box-score ingestion from the Big Balls Sports Data (BBS) API (local or S3 storage).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "modes:\n"
            "  backfill      discover the season and ingest every game not yet SUCCESS\n"
            "  incremental   re-check the last N days (corrections, late data) + pending/retry games\n"
            "  single-game   ingest one game (requires --game-id)\n"
            "  retry-failed  retry FAILED/AWAITING_DATA games whose retry time has come (no discovery)\n"
            "  discover      discovery only: list and store completed games, no box scores\n\n"
            "exit codes: 0 success | 1 partial/failed games | 2 fatal (args/config/auth) |\n"
            "            3 API budget exhausted (resumable) | 4 another run holds the lock\n"
        ),
    )
    parser.add_argument("--mode", required=True, choices=[m.value for m in Mode], help="Execution mode.")
    parser.add_argument(
        "--season", type=_positive_int, help="Season (BBS convention: 2026 = 2026-27). Default: NBA_SEASON."
    )
    parser.add_argument("--game-id", help="Canonical game UUID (single-game mode only).")
    parser.add_argument(
        "--lookback-days",
        type=_positive_int,
        help="Incremental window size in days (default: NBA_LOOKBACK_DAYS). Incremental only.",
    )
    parser.add_argument(
        "--as-of-date",
        type=_iso_date,
        help="Execution date (YYYY-MM-DD, America/Chicago) for reproducible incremental runs. "
        "The window is the N dates before it. Incremental only.",
    )
    parser.add_argument(
        "--max-games", type=_positive_int, help="Cap the number of games selected for box-score extraction."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Discover and plan only: no box-score requests and no ingestion data written. "
        "Discovery requests still count toward the API budget.",
    )
    parser.add_argument(
        "--force-refresh",
        action="store_true",
        help="backfill: re-extract all games incl. SUCCESS; incremental/retry-failed: ignore retry "
        "schedules; single-game: re-discover metadata and re-normalize.",
    )
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], help="Override LOG_LEVEL.")
    return parser


def parse_options(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse and cross-validate CLI arguments (argparse exits with code 2 on errors)."""
    parser = build_parser()
    args = parser.parse_args(argv)
    mode = Mode(args.mode)
    if mode is Mode.SINGLE_GAME:
        if not args.game_id:
            parser.error("--game-id is required with --mode single-game")
        if not SAFE_ID_RE.match(args.game_id):
            parser.error("--game-id contains invalid characters")
        if args.max_games is not None:
            parser.error("--max-games cannot be used with --mode single-game")
    elif args.game_id:
        parser.error("--game-id is only valid with --mode single-game")
    if mode is not Mode.INCREMENTAL:
        if args.lookback_days is not None:
            parser.error("--lookback-days is only valid with --mode incremental")
        if args.as_of_date is not None:
            parser.error("--as-of-date is only valid with --mode incremental")
    if mode is Mode.DISCOVER:
        if args.force_refresh:
            parser.error("--force-refresh cannot be used with --mode discover")
        if args.max_games is not None:
            parser.error("--max-games cannot be used with --mode discover")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    # Parse first so that --help and argument errors never require configuration.
    args = parse_options(argv)
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_FATAL

    configure_logging(args.log_level or settings.log_level, settings.log_dir, secrets=[settings.api_key])
    log_event(
        logger,
        "configuration_loaded",
        storage_mode=settings.storage_mode,
        s3_bucket=settings.s3_bucket_name,
        api_key_source=settings.api_key_source,
    )
    options = RunOptions(
        mode=Mode(args.mode),
        season=args.season or settings.season,
        game_id=args.game_id,
        lookback_days=args.lookback_days or settings.lookback_days,
        as_of_date=args.as_of_date,
        max_games=args.max_games,
        dry_run=args.dry_run,
        force_refresh=args.force_refresh,
    )
    try:
        summary = run_ingestion(settings, options)
    except ConcurrentRunError as exc:
        log_event(logger, "run_locked", logging.ERROR, error=str(exc))
        print(f"Another ingestion run is in progress: {exc}", file=sys.stderr)
        return EXIT_LOCKED
    print(summary.format())
    return summary.exit_code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
