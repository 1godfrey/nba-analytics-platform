"""Time helpers.

Conventions used throughout the ingestion module:

* All stored/persisted timestamps are timezone-aware UTC, serialized as ISO 8601
  with millisecond precision and a ``Z`` suffix (lexicographically sortable).
* Scheduling-related calendar dates (the incremental window, ``--as-of-date``)
  are computed in the configured application timezone (America/Chicago).
* Source ``game_date`` values are treated as source-defined calendar dates and
  are never shifted between timezones.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


def to_utc_iso(value: datetime | None) -> str | None:
    """Serialize an aware datetime as a UTC ISO 8601 string (``...Z``)."""
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("Refusing to serialize a naive datetime; timestamps must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_utc_iso(value: str | None) -> datetime | None:
    """Parse a timestamp produced by :func:`to_utc_iso` (or any aware ISO string)."""
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"Timestamp {value!r} is not timezone-aware")
    return parsed.astimezone(UTC)


def local_date(moment: datetime, tz: ZoneInfo) -> date:
    """Return the calendar date of ``moment`` in timezone ``tz``."""
    if moment.tzinfo is None:
        raise ValueError("local_date requires a timezone-aware datetime")
    return moment.astimezone(tz).date()


def utc_date(moment: datetime) -> date:
    """Return the UTC calendar date of an aware datetime."""
    if moment.tzinfo is None:
        raise ValueError("utc_date requires a timezone-aware datetime")
    return moment.astimezone(UTC).date()
