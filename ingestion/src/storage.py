"""Storage abstraction with local filesystem and Amazon S3 implementations.

Layout (all partitions use ``key=value`` directories for Snowflake/S3 use)::

    <raw>/matches/season=S/extraction_date=YYYY-MM-DD/run_id=R/page_0000.json
    <raw>/box_scores/season=S/game_date=D/game_id=G/payload_<content_hash>.json
    <normalized>/player_game_stats/season=S/game_date=D/game_id=G/version_<hash>.jsonl
    <quarantine>/season=S/game_date=D/game_id=G/run_id=R/{response.json,validation_errors.json}
    <manifests>/published_versions/season=S/manifest_<YYYYMMDDTHHMMSSZ>_<run8>.jsonl
    <metadata_backups>/ingestion_db/backup_date=D/ingestion_<YYYYMMDDTHHMMSSZ>_<run8>.db

Locations: every write returns a portable *location* string, which is what the
metadata store records. Both backends use the same strings (``data/raw/...``,
``data/normalized/...``), so metadata written locally stays valid after the data
is copied to S3. The S3 object key is the location without its leading
``data/`` (see :func:`s3_key_for_location`).

Immutability: content-addressed objects (box-score payloads and normalized
versions) are written once. If an object with the same name exists, its content
hash is re-verified and the write is skipped; a mismatch raises ``StorageError``
and nothing is overwritten.

* Local: writes are atomic (temp file + fsync + rename), so readers never
  observe partially written files. A crash can leave a hidden
  ``.<name>.<uuid>.tmp`` file, which is never read and is reported by
  :meth:`LocalStorage.find_orphaned_temp_files`.
* S3: each object is one ``PutObject`` with ``If-None-Match: *`` (S3 rejects
  the write if the key exists, so two writers can never overwrite each other)
  and a SHA-256 checksum. PUTs are atomic; there are no temp keys and nothing
  is ever deleted (the runtime role has no delete permission).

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
import shutil
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ingestion.src.exceptions import StorageError
from ingestion.src.models import NORMALIZED_VOLATILE_FIELDS, SAFE_ID_RE

if TYPE_CHECKING:  # pragma: no cover
    from ingestion.src.config import Settings

VOLATILE_BOX_META_FIELDS: frozenset[str] = frozenset(
    {"box_first_written_at", "box_last_updated_at", "box_rows_revised"}
)
TEMP_SUFFIX = ".tmp"
LOCATION_ROOT = "data"
MANIFEST_SCHEMA_VERSION = "1"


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
    """Storage backend interface, implemented by :class:`LocalStorage` and :class:`S3Storage`."""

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

    def write_manifest(
        self, season: int, generated_at: datetime, run_id: str, rows: Sequence[dict[str, Any]]
    ) -> StoredObject: ...

    def write_metadata_backup(self, source: Path, taken_at: datetime, run_id: str) -> StoredObject: ...

    def exists(self, location: str) -> bool: ...

    def exists_prefix(self, location: str) -> bool: ...

    def read_json(self, location: str) -> Any: ...

    def read_jsonl(self, location: str) -> list[dict[str, Any]]: ...

    def list_locations(self, location_prefix: str, suffix: str) -> list[str]: ...

    def find_orphaned_temp_files(self) -> list[Path]: ...


# --------------------------------------------------------------------------- shared helpers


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


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


# Relative path segments below each storage area (identical for both backends).


def _matches_page_parts(season: int, extraction_date: date, run_id: str, offset: int) -> tuple[str, ...]:
    return (
        "matches",
        f"season={season}",
        f"extraction_date={extraction_date.isoformat()}",
        f"run_id={_safe_component(run_id, run_id)}",
        f"page_{offset:04d}.json",
    )


def _box_score_parts(season: int, game_date: date, game_id: str, content_hash: str) -> tuple[str, ...]:
    return (
        "box_scores",
        f"season={season}",
        f"game_date={_date_component(game_date)}",
        f"game_id={_safe_component(game_id, game_id)}",
        f"payload_{content_hash}.json",
    )


def _normalized_parts(season: int, game_date: date, game_id: str, normalized_hash: str) -> tuple[str, ...]:
    return (
        "player_game_stats",
        f"season={season}",
        f"game_date={_date_component(game_date)}",
        f"game_id={_safe_component(game_id, game_id)}",
        f"version_{normalized_hash}.jsonl",
    )


def _quarantine_parts(
    season: int, game_date: date | str | None, game_id: str | None, run_id: str, response: Any
) -> tuple[str, ...]:
    return (
        f"season={season}",
        f"game_date={_date_component(game_date)}",
        f"game_id={_safe_component(game_id, response)}",
        f"run_id={_safe_component(run_id, run_id)}",
    )


def _manifest_parts(season: int, generated_at: datetime, run_id: str) -> tuple[str, ...]:
    run8 = _safe_component(run_id, run_id)[:8]
    return ("published_versions", f"season={season}", f"manifest_{_stamp(generated_at)}_{run8}.jsonl")


def _backup_parts(taken_at: datetime, run_id: str) -> tuple[str, ...]:
    run8 = _safe_component(run_id, run_id)[:8]
    day = taken_at.astimezone(UTC).date().isoformat()
    return ("ingestion_db", f"backup_date={day}", f"ingestion_{_stamp(taken_at)}_{run8}.db")


def _box_json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _diag_json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


def _jsonl(records: Iterable[dict[str, Any]]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records)


def _parse_jsonl(text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def s3_key_for_location(location: str) -> str:
    """S3 key for a storage location: the location without its leading ``data/``.

    ``data/raw/box_scores/...`` -> ``raw/box_scores/...``. Locations are always
    relative POSIX paths below ``data/``; anything else (absolute paths, ``..``)
    is rejected so a bad metadata value can never address another prefix.
    """
    prefix = f"{LOCATION_ROOT}/"
    if not location.startswith(prefix) or ".." in location.split("/") or "\\" in location:
        raise StorageError(f"Location is not a storage location below {prefix!r}: {location!r}")
    key = location[len(prefix) :]
    if not key:
        raise StorageError(f"Empty storage location: {location!r}")
    return key


def location_for_s3_key(key: str) -> str:
    return f"{LOCATION_ROOT}/{key}"


# --------------------------------------------------------------------------- local


class LocalStorage:
    """Filesystem storage rooted at the configured raw/normalized/quarantine directories."""

    def __init__(
        self,
        raw_dir: Path,
        normalized_dir: Path,
        quarantine_dir: Path,
        project_root: Path | None = None,
        manifest_dir: Path | None = None,
        metadata_backup_dir: Path | None = None,
    ) -> None:
        self.raw_dir = Path(raw_dir)
        self.normalized_dir = Path(normalized_dir)
        self.quarantine_dir = Path(quarantine_dir)
        self.project_root = Path(project_root) if project_root else None
        self.manifest_dir = Path(manifest_dir) if manifest_dir else self.raw_dir.parent / "manifests"
        self.metadata_backup_dir = (
            Path(metadata_backup_dir) if metadata_backup_dir else self.raw_dir.parent / "metadata_backups"
        )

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

    def exists_prefix(self, location: str) -> bool:
        """True if ``location`` is a directory (e.g. a quarantine directory)."""
        return self.path_for(location).is_dir()

    def read_json(self, location: str) -> Any:
        return json.loads(self.path_for(location).read_text(encoding="utf-8"))

    def read_jsonl(self, location: str) -> list[dict[str, Any]]:
        return _parse_jsonl(self.path_for(location).read_text(encoding="utf-8"))

    def list_locations(self, location_prefix: str, suffix: str) -> list[str]:
        """Sorted locations of files below ``location_prefix`` ending in ``suffix`` (temp files excluded)."""
        base = self.path_for(location_prefix)
        if not base.exists():
            return []
        return sorted(
            self.location_for(p)
            for p in base.rglob(f"*{suffix}")
            if p.is_file() and not (p.name.startswith(".") and p.name.endswith(TEMP_SUFFIX))
        )

    # -- writes ----------------------------------------------------------------------

    def write_matches_page(
        self, season: int, extraction_date: date, run_id: str, offset: int, payload: Any
    ) -> StoredObject:
        path = self.raw_dir.joinpath(*_matches_page_parts(season, extraction_date, run_id, offset))
        if path.exists():
            raise StorageError(f"Refusing to overwrite existing discovery page {path}")
        atomic_write_text(path, _box_json(payload))
        return StoredObject(self.location_for(path), True)

    def write_box_score_raw(
        self, season: int, game_date: date, game_id: str, content_hash: str, payload: Any
    ) -> StoredObject:
        path = self.raw_dir.joinpath(*_box_score_parts(season, game_date, game_id, content_hash))
        if path.exists():
            existing = json.loads(path.read_text(encoding="utf-8"))
            if box_score_content_hash(existing) != content_hash:
                raise StorageError(f"Integrity check failed for immutable raw object {path}")
            return StoredObject(self.location_for(path), False)
        if box_score_content_hash(payload) != content_hash:
            raise StorageError("content_hash does not match payload; refusing to write")
        atomic_write_text(path, _box_json(payload))
        return StoredObject(self.location_for(path), True)

    def write_normalized(
        self,
        season: int,
        game_date: date,
        game_id: str,
        normalized_hash: str,
        records: list[dict[str, Any]],
    ) -> StoredObject:
        path = self.normalized_dir.joinpath(*_normalized_parts(season, game_date, game_id, normalized_hash))
        if normalized_content_hash(records) != normalized_hash:
            raise StorageError("normalized_hash does not match records; refusing to write")
        if path.exists():
            existing = _parse_jsonl(path.read_text(encoding="utf-8"))
            if normalized_content_hash(existing) != normalized_hash:
                raise StorageError(f"Integrity check failed for immutable normalized object {path}")
            return StoredObject(self.location_for(path), False)
        atomic_write_text(path, _jsonl(records))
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
        directory = self.quarantine_dir.joinpath(*_quarantine_parts(season, game_date, game_id, run_id, response))
        response_path = directory / "response.json"
        if response_path.exists():
            # Same run quarantining the same object twice: keep a distinct file, never overwrite.
            directory = directory / f"item_{uuid.uuid4().hex[:8]}"
            response_path = directory / "response.json"
        atomic_write_text(response_path, _diag_json(response))
        atomic_write_text(directory / "validation_errors.json", _diag_json(diagnostics))
        return StoredObject(self.location_for(directory), True)

    def write_manifest(
        self, season: int, generated_at: datetime, run_id: str, rows: Sequence[dict[str, Any]]
    ) -> StoredObject:
        path = self.manifest_dir.joinpath(*_manifest_parts(season, generated_at, run_id))
        if path.exists():
            raise StorageError(f"Refusing to overwrite existing manifest {path}")
        atomic_write_text(path, _jsonl(rows))
        return StoredObject(self.location_for(path), True)

    def write_metadata_backup(self, source: Path, taken_at: datetime, run_id: str) -> StoredObject:
        path = self.metadata_backup_dir.joinpath(*_backup_parts(taken_at, run_id))
        if path.exists():
            raise StorageError(f"Refusing to overwrite existing metadata backup {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}{TEMP_SUFFIX}")
        try:
            shutil.copyfile(source, tmp)
            os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return StoredObject(self.location_for(path), True)

    # -- recovery --------------------------------------------------------------------

    def find_orphaned_temp_files(self) -> list[Path]:
        """Temp files left behind by interrupted writes (safe to ignore; never read)."""
        found: list[Path] = []
        for base in (self.raw_dir, self.normalized_dir, self.quarantine_dir, self.manifest_dir):
            if base.exists():
                found.extend(p for p in base.rglob(f".*{TEMP_SUFFIX}") if p.is_file())
        return found


# --------------------------------------------------------------------------- S3

_MISSING_CODES = frozenset({"404", "NoSuchKey", "NotFound"})
_EXISTS_CODES = frozenset({"PreconditionFailed", "412"})
_CONFLICT_CODES = frozenset({"ConditionalRequestConflict", "409"})


def _error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None) or {}
    return str((response.get("Error") or {}).get("Code") or "")


def create_s3_client(region: str | None) -> Any:
    """boto3 S3 client using the default credential chain (instance profile on EC2; never keys in config)."""
    import boto3
    from botocore.config import Config

    config = Config(
        region_name=region,
        retries={"mode": "standard", "total_max_attempts": 5},  # 1 try + 4 retries
        connect_timeout=10,
        read_timeout=60,
    )
    return boto3.client("s3", config=config)


class S3Storage:
    """Amazon S3 storage with the same layout, locations and immutability rules as :class:`LocalStorage`.

    Areas map to key prefixes ``raw/``, ``normalized/``, ``quarantine/``,
    ``manifests/`` and ``metadata_backups/``. The caller needs only
    ``s3:PutObject``, ``s3:GetObject`` and ``s3:ListBucket``; nothing is deleted
    and there are no temporary keys.
    """

    RAW = "raw"
    NORMALIZED = "normalized"
    QUARANTINE = "quarantine"
    MANIFESTS = "manifests"
    METADATA_BACKUPS = "metadata_backups"

    def __init__(self, bucket: str, client: Any, *, conflict_retries: int = 3, conflict_sleep: float = 0.5) -> None:
        if not bucket:
            raise StorageError("S3 bucket name is required")
        self.bucket = bucket
        self.client = client
        self._conflict_retries = conflict_retries
        self._conflict_sleep = conflict_sleep

    # -- low level -------------------------------------------------------------------

    @staticmethod
    def _location(area: str, parts: Sequence[str]) -> str:
        return "/".join((LOCATION_ROOT, area, *parts))

    def _fail(self, action: str, key: str, exc: Exception) -> StorageError:
        code = _error_code(exc) or type(exc).__name__
        return StorageError(f"S3 {action} failed for s3://{self.bucket}/{key}: {code}")

    def _put_if_absent(self, key: str, body: bytes, content_type: str) -> bool:
        """PUT only if the key does not exist. Returns False if it already exists."""
        from botocore.exceptions import BotoCoreError, ClientError

        attempt = 0
        while True:
            try:
                self.client.put_object(
                    Bucket=self.bucket,
                    Key=key,
                    Body=body,
                    ContentType=content_type,
                    IfNoneMatch="*",
                    ChecksumAlgorithm="SHA256",
                )
                return True
            except ClientError as exc:
                code = _error_code(exc)
                if code in _EXISTS_CODES:
                    return False
                if code in _CONFLICT_CODES and attempt < self._conflict_retries:
                    # A concurrent write to the same key is in flight; S3 asks the caller to retry.
                    attempt += 1
                    time.sleep(self._conflict_sleep * attempt)
                    continue
                raise self._fail("PutObject", key, exc) from exc
            except BotoCoreError as exc:
                raise self._fail("PutObject", key, exc) from exc

    def _get_text(self, key: str) -> str:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"]
            try:
                data = body.read()
            finally:
                body.close()
        except (ClientError, BotoCoreError) as exc:
            raise self._fail("GetObject", key, exc) from exc
        return data.decode("utf-8")

    # -- reads -----------------------------------------------------------------------

    def exists(self, location: str) -> bool:
        """``HeadObject``: 404 means missing. Anything else (403, throttling) raises - never "missing"."""
        from botocore.exceptions import BotoCoreError, ClientError

        key = s3_key_for_location(location)
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as exc:
            if _error_code(exc) in _MISSING_CODES:
                return False
            raise self._fail("HeadObject", key, exc) from exc
        except BotoCoreError as exc:
            raise self._fail("HeadObject", key, exc) from exc

    def exists_prefix(self, location: str) -> bool:
        """True if at least one object exists below ``location/`` (e.g. a quarantine directory)."""
        from botocore.exceptions import BotoCoreError, ClientError

        prefix = s3_key_for_location(location).rstrip("/") + "/"
        try:
            response = self.client.list_objects_v2(Bucket=self.bucket, Prefix=prefix, MaxKeys=1)
        except (ClientError, BotoCoreError) as exc:
            raise self._fail("ListObjectsV2", prefix, exc) from exc
        return bool(response.get("KeyCount") or response.get("Contents"))

    def read_json(self, location: str) -> Any:
        return json.loads(self._get_text(s3_key_for_location(location)))

    def read_jsonl(self, location: str) -> list[dict[str, Any]]:
        return _parse_jsonl(self._get_text(s3_key_for_location(location)))

    def list_locations(self, location_prefix: str, suffix: str) -> list[str]:
        from botocore.exceptions import BotoCoreError, ClientError

        prefix = s3_key_for_location(location_prefix).rstrip("/") + "/"
        found: list[str] = []
        try:
            paginator = self.client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                found.extend(
                    location_for_s3_key(obj["Key"]) for obj in page.get("Contents", []) if obj["Key"].endswith(suffix)
                )
        except (ClientError, BotoCoreError) as exc:
            raise self._fail("ListObjectsV2", prefix, exc) from exc
        return sorted(found)

    def find_orphaned_temp_files(self) -> list[Path]:
        """S3 PUTs are atomic and no temp keys are used, so there is never anything to report."""
        return []

    # -- writes ----------------------------------------------------------------------

    def write_matches_page(
        self, season: int, extraction_date: date, run_id: str, offset: int, payload: Any
    ) -> StoredObject:
        location = self._location(self.RAW, _matches_page_parts(season, extraction_date, run_id, offset))
        key = s3_key_for_location(location)
        if not self._put_if_absent(key, _box_json(payload).encode("utf-8"), "application/json"):
            raise StorageError(f"Refusing to overwrite existing discovery page s3://{self.bucket}/{key}")
        return StoredObject(location, True)

    def write_box_score_raw(
        self, season: int, game_date: date, game_id: str, content_hash: str, payload: Any
    ) -> StoredObject:
        location = self._location(self.RAW, _box_score_parts(season, game_date, game_id, content_hash))
        key = s3_key_for_location(location)
        if box_score_content_hash(payload) != content_hash:
            raise StorageError("content_hash does not match payload; refusing to write")
        if self._put_if_absent(key, _box_json(payload).encode("utf-8"), "application/json"):
            return StoredObject(location, True)
        existing = json.loads(self._get_text(key))
        if box_score_content_hash(existing) != content_hash:
            raise StorageError(f"Integrity check failed for immutable raw object s3://{self.bucket}/{key}")
        return StoredObject(location, False)

    def write_normalized(
        self,
        season: int,
        game_date: date,
        game_id: str,
        normalized_hash: str,
        records: list[dict[str, Any]],
    ) -> StoredObject:
        location = self._location(self.NORMALIZED, _normalized_parts(season, game_date, game_id, normalized_hash))
        key = s3_key_for_location(location)
        if normalized_content_hash(records) != normalized_hash:
            raise StorageError("normalized_hash does not match records; refusing to write")
        if self._put_if_absent(key, _jsonl(records).encode("utf-8"), "application/x-ndjson"):
            return StoredObject(location, True)
        existing = _parse_jsonl(self._get_text(key))
        if normalized_content_hash(existing) != normalized_hash:
            raise StorageError(f"Integrity check failed for immutable normalized object s3://{self.bucket}/{key}")
        return StoredObject(location, False)

    def write_quarantine(
        self,
        season: int,
        game_date: date | str | None,
        game_id: str | None,
        run_id: str,
        response: Any,
        diagnostics: dict[str, Any],
    ) -> StoredObject:
        directory = self._location(self.QUARANTINE, _quarantine_parts(season, game_date, game_id, run_id, response))
        body = _diag_json(response).encode("utf-8")
        if not self._put_if_absent(s3_key_for_location(f"{directory}/response.json"), body, "application/json"):
            # Same run quarantining the same object twice: keep a distinct object, never overwrite.
            directory = f"{directory}/item_{uuid.uuid4().hex[:8]}"
            if not self._put_if_absent(s3_key_for_location(f"{directory}/response.json"), body, "application/json"):
                raise StorageError(f"Quarantine location already exists: {directory}")
        errors_key = s3_key_for_location(f"{directory}/validation_errors.json")
        if not self._put_if_absent(errors_key, _diag_json(diagnostics).encode("utf-8"), "application/json"):
            raise StorageError(f"Quarantine diagnostics already exist: s3://{self.bucket}/{errors_key}")
        return StoredObject(directory, True)

    def write_manifest(
        self, season: int, generated_at: datetime, run_id: str, rows: Sequence[dict[str, Any]]
    ) -> StoredObject:
        location = self._location(self.MANIFESTS, _manifest_parts(season, generated_at, run_id))
        key = s3_key_for_location(location)
        if not self._put_if_absent(key, _jsonl(rows).encode("utf-8"), "application/x-ndjson"):
            raise StorageError(f"Refusing to overwrite existing manifest s3://{self.bucket}/{key}")
        return StoredObject(location, True)

    def write_metadata_backup(self, source: Path, taken_at: datetime, run_id: str) -> StoredObject:
        location = self._location(self.METADATA_BACKUPS, _backup_parts(taken_at, run_id))
        key = s3_key_for_location(location)
        if not self._put_if_absent(key, Path(source).read_bytes(), "application/vnd.sqlite3"):
            raise StorageError(f"Refusing to overwrite existing metadata backup s3://{self.bucket}/{key}")
        return StoredObject(location, True)


# --------------------------------------------------------------------------- factory


def create_storage(settings: Settings, s3_client: Any = None) -> LocalStorage | S3Storage:
    """Storage backend selected by ``STORAGE_MODE``."""
    if settings.storage_mode == "s3":
        if not settings.s3_bucket_name:
            raise StorageError("S3_BUCKET_NAME is required when STORAGE_MODE=s3")
        return S3Storage(settings.s3_bucket_name, s3_client or create_s3_client(settings.aws_region))
    return LocalStorage(
        settings.raw_dir,
        settings.normalized_dir,
        settings.quarantine_dir,
        settings.project_root,
        manifest_dir=settings.manifest_dir,
        metadata_backup_dir=settings.metadata_backup_dir,
    )
