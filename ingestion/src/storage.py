"""Storage abstraction and local filesystem implementation.

Layout (all partitions use ``key=value`` directories for later Snowflake/S3 use)::

    <raw>/matches/season=S/extraction_date=YYYY-MM-DD/run_id=R/page_0000.json
    <raw>/box_scores/season=S/game_date=D/game_id=G/payload_<content_hash>.json
    <normalized>/player_game_stats/season=S/game_date=D/game_id=G/version_<hash>.jsonl
    <quarantine>/season=S/game_date=D/game_id=G/run_id=R/{response.json,validation_errors.json}

Immutability: content-addressed objects (box-score payloads and normalized
versions) are written once. If an object with the same name exists, its content
hash is re-verified and the write is skipped; a mismatch raises ``StorageError``
and nothing is overwritten. All writes are atomic (temp file + fsync + rename),
so readers never observe partially written files. A crash can leave a hidden
``.<name>.<uuid>.tmp`` file, which is never read and is reported by
:meth:`LocalStorage.find_orphaned_temp_files`.

Content hashing (``box_score_content_hash``):

* Included: the full ``data`` object (player arrays sorted by ``player_id`` so
  that pure re-ordering is not a revision) and all ``meta`` fields except those
  listed in ``VOLATILE_BOX_META_FIELDS``.
* Excluded: ``box_first_written_at``, ``box_last_updated_at``, ``box_rows_revised``
  (source bookkeeping that can change without any statistic changing) and all
  ingestion metadata (run id, extraction time, request id) - those are never
  part of the payload in the first place.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from ingestion.src.exceptions import StorageError
from ingestion.src.models import NORMALIZED_VOLATILE_FIELDS, SAFE_ID_RE

VOLATILE_BOX_META_FIELDS: frozenset[str] = frozenset(
    {"box_first_written_at", "box_last_updated_at", "box_rows_revised"}
)
TEMP_SUFFIX = ".tmp"


# --------------------------------------------------------------------------- hashing


def canonical_json(value: Any) -> str:
    """Deterministic JSON: sorted keys, no whitespace, UTF-8 preserved."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _player_sort_key(row: Any) -> tuple[str, str]:
    if isinstance(row, dict):
        return (str(row.get("player_id")), canonical_json(row))
    return ("", canonical_json(row))


def box_score_content_hash(payload: Any) -> str:
    """SHA-256 of the meaningful content of a box-score payload (see module docs)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        return sha256_hex(canonical_json(payload))
    data = payload["data"]
    canonical_data = {
        key: sorted(value, key=_player_sort_key) if isinstance(value, list) else value for key, value in data.items()
    }
    meta = payload.get("meta")
    canonical_meta = (
        {k: v for k, v in meta.items() if k not in VOLATILE_BOX_META_FIELDS} if isinstance(meta, dict) else meta
    )
    extra = {k: v for k, v in payload.items() if k not in ("data", "meta")}
    return sha256_hex(canonical_json({"data": canonical_data, "meta": canonical_meta, "extra": extra}))


def normalized_content_hash(records: Iterable[dict[str, Any]]) -> str:
    """SHA-256 of normalized records excluding per-run fields (run id, extracted_at)."""
    stable = [{k: v for k, v in record.items() if k not in NORMALIZED_VOLATILE_FIELDS} for record in records]
    stable.sort(key=lambda r: (str(r.get("game_id")), str(r.get("player_id"))))
    return sha256_hex(canonical_json(stable))


# --------------------------------------------------------------------------- interface


@dataclass(frozen=True)
class StoredObject:
    """Result of a write: storage location and whether a new object was created."""

    location: str
    created: bool


class Storage(Protocol):
    """Storage backend interface. A future S3 implementation provides the same methods."""

    def write_matches_page(
        self, season: int, extraction_date: date, run_id: str, offset: int, payload: Any
    ) -> StoredObject: ...

    def write_box_score_raw(
        self, season: int, game_date: date, game_id: str, content_hash: str, payload: Any
    ) -> StoredObject: ...

    def write_normalized(
        self,
        season: int,
        game_date: date,
        game_id: str,
        normalized_hash: str,
        records: list[dict[str, Any]],
    ) -> StoredObject: ...

    def write_quarantine(
        self,
        season: int,
        game_date: date | str | None,
        game_id: str | None,
        run_id: str,
        response: Any,
        diagnostics: dict[str, Any],
    ) -> StoredObject: ...

    def exists(self, location: str) -> bool: ...


# --------------------------------------------------------------------------- local


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically (same-directory temp file + ``os.replace``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}{TEMP_SUFFIX}")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        # Only our own temp file is removed; the target is never touched on failure.
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _safe_component(value: str | None, fallback_seed: Any) -> str:
    if value is not None and SAFE_ID_RE.match(value):
        return value
    return f"unknown-{sha256_hex(canonical_json(fallback_seed))[:12]}"


def _date_component(value: date | str | None) -> str:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            return "unknown"
    return "unknown"


class LocalStorage:
    """Filesystem storage rooted at the configured raw/normalized/quarantine directories."""

    def __init__(
        self,
        raw_dir: Path,
        normalized_dir: Path,
        quarantine_dir: Path,
        project_root: Path | None = None,
    ) -> None:
        self.raw_dir = Path(raw_dir)
        self.normalized_dir = Path(normalized_dir)
        self.quarantine_dir = Path(quarantine_dir)
        self.project_root = Path(project_root) if project_root else None

    # -- location helpers ----------------------------------------------------------

    def location_for(self, path: Path) -> str:
        """Portable location string: project-relative POSIX path when possible."""
        if self.project_root is not None:
            try:
                return path.resolve().relative_to(self.project_root.resolve()).as_posix()
            except ValueError:
                pass
        return path.resolve().as_posix()

    def path_for(self, location: str) -> Path:
        path = Path(location)
        if not path.is_absolute() and self.project_root is not None:
            path = self.project_root / path
        return path

    def exists(self, location: str) -> bool:
        return self.path_for(location).is_file()

    def read_json(self, location: str) -> Any:
        return json.loads(self.path_for(location).read_text(encoding="utf-8"))

    def read_jsonl(self, location: str) -> list[dict[str, Any]]:
        lines = self.path_for(location).read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    # -- writes ----------------------------------------------------------------------

    def write_matches_page(
        self, season: int, extraction_date: date, run_id: str, offset: int, payload: Any
    ) -> StoredObject:
        path = (
            self.raw_dir
            / "matches"
            / f"season={season}"
            / f"extraction_date={extraction_date.isoformat()}"
            / f"run_id={_safe_component(run_id, run_id)}"
            / f"page_{offset:04d}.json"
        )
        if path.exists():
            raise StorageError(f"Refusing to overwrite existing discovery page {path}")
        atomic_write_text(path, json.dumps(payload, indent=2, ensure_ascii=False))
        return StoredObject(self.location_for(path), True)

    def write_box_score_raw(
        self, season: int, game_date: date, game_id: str, content_hash: str, payload: Any
    ) -> StoredObject:
        path = (
            self.raw_dir
            / "box_scores"
            / f"season={season}"
            / f"game_date={_date_component(game_date)}"
            / f"game_id={_safe_component(game_id, game_id)}"
            / f"payload_{content_hash}.json"
        )
        if path.exists():
            existing = json.loads(path.read_text(encoding="utf-8"))
            if box_score_content_hash(existing) != content_hash:
                raise StorageError(f"Integrity check failed for immutable raw object {path}")
            return StoredObject(self.location_for(path), False)
        if box_score_content_hash(payload) != content_hash:
            raise StorageError("content_hash does not match payload; refusing to write")
        atomic_write_text(path, json.dumps(payload, indent=2, ensure_ascii=False))
        return StoredObject(self.location_for(path), True)

    def write_normalized(
        self,
        season: int,
        game_date: date,
        game_id: str,
        normalized_hash: str,
        records: list[dict[str, Any]],
    ) -> StoredObject:
        path = (
            self.normalized_dir
            / "player_game_stats"
            / f"season={season}"
            / f"game_date={_date_component(game_date)}"
            / f"game_id={_safe_component(game_id, game_id)}"
            / f"version_{normalized_hash}.jsonl"
        )
        if normalized_content_hash(records) != normalized_hash:
            raise StorageError("normalized_hash does not match records; refusing to write")
        if path.exists():
            existing = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            if normalized_content_hash(existing) != normalized_hash:
                raise StorageError(f"Integrity check failed for immutable normalized object {path}")
            return StoredObject(self.location_for(path), False)
        text = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records)
        atomic_write_text(path, text)
        return StoredObject(self.location_for(path), True)

    def write_quarantine(
        self,
        season: int,
        game_date: date | str | None,
        game_id: str | None,
        run_id: str,
        response: Any,
        diagnostics: dict[str, Any],
    ) -> StoredObject:
        directory = (
            self.quarantine_dir
            / f"season={season}"
            / f"game_date={_date_component(game_date)}"
            / f"game_id={_safe_component(game_id, response)}"
            / f"run_id={_safe_component(run_id, run_id)}"
        )
        response_path = directory / "response.json"
        if response_path.exists():
            # Same run quarantining the same object twice: keep a distinct file, never overwrite.
            directory = directory / f"item_{uuid.uuid4().hex[:8]}"
            response_path = directory / "response.json"
        atomic_write_text(response_path, json.dumps(response, indent=2, ensure_ascii=False, default=str))
        atomic_write_text(
            directory / "validation_errors.json",
            json.dumps(diagnostics, indent=2, ensure_ascii=False, default=str),
        )
        return StoredObject(self.location_for(directory), True)

    # -- recovery --------------------------------------------------------------------

    def find_orphaned_temp_files(self) -> list[Path]:
        """Temp files left behind by interrupted writes (safe to ignore; never read)."""
        found: list[Path] = []
        for base in (self.raw_dir, self.normalized_dir, self.quarantine_dir):
            if base.exists():
                found.extend(p for p in base.rglob(f".*{TEMP_SUFFIX}") if p.is_file())
        return found
