"""Structured logging.

* Console handler: human-readable ``timestamp LEVEL event key=value ...`` lines.
* File handler: JSON lines in ``<LOG_DIR>/ingestion.log`` rotated at 5 MB (5 backups).
* Every record carries the current ingestion ``run_id`` (via a context variable).
* All output passes through a redaction step that removes configured secrets and
  any ``Bearer <token>`` pattern. The application never logs headers or settings
  objects in the first place; redaction is defense in depth.

Use :func:`log_event` to emit events::

    log_event(logger, "api_request", endpoint="/v1/matches", status_code=200)
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from contextvars import ContextVar
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

LOGGER_NAME = "ingestion"
LOG_FILE_NAME = "ingestion.log"
_RESERVED = frozenset(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")
_run_id_var: ContextVar[str | None] = ContextVar("ingestion_run_id", default=None)
_HANDLER_MARK = "_ingestion_handler"


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a logger in the ingestion namespace."""
    return logging.getLogger(LOGGER_NAME if not name else f"{LOGGER_NAME}.{name}")


def set_run_id(run_id: str | None) -> None:
    """Attach ``run_id`` to every subsequent log record in this context."""
    _run_id_var.set(run_id)


def current_run_id() -> str | None:
    return _run_id_var.get()


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields: Any) -> None:
    """Log a structured event. ``fields`` become top-level keys in JSON output."""
    logger.log(level, event, extra={"event": event, "fields": fields})


class Redactor:
    """Removes secrets from formatted log output."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets = sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "***REDACTED***")
        return _BEARER_RE.sub(r"\1***REDACTED***", text)


class _ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "run_id"):
            record.run_id = _run_id_var.get()
        return True


def _event_fields(record: logging.LogRecord) -> dict[str, Any]:
    fields = getattr(record, "fields", None)
    result: dict[str, Any] = dict(fields) if isinstance(fields, dict) else {}
    for key, value in vars(record).items():
        if key not in _RESERVED and key not in ("fields", "event", "run_id"):
            result.setdefault(key, value)
    return result


class JsonFormatter(logging.Formatter):
    """Formats records as single-line JSON objects."""

    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redact = redactor

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "event": getattr(record, "event", None) or "log",
            "run_id": getattr(record, "run_id", None),
            "message": record.getMessage(),
        }
        for key, value in _event_fields(record).items():
            payload.setdefault(key, value)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return self._redact(json.dumps(payload, default=str, ensure_ascii=False))


class ConsoleFormatter(logging.Formatter):
    """Formats records as ``timestamp LEVEL event key=value ...``."""

    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redact = redactor

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        event = getattr(record, "event", None)
        parts = [timestamp, f"{record.levelname:<7}", event or record.getMessage()]
        run_id = getattr(record, "run_id", None)
        if run_id:
            parts.append(f"run_id={run_id}")
        for key, value in _event_fields(record).items():
            if value is None:
                continue
            parts.append(f"{key}={value}")
        line = " ".join(str(p) for p in parts)
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return self._redact(line)


def configure_logging(
    level: str = "INFO",
    log_dir: Path | None = None,
    secrets: Iterable[str] = (),
    *,
    console: bool = True,
) -> logging.Logger:
    """Configure the ingestion logger. Safe to call repeatedly (handlers are replaced)."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level.upper())
    for handler in list(logger.handlers):
        if getattr(handler, _HANDLER_MARK, False):
            logger.removeHandler(handler)
            handler.close()
    redactor = Redactor(secrets)
    handlers: list[logging.Handler] = []
    if console:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(ConsoleFormatter(redactor))
        handlers.append(console_handler)
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / LOG_FILE_NAME, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(JsonFormatter(redactor))
        handlers.append(file_handler)
    for handler in handlers:
        # Handler-level filter so records propagated from child loggers get run_id too.
        handler.addFilter(_ContextFilter())
        setattr(handler, _HANDLER_MARK, True)
        logger.addHandler(handler)
    return logger


def shutdown_logging() -> None:
    """Close and detach handlers installed by :func:`configure_logging`."""
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        if getattr(handler, _HANDLER_MARK, False):
            logger.removeHandler(handler)
            handler.close()
