"""One-time migration of local ingestion data to the S3 data bucket.

Usage (from the repository root, with an AWS SSO session; never access keys)::

    python -m ingestion.src.migrate --bucket <bucket> --expected-account-id <id> --profile admin
    python -m ingestion.src.migrate --bucket <bucket> --expected-account-id <id> --profile admin --execute

Default is a DRY RUN: it checks everything and lists what would be uploaded,
using only read-only AWS calls (STS GetCallerIdentity, S3 ListObjectsV2).

What ``--execute`` does:

1. Refuses to run if an ingestion run holds the lock or if any file referenced by
   the metadata is missing locally (``report --integrity`` must be clean).
2. Uploads every file under the raw, normalized and quarantine directories to
   the key ``<location without data/>`` - exactly the keys :class:`S3Storage`
   uses, so the stored ``data/...`` locations in SQLite stay valid. Bytes are
   uploaded unchanged (content hashes are preserved), each with
   ``If-None-Match: *`` and a SHA-256 checksum that S3 verifies on receipt.
   An object that already exists is compared byte-for-byte (SHA-256) and never
   overwritten; a difference is reported as a conflict and fails the migration.
3. Verifies every object: its S3 SHA-256 checksum must equal the local file's,
   and per-prefix object counts must cover the local counts.
4. Uploads a consistent SQLite backup to ``metadata_backups/`` and a
   published-versions manifest to ``manifests/``.

Nothing local is modified or deleted (the database is opened read-only), and
nothing in S3 is overwritten or deleted.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
import tempfile
import uuid
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from ingestion.src.exceptions import StorageError
from ingestion.src.main import build_manifest_rows
from ingestion.src.metadata import SQLiteMetadataStore
from ingestion.src.report import ReportConfig, load_report_config
from ingestion.src.storage import TEMP_SUFFIX, LocalStorage, S3Storage, s3_key_for_location
from ingestion.src.timeutils import utc_now

CONTENT_TYPES = {".json": "application/json", ".jsonl": "application/x-ndjson"}
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2


class MigrationRefused(Exception):
    """A precondition failed; nothing was uploaded."""


@dataclass(frozen=True)
class LocalFile:
    location: str
    key: str
    path: Path
    size: int
    sha256_b64: str


@dataclass
class MigrationResult:
    executed: bool
    files: int = 0
    bytes: int = 0
    per_prefix: dict[str, int] = field(default_factory=dict)
    already_present: int = 0
    to_upload: int = 0
    uploaded: int = 0
    identical_existing: int = 0
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    verified: int = 0
    verify_failures: list[str] = field(default_factory=list)
    s3_counts: dict[str, int] = field(default_factory=dict)
    backup_key: str | None = None
    manifest_key: str | None = None
    manifest_rows: int = 0

    @property
    def ok(self) -> bool:
        return not (self.conflicts or self.errors or self.verify_failures)

    def to_dict(self) -> dict[str, Any]:
        data = dict(vars(self))
        data["ok"] = self.ok
        return data


def _sha256_b64(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return base64.b64encode(digest.digest()).decode("ascii")


def _top_prefix(key: str) -> str:
    return key.split("/", 1)[0]


def _error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None) or {}
    return str((response.get("Error") or {}).get("Code") or type(exc).__name__)


# --------------------------------------------------------------------------- preconditions


def check_preconditions(store: SQLiteMetadataStore, local: LocalStorage) -> None:
    """Refuse to migrate while a run is active or if the local data is not intact."""
    holder = store.get_lock_holder()
    if holder:
        raise MigrationRefused(f"An ingestion run holds the lock ({holder}); stop ingestion first")
    missing = [
        loc
        for role, locations in store.referenced_locations().items()
        for loc in locations
        if not (local.exists_prefix(loc) if role == "quarantine" else local.exists(loc))
    ]
    if missing:
        raise MigrationRefused(f"{len(missing)} file(s) referenced by metadata are missing locally, e.g. {missing[0]}")
    if local.find_orphaned_temp_files():
        raise MigrationRefused("Leftover temp files from interrupted writes exist; inspect them before migrating")


def inventory(local: LocalStorage, config: ReportConfig) -> list[LocalFile]:
    """Every data file to migrate, keyed exactly like S3Storage keys it."""
    files: list[LocalFile] = []
    for base in (config.raw_dir, config.normalized_dir, config.quarantine_dir):
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or (path.name.startswith(".") and path.name.endswith(TEMP_SUFFIX)):
                continue
            location = local.location_for(path)
            try:
                key = s3_key_for_location(location)
            except StorageError as exc:
                raise MigrationRefused(
                    f"{path} is not below the project's data/ directory; its location cannot map to S3"
                ) from exc
            files.append(LocalFile(location, key, path, path.stat().st_size, _sha256_b64(path)))
    return files


def verify_account(session: Any, expected_account_id: str) -> str:
    identity = session.client("sts").get_caller_identity()
    account = str(identity["Account"])
    if account != expected_account_id:
        raise MigrationRefused(f"AWS account mismatch: expected {expected_account_id}, credentials are for {account}")
    return str(identity["Arn"])


def list_existing(client: Any, bucket: str, prefixes: Sequence[str]) -> set[str]:
    keys: set[str] = set()
    paginator = client.get_paginator("list_objects_v2")
    for prefix in prefixes:
        for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix}/"):
            keys.update(obj["Key"] for obj in page.get("Contents", []))
    return keys


# --------------------------------------------------------------------------- upload + verify


def _object_sha256_b64(client: Any, bucket: str, key: str) -> str | None:
    head = client.head_object(Bucket=bucket, Key=key, ChecksumMode="ENABLED")
    checksum = head.get("ChecksumSHA256")
    if checksum and "-" not in checksum:  # "-N" suffix = multipart composite checksum
        return str(checksum)
    body = client.get_object(Bucket=bucket, Key=key)["Body"]
    try:
        return base64.b64encode(hashlib.sha256(body.read()).digest()).decode("ascii")
    finally:
        body.close()


def upload_one(client: Any, bucket: str, f: LocalFile) -> str:
    """Returns ``uploaded``, ``identical`` or ``conflict``. Never overwrites."""
    from botocore.exceptions import ClientError

    try:
        client.put_object(
            Bucket=bucket,
            Key=f.key,
            Body=f.path.read_bytes(),
            ContentType=CONTENT_TYPES.get(f.path.suffix, "application/octet-stream"),
            IfNoneMatch="*",
            ChecksumSHA256=f.sha256_b64,
        )
        return "uploaded"
    except ClientError as exc:
        if _error_code(exc) not in ("PreconditionFailed", "412"):
            raise
    return "identical" if _object_sha256_b64(client, bucket, f.key) == f.sha256_b64 else "conflict"


def migrate(
    *,
    session: Any,
    bucket: str,
    expected_account_id: str,
    config: ReportConfig,
    execute: bool,
    out: TextIO,
    workers: int = 8,
    now: datetime | None = None,
) -> MigrationResult:
    result = MigrationResult(executed=execute)
    store = SQLiteMetadataStore(config.db_path, read_only=True)
    local = LocalStorage(config.raw_dir, config.normalized_dir, config.quarantine_dir, config.project_root)

    arn = verify_account(session, expected_account_id)
    out.write(f"AWS identity: {arn}\nBucket: s3://{bucket}\n")
    check_preconditions(store, local)
    out.write("Preconditions: no active run, 0 missing referenced files, no temp files\n")

    files = inventory(local, config)
    result.files = len(files)
    result.bytes = sum(f.size for f in files)
    result.per_prefix = dict(sorted(Counter(_top_prefix(f.key) for f in files).items()))
    client = session.client("s3")
    existing = list_existing(client, bucket, list(result.per_prefix))
    result.already_present = sum(1 for f in files if f.key in existing)
    result.to_upload = result.files - result.already_present
    out.write(
        f"Local files: {result.files} ({result.bytes / 1_000_000:.1f} MB) by prefix {result.per_prefix}\n"
        f"Already in S3 (will be checked, never overwritten): {result.already_present}\n"
        f"To upload: {result.to_upload}\n"
    )
    if not execute:
        for f in [f for f in files if f.key not in existing][:10]:
            out.write(f"  would upload s3://{bucket}/{f.key} ({f.size} bytes)\n")
        out.write("DRY RUN: nothing was uploaded. Re-run with --execute to migrate.\n")
        return result

    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(lambda f: (f, _safe(upload_one, client, bucket, f)), files))
    for f, outcome in outcomes:
        if outcome == "uploaded":
            result.uploaded += 1
        elif outcome == "identical":
            result.identical_existing += 1
        elif outcome == "conflict":
            result.conflicts.append(f.key)
        else:
            result.errors.append(f"{f.key}: {outcome}")
    out.write(
        f"Uploaded: {result.uploaded}, identical already present: {result.identical_existing}, "
        f"conflicts: {len(result.conflicts)}, errors: {len(result.errors)}\n"
    )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        checks = list(pool.map(lambda f: (f, _safe(_object_sha256_b64, client, bucket, f.key)), files))
    for f, remote in checks:
        if remote == f.sha256_b64:
            result.verified += 1
        else:
            result.verify_failures.append(f.key)
    remote_keys = list_existing(client, bucket, list(result.per_prefix))
    result.s3_counts = dict(sorted(Counter(_top_prefix(k) for k in remote_keys).items()))
    for prefix, count in result.per_prefix.items():
        if result.s3_counts.get(prefix, 0) < count:
            result.verify_failures.append(f"{prefix}/: {result.s3_counts.get(prefix, 0)} objects < {count} local")
    out.write(
        f"Verified SHA-256 of {result.verified}/{result.files} objects; S3 counts {result.s3_counts}; "
        f"verification failures: {len(result.verify_failures)}\n"
    )
    if not result.ok:
        out.write("Migration FAILED: no backup or manifest written. Nothing was overwritten or deleted.\n")
        return result

    run_id = str(uuid.uuid4())
    taken_at = now or utc_now()
    s3 = S3Storage(bucket, client)
    with tempfile.TemporaryDirectory(prefix="nba-migration-") as tmp:
        backup = store.backup_to(Path(tmp) / "ingestion.db")
        result.backup_key = s3_key_for_location(s3.write_metadata_backup(backup, taken_at, run_id).location)
    seasons = sorted({g.season for g in store.list_games()})
    for season in seasons:
        rows = build_manifest_rows(store, season, taken_at, run_id)
        result.manifest_rows += len(rows)
        result.manifest_key = s3_key_for_location(s3.write_manifest(season, taken_at, run_id, rows).location)
    out.write(f"Metadata backup: s3://{bucket}/{result.backup_key}\n")
    out.write(f"Manifest: s3://{bucket}/{result.manifest_key} ({result.manifest_rows} published games)\n")
    out.write("Migration complete. Local files and the local database were not modified.\n")
    return result


def _safe(fn: Any, *args: Any) -> Any:
    try:
        return fn(*args)
    except Exception as exc:  # noqa: BLE001 - collected and reported per object
        return f"error {_error_code(exc)}"


# --------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ingestion.src.migrate", description=(__doc__ or "").splitlines()[0]
    )
    parser.add_argument("--bucket", required=True, help="Target S3 data bucket.")
    parser.add_argument("--expected-account-id", required=True, help="Refuse to run against any other AWS account.")
    parser.add_argument("--profile", help="AWS CLI profile (IAM Identity Center); default credential chain if omitted.")
    parser.add_argument("--region", default="us-east-2")
    parser.add_argument("--execute", action="store_true", help="Upload. Without it, a dry run (read-only AWS calls).")
    parser.add_argument("--report-file", type=Path, help="Write the result as JSON to this file.")
    return parser


def main(argv: Sequence[str] | None = None, out: TextIO = sys.stdout, session: Any = None) -> int:
    args = build_parser().parse_args(argv)
    config = load_report_config()
    if config.note:
        out.write(f"Configuration could not be loaded: {config.note}\n")
        return EXIT_REFUSED
    if not config.db_path.is_file():
        out.write(f"Metadata database not found: {config.db_path}\n")
        return EXIT_REFUSED
    if session is None:
        import boto3

        session = boto3.Session(profile_name=args.profile, region_name=args.region)
    try:
        result = migrate(
            session=session,
            bucket=args.bucket,
            expected_account_id=args.expected_account_id,
            config=config,
            execute=args.execute,
            out=out,
        )
    except MigrationRefused as exc:
        out.write(f"REFUSED: {exc}\nNothing was uploaded.\n")
        return EXIT_REFUSED
    if args.report_file:
        args.report_file.write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
    return EXIT_OK if result.ok else EXIT_FAILED


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
