"""BBS API client.

Responsibilities:

* One ``requests.Session`` per client (connection reuse, central Bearer auth).
* Every HTTP *attempt* (including retries) first reserves one unit of the daily
  request budget and then waits for the minute-level rate limiter.
* Transient failures (timeouts, connection errors, 408, 429, 500, 502, 503, 504)
  are retried with exponential backoff and jitter, honoring ``Retry-After``
  (seconds or HTTP-date). Retries are implemented with ``tenacity``.
* Non-retryable statuses raise typed exceptions (see ``exceptions.py``).
* A 429 whose body/headers indicate an exhausted *daily* quota, or whose
  ``Retry-After`` exceeds ``max_backoff_seconds``, raises ``QuotaExhaustedError``
  so the run stops and preserves pending work.
* Deprecation / Sunset / successor-version headers are logged as warnings.
* Neither the API key nor request headers are ever logged.

Limitation: the persistent budget only counts requests made by this
application. Requests made with the same key elsewhere (curl, other tools) are
invisible to it; server headers are respected where available.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol

import requests
from tenacity import RetryCallState, Retrying, retry_if_exception_type, stop_after_attempt

from ingestion.src.config import Settings
from ingestion.src.exceptions import (
    ApiAuthenticationError,
    ApiBadRequestError,
    ApiClientError,
    ApiError,
    ApiForbiddenError,
    ApiNotFoundError,
    ApiResponseError,
    ApiRetryExhaustedError,
    BudgetExhaustedError,
    QuotaExhaustedError,
    RetryableApiError,
)
from ingestion.src.logging_config import get_logger, log_event
from ingestion.src.timeutils import Clock, utc_date, utc_now

logger = get_logger("api_client")

RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
DAILY_QUOTA_MARKERS = ("daily", "per day", "quota", "day limit")
DAILY_REMAINING_HEADERS = ("X-RateLimit-Remaining-Day", "X-RateLimit-Day-Remaining")
SAFE_RESPONSE_HEADERS = (
    "X-RateLimit-Limit",
    "X-RateLimit-Remaining",
    "X-RateLimit-Reset",
    "X-RateLimit-Limit-Minute",
    "X-RateLimit-Limit-Day",
    "X-RateLimit-Remaining-Day",
    "Retry-After",
    "X-Request-Id",
    "Deprecation",
    "Sunset",
    "Link",
)


class RequestBudget(Protocol):
    """Application-level request budget. ``reserve`` is called before every HTTP attempt."""

    def reserve(self) -> int:
        """Consume one request; return the count used so far. Raise BudgetExhaustedError if none left."""
        ...

    def remaining(self) -> int:
        """Requests left in the current budget period."""
        ...


class InMemoryRequestBudget:
    """Non-persistent budget, useful for tests and ad-hoc scripts."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0
        self._lock = threading.Lock()

    def reserve(self) -> int:
        with self._lock:
            if self.used >= self.limit:
                raise BudgetExhaustedError(f"Daily request budget of {self.limit} exhausted ({self.used} used)")
            self.used += 1
            return self.used

    def remaining(self) -> int:
        return max(0, self.limit - self.used)


class UsageStore(Protocol):
    def reserve_api_request(self, usage_date: str, limit: int, now: datetime) -> int: ...

    def get_api_usage(self, usage_date: str) -> int: ...


class PersistentRequestBudget:
    """Daily budget persisted in the metadata store, keyed by UTC calendar date.

    The reservation is an atomic read-check-increment inside a SQLite
    ``BEGIN IMMEDIATE`` transaction, so concurrent processes cannot bypass it.
    """

    def __init__(self, store: UsageStore, limit: int, clock: Clock = utc_now) -> None:
        self._store = store
        self.limit = limit
        self._clock = clock

    def _usage_date(self) -> str:
        return utc_date(self._clock()).isoformat()

    def reserve(self) -> int:
        return self._store.reserve_api_request(self._usage_date(), self.limit, self._clock())

    def remaining(self) -> int:
        return max(0, self.limit - self._store.get_api_usage(self._usage_date()))


class RateLimiter:
    """Sliding-window limiter: at most ``max_per_window`` attempts per ``window_seconds``."""

    def __init__(
        self,
        max_per_window: int,
        window_seconds: float = 60.0,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_per_window < 1:
            raise ValueError("max_per_window must be >= 1")
        self.max_per_window = max_per_window
        self.window_seconds = window_seconds
        self._monotonic = monotonic
        self._sleep = sleep
        self._timestamps: deque[float] = deque()
        self._lock = threading.Lock()
        self.total_wait_seconds = 0.0

    def acquire(self) -> float:
        """Block until an attempt is permitted. Returns seconds waited."""
        waited = 0.0
        with self._lock:
            while True:
                now = self._monotonic()
                while self._timestamps and self._timestamps[0] <= now - self.window_seconds:
                    self._timestamps.popleft()
                if len(self._timestamps) < self.max_per_window:
                    self._timestamps.append(now)
                    self.total_wait_seconds += waited
                    return waited
                delay = self._timestamps[0] + self.window_seconds - now
                delay = max(delay, 0.001)
                self._sleep(delay)
                waited += delay


@dataclass(frozen=True)
class ApiResponse:
    """A successful (2xx) JSON response."""

    payload: Any
    status_code: int
    endpoint: str
    request_id: str | None
    duration_ms: float
    attempts: int
    headers: Mapping[str, str] = field(default_factory=dict)


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Parse ``Retry-After`` given as delta-seconds or an HTTP-date. Returns seconds (>= 0)."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        reference = now or datetime.now(UTC)
        return max(0.0, (when - reference).total_seconds())
    return max(0.0, seconds)


class BBSApiClient:
    """Thin, resilient client for the BBS API."""

    def __init__(
        self,
        settings: Settings,
        budget: RequestBudget,
        *,
        session: requests.Session | None = None,
        rate_limiter: RateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Clock = utc_now,
        rng: random.Random | None = None,
    ) -> None:
        self._base_url = settings.base_url.rstrip("/")
        self._timeout = settings.timeout_seconds
        self._max_retries = settings.max_retries
        self._backoff_base = settings.backoff_base_seconds
        self._max_backoff = settings.max_backoff_seconds
        self.budget = budget
        self._sleep = sleep
        self._clock = clock
        self._rng = rng or random.Random()
        self.rate_limiter = rate_limiter or RateLimiter(settings.requests_per_minute, sleep=sleep)
        self._session = session or requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"Bearer {settings.api_key}",
                "Accept": "application/json",
                "User-Agent": "nba-analytics-ingestion/1.0",
            }
        )
        self.request_count = 0  # HTTP attempts made by this client instance
        self._lock = threading.Lock()
        self.last_rate_limit: dict[str, str] = {}

    def __repr__(self) -> str:
        return f"BBSApiClient(base_url={self._base_url!r})"

    def close(self) -> None:
        self._session.close()

    # ------------------------------------------------------------------ public API

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> ApiResponse:
        """GET ``path`` and return the parsed JSON body, retrying transient failures."""
        attempts = 0

        def _attempt() -> ApiResponse:
            nonlocal attempts
            attempts += 1
            return self._single_attempt(path, params, attempts)

        retrying = Retrying(
            stop=stop_after_attempt(self._max_retries + 1),
            wait=self._compute_wait,
            retry=retry_if_exception_type(RetryableApiError),
            sleep=self._sleep,
            before_sleep=self._log_retry,
            reraise=True,
        )
        try:
            return retrying(_attempt)
        except RetryableApiError as exc:
            raise ApiRetryExhaustedError(
                f"{path} failed after {attempts} attempt(s): {exc}",
                status_code=exc.status_code,
                endpoint=path,
                request_id=exc.request_id,
            ) from exc

    # ------------------------------------------------------------------ internals

    def _compute_wait(self, retry_state: RetryCallState) -> float:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        if isinstance(exc, RetryableApiError) and exc.retry_after is not None:
            return exc.retry_after
        ceiling = min(self._max_backoff, self._backoff_base * (2 ** (retry_state.attempt_number - 1)))
        # "Equal jitter": half deterministic, half random.
        return ceiling / 2 + self._rng.uniform(0, ceiling / 2)

    def _log_retry(self, retry_state: RetryCallState) -> None:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        wait = retry_state.next_action.sleep if retry_state.next_action else None
        log_event(
            logger,
            "api_retry_scheduled",
            logging.WARNING,
            endpoint=getattr(exc, "endpoint", None),
            status_code=getattr(exc, "status_code", None),
            request_id=getattr(exc, "request_id", None),
            retry_attempt=retry_state.attempt_number,
            wait_seconds=round(wait, 3) if wait is not None else None,
            error_class=type(exc).__name__ if exc else None,
            error=str(exc) if exc else None,
        )

    def _wait_for_server_minute_window(self) -> None:
        """If the server said the current minute window is spent, wait for its reset."""
        remaining = self.last_rate_limit.get("x-ratelimit-remaining")
        reset = self.last_rate_limit.get("x-ratelimit-reset")
        if remaining != "0" or not reset:
            return
        try:
            reset_epoch = float(reset)
        except ValueError:
            return
        delay = reset_epoch - self._clock().timestamp()
        if 0 < delay <= self._max_backoff:
            log_event(logger, "api_server_window_wait", logging.INFO, wait_seconds=round(delay, 3))
            self._sleep(delay)

    def _single_attempt(self, path: str, params: Mapping[str, Any] | None, attempt: int) -> ApiResponse:
        self._check_server_daily_quota(path)
        self.budget.reserve()  # raises BudgetExhaustedError (not retried)
        self._wait_for_server_minute_window()
        self.rate_limiter.acquire()
        with self._lock:
            self.request_count += 1

        url = f"{self._base_url}{path}"
        started = time.perf_counter()
        try:
            response = self._session.get(url, params=params, timeout=self._timeout)
        except requests.Timeout as exc:
            self._log_request(path, None, started, None, attempt, error_class="Timeout")
            raise RetryableApiError(f"Timeout calling {path}", endpoint=path) from exc
        except requests.ConnectionError as exc:
            self._log_request(path, None, started, None, attempt, error_class="ConnectionError")
            raise RetryableApiError(f"Connection error calling {path}", endpoint=path) from exc
        except requests.RequestException as exc:
            self._log_request(path, None, started, None, attempt, error_class=type(exc).__name__)
            raise ApiClientError(f"Request to {path} failed: {type(exc).__name__}", endpoint=path) from exc

        duration_ms = (time.perf_counter() - started) * 1000
        request_id = response.headers.get("X-Request-Id")
        self._remember_rate_limit_headers(response.headers)
        self._log_request(path, response.status_code, started, request_id, attempt)
        self._warn_on_deprecation(path, response.headers, request_id)
        return self._handle_response(response, path, request_id, duration_ms, attempt)

    def _handle_response(
        self,
        response: requests.Response,
        path: str,
        request_id: str | None,
        duration_ms: float,
        attempt: int,
    ) -> ApiResponse:
        status = response.status_code
        ctx = {"status_code": status, "endpoint": path, "request_id": request_id}

        if 200 <= status < 300:
            try:
                payload = response.json()
            except ValueError as exc:
                raise ApiResponseError(f"Invalid JSON returned by {path}", **ctx) from exc
            safe_headers = {h: response.headers[h] for h in SAFE_RESPONSE_HEADERS if h in response.headers}
            return ApiResponse(payload, status, path, request_id, duration_ms, attempt, safe_headers)

        detail = _short_body(response)
        if status == 400:
            raise ApiBadRequestError(f"Bad request for {path}: {detail}", **ctx)
        if status == 401:
            raise ApiAuthenticationError("Authentication failed (HTTP 401). Check BBS_API_KEY.", **ctx)
        if status == 403:
            raise ApiForbiddenError(f"Access forbidden (HTTP 403) for {path}: {detail}", **ctx)
        if status == 404:
            raise ApiNotFoundError(f"Resource not found (HTTP 404): {path}", **ctx)
        if status == 429:
            retry_after = parse_retry_after(response.headers.get("Retry-After"), self._clock())
            if _indicates_daily_quota(response):
                raise QuotaExhaustedError(f"Server reports the daily request quota is exhausted ({detail})", **ctx)
            if retry_after is not None and retry_after > self._max_backoff:
                raise QuotaExhaustedError(
                    f"Server requested a {retry_after:.0f}s wait, exceeding "
                    f"BBS_MAX_BACKOFF_SECONDS={self._max_backoff:.0f}; stopping",
                    **ctx,
                )
            raise RetryableApiError(f"Rate limited (HTTP 429) on {path}", retry_after=retry_after, **ctx)
        if status in RETRYABLE_STATUS_CODES:
            retry_after = parse_retry_after(response.headers.get("Retry-After"), self._clock())
            if retry_after is not None and retry_after > self._max_backoff:
                retry_after = self._max_backoff
            raise RetryableApiError(f"HTTP {status} from {path}", retry_after=retry_after, **ctx)
        raise ApiClientError(f"Unexpected HTTP {status} from {path}: {detail}", **ctx)

    def _check_server_daily_quota(self, path: str) -> None:
        for header in DAILY_REMAINING_HEADERS:
            value = self.last_rate_limit.get(header.lower())
            if value is not None and value.strip() == "0":
                raise QuotaExhaustedError(f"Server header {header}=0: daily quota exhausted", endpoint=path)

    def _remember_rate_limit_headers(self, headers: Mapping[str, str]) -> None:
        self.last_rate_limit = {k.lower(): v for k, v in headers.items() if k.lower().startswith("x-ratelimit")}

    def _log_request(
        self,
        path: str,
        status: int | None,
        started: float,
        request_id: str | None,
        attempt: int,
        *,
        error_class: str | None = None,
    ) -> None:
        log_event(
            logger,
            "api_request",
            logging.INFO if status is not None and status < 400 else logging.WARNING,
            endpoint=path,
            status_code=status,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
            request_id=request_id,
            retry_attempt=attempt - 1,
            error_class=error_class,
            ratelimit_remaining=self.last_rate_limit.get("x-ratelimit-remaining"),
        )

    def _warn_on_deprecation(self, path: str, headers: Mapping[str, str], request_id: str | None) -> None:
        deprecation = headers.get("Deprecation")
        sunset = headers.get("Sunset")
        link = headers.get("Link") or ""
        successor = "successor-version" in link.lower()
        if deprecation or sunset or successor:
            log_event(
                logger,
                "api_deprecation_warning",
                logging.WARNING,
                endpoint=path,
                request_id=request_id,
                deprecation=deprecation,
                sunset=sunset,
                link=link or None,
            )


def _short_body(response: requests.Response, limit: int = 300) -> str:
    try:
        text = response.text or ""
    except (UnicodeDecodeError, AttributeError):  # pragma: no cover - defensive
        return "<unreadable body>"
    text = " ".join(text.split())
    return text[:limit]


def _indicates_daily_quota(response: requests.Response) -> bool:
    for header in DAILY_REMAINING_HEADERS:
        if response.headers.get(header, "").strip() == "0":
            return True
    body = _short_body(response, limit=2000).lower()
    return any(marker in body for marker in DAILY_QUOTA_MARKERS)


__all__ = [
    "ApiError",
    "ApiResponse",
    "BBSApiClient",
    "InMemoryRequestBudget",
    "PersistentRequestBudget",
    "RateLimiter",
    "RequestBudget",
    "parse_retry_after",
]
