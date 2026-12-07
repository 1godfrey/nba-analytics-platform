from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest
import requests
import responses
from responses import matchers

from ingestion.src.api_client import (
    BBSApiClient,
    InMemoryRequestBudget,
    PersistentRequestBudget,
    RateLimiter,
    parse_retry_after,
)
from ingestion.src.config import Settings
from ingestion.src.exceptions import (
    ApiAuthenticationError,
    ApiBadRequestError,
    ApiClientError,
    ApiForbiddenError,
    ApiNotFoundError,
    ApiResponseError,
    ApiRetryExhaustedError,
    BudgetExhaustedError,
    QuotaExhaustedError,
)
from ingestion.src.logging_config import ConsoleFormatter, JsonFormatter, Redactor, configure_logging
from ingestion.src.metadata import SQLiteMetadataStore
from ingestion.tests.conftest import BASE_URL, TEST_API_KEY, FakeClock

URL = f"{BASE_URL}/v1/matches"
ClientFactory = Callable[..., BBSApiClient]


def test_authorization_header_and_query_params(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(
        responses.GET,
        URL,
        json={"ok": True},
        headers={"X-Request-Id": "req-1"},
        match=[
            matchers.header_matcher({"Authorization": f"Bearer {TEST_API_KEY}"}),
            matchers.query_param_matcher({"league": "nba", "season": "2026", "limit": "5"}),
        ],
    )
    client = make_client(settings)
    response = client.get_json("/v1/matches", {"league": "nba", "season": "2026", "limit": 5})
    assert response.payload == {"ok": True}
    assert response.status_code == 200
    assert response.request_id == "req-1"
    assert response.attempts == 1
    assert client.request_count == 1


@pytest.mark.parametrize(
    ("status", "exc_type"),
    [
        (400, ApiBadRequestError),
        (401, ApiAuthenticationError),
        (403, ApiForbiddenError),
        (404, ApiNotFoundError),
        (418, ApiClientError),
    ],
)
def test_non_retryable_statuses(
    status: int,
    exc_type: type[Exception],
    settings: Settings,
    make_client: ClientFactory,
    mocked_api: responses.RequestsMock,
    clock: FakeClock,
) -> None:
    mocked_api.add(responses.GET, URL, json={"error": "nope"}, status=status)
    client = make_client(settings)
    with pytest.raises(exc_type) as excinfo:
        client.get_json("/v1/matches")
    assert len(mocked_api.calls) == 1  # never retried
    assert excinfo.value.status_code == status
    assert clock.sleeps == []


def test_429_then_success_honors_retry_after_seconds(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    mocked_api.add(responses.GET, URL, status=429, headers={"Retry-After": "7"}, json={"error": "slow down"})
    mocked_api.add(responses.GET, URL, json={"ok": 1})
    client = make_client(settings)
    response = client.get_json("/v1/matches")
    assert response.payload == {"ok": 1}
    assert response.attempts == 2
    assert 7 in clock.sleeps
    assert client.request_count == 2


def test_retry_after_as_http_date(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    retry_at = clock.now + timedelta(seconds=30)
    mocked_api.add(responses.GET, URL, status=429, headers={"Retry-After": format_datetime(retry_at, usegmt=True)})
    mocked_api.add(responses.GET, URL, json={"ok": 1})
    client = make_client(settings)
    client.get_json("/v1/matches")
    assert any(29 <= s <= 30 for s in clock.sleeps)


def test_parse_retry_after_variants() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    assert parse_retry_after("12", now) == 12
    assert parse_retry_after(None) is None
    assert parse_retry_after("   ") is None
    assert parse_retry_after("not a date") is None
    assert parse_retry_after("Sun, 06 Dec 2026 12:00:10 GMT", now) == 10
    assert parse_retry_after("Sun, 06 Dec 2026 11:00:00 GMT", now) == 0  # in the past
    assert parse_retry_after("-5") == 0


def test_daily_quota_exhaustion_429_stops_without_retry(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(responses.GET, URL, status=429, json={"error": "Daily request quota exceeded"})
    client = make_client(settings)
    with pytest.raises(QuotaExhaustedError):
        client.get_json("/v1/matches")
    assert len(mocked_api.calls) == 1


def test_429_with_excessive_retry_after_treated_as_quota(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(responses.GET, URL, status=429, headers={"Retry-After": "7200"}, json={"error": "rate"})
    client = make_client(settings)
    with pytest.raises(QuotaExhaustedError, match="exceeding"):
        client.get_json("/v1/matches")
    assert len(mocked_api.calls) == 1


def test_server_daily_remaining_header_zero_blocks_next_request(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(responses.GET, URL, json={"ok": 1}, headers={"X-RateLimit-Remaining-Day": "0"})
    client = make_client(settings)
    client.get_json("/v1/matches")
    with pytest.raises(QuotaExhaustedError):
        client.get_json("/v1/matches")
    assert len(mocked_api.calls) == 1


@pytest.mark.parametrize("status", [408, 500, 502, 503, 504])
def test_transient_status_then_success(
    status: int, settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    mocked_api.add(responses.GET, URL, status=status)
    mocked_api.add(responses.GET, URL, json={"ok": 1})
    client = make_client(settings)
    assert client.get_json("/v1/matches").payload == {"ok": 1}
    assert len(clock.sleeps) == 1
    assert 0.5 <= clock.sleeps[0] <= 1.0  # equal-jitter backoff for attempt 1 with base 1s


def test_503_retry_after_capped_by_max_backoff(
    tmp_path, make_client: ClientFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    from ingestion.tests.conftest import make_settings

    settings = make_settings(tmp_path, max_backoff_seconds=10.0)
    mocked_api.add(responses.GET, URL, status=503, headers={"Retry-After": "600"})
    mocked_api.add(responses.GET, URL, json={"ok": 1})
    make_client(settings).get_json("/v1/matches")
    assert 10.0 in clock.sleeps


def test_timeout_then_success(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(responses.GET, URL, body=requests.Timeout("read timed out"))
    mocked_api.add(responses.GET, URL, json={"ok": 1})
    assert make_client(settings).get_json("/v1/matches").attempts == 2


def test_connection_error_then_success(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(responses.GET, URL, body=requests.ConnectionError("connection refused"))
    mocked_api.add(responses.GET, URL, json={"ok": 1})
    assert make_client(settings).get_json("/v1/matches").payload == {"ok": 1}


def test_other_request_exception_not_retried(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(responses.GET, URL, body=requests.exceptions.InvalidURL("bad"))
    with pytest.raises(ApiClientError):
        make_client(settings).get_json("/v1/matches")
    assert len(mocked_api.calls) == 1


def test_retry_exhaustion(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    for _ in range(4):
        mocked_api.add(responses.GET, URL, status=500)
    client = make_client(settings)
    with pytest.raises(ApiRetryExhaustedError) as excinfo:
        client.get_json("/v1/matches")
    assert len(mocked_api.calls) == 4  # initial + 3 retries
    assert excinfo.value.status_code == 500
    assert len(clock.sleeps) == 3
    assert clock.sleeps[0] < clock.sleeps[2]  # exponential growth


def test_invalid_json_is_source_response_error(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(responses.GET, URL, body="<html>oops</html>", status=200, content_type="text/html")
    with pytest.raises(ApiResponseError, match="Invalid JSON"):
        make_client(settings).get_json("/v1/matches")
    assert len(mocked_api.calls) == 1


def test_minute_rate_limiter_blocks_when_window_full() -> None:
    clock = FakeClock()
    limiter = RateLimiter(3, 60.0, monotonic=clock.monotonic, sleep=clock.sleep)
    for _ in range(3):
        assert limiter.acquire() == 0
    waited = limiter.acquire()
    assert waited == pytest.approx(60.0)
    assert clock.sleeps == [pytest.approx(60.0)]


def test_rate_limiter_rejects_invalid_limit() -> None:
    with pytest.raises(ValueError):
        RateLimiter(0)


def test_client_rate_limits_every_attempt_including_retries(
    tmp_path, make_client: ClientFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    from ingestion.tests.conftest import make_settings

    settings = make_settings(tmp_path, requests_per_minute=2, backoff_base_seconds=0.0)
    mocked_api.add(responses.GET, URL, status=500)
    mocked_api.add(responses.GET, URL, status=500)
    mocked_api.add(responses.GET, URL, json={"ok": 1})
    client = make_client(settings)
    client.get_json("/v1/matches")
    # Third attempt had to wait for the 60s window because the first two used it up.
    assert client.rate_limiter.total_wait_seconds == pytest.approx(60.0, abs=0.01)


def test_retries_count_toward_budget(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(responses.GET, URL, status=503)
    mocked_api.add(responses.GET, URL, json={"ok": 1})
    budget = InMemoryRequestBudget(10)
    make_client(settings, budget).get_json("/v1/matches")
    assert budget.used == 2


def test_budget_exhaustion_stops_retries(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock
) -> None:
    mocked_api.add(responses.GET, URL, status=503)
    mocked_api.add(responses.GET, URL, json={"ok": 1})
    budget = InMemoryRequestBudget(1)
    with pytest.raises(BudgetExhaustedError):
        make_client(settings, budget).get_json("/v1/matches")
    assert len(mocked_api.calls) == 1
    assert budget.remaining() == 0


def test_persistent_daily_budget_across_clients(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock, clock: FakeClock, tmp_path
) -> None:
    store = SQLiteMetadataStore(tmp_path / "budget.db")
    store.initialize()
    mocked_api.add(responses.GET, URL, json={"ok": 1})
    for _ in range(2):  # two "executions" sharing the same database
        client = make_client(settings, PersistentRequestBudget(store, 3, clock))
        client.get_json("/v1/matches")
    budget = PersistentRequestBudget(SQLiteMetadataStore(tmp_path / "budget.db"), 3, clock)
    assert budget.remaining() == 1
    make_client(settings, budget).get_json("/v1/matches")
    with pytest.raises(BudgetExhaustedError):
        make_client(settings, budget).get_json("/v1/matches")
    # A new UTC day resets the counter.
    clock.advance(24 * 3600)
    assert budget.remaining() == 3


def test_server_minute_window_wait(
    settings: Settings, make_client: ClientFactory, mocked_api: responses.RequestsMock, clock: FakeClock
) -> None:
    reset = int(clock.now.timestamp()) + 5
    mocked_api.add(
        responses.GET, URL, json={"ok": 1}, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)}
    )
    client = make_client(settings)
    client.get_json("/v1/matches")
    client.get_json("/v1/matches")
    assert any(4 <= s <= 5 for s in clock.sleeps)


def test_deprecation_header_logged(
    settings: Settings,
    make_client: ClientFactory,
    mocked_api: responses.RequestsMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mocked_api.add(
        responses.GET,
        f"{BASE_URL}/v1/nba/games",
        json={"data": []},
        headers={
            "Deprecation": "true",
            "Sunset": "Thu, 01 Apr 2027 00:00:00 GMT",
            "Link": '</v1/matches?league=nba>; rel="successor-version"',
        },
    )
    with caplog.at_level(logging.WARNING, logger="ingestion"):
        make_client(settings).get_json("/v1/nba/games")
    events = [getattr(r, "event", None) for r in caplog.records]
    assert "api_deprecation_warning" in events


def test_api_key_never_logged(
    settings: Settings,
    make_client: ClientFactory,
    mocked_api: responses.RequestsMock,
    caplog: pytest.LogCaptureFixture,
    tmp_path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("DEBUG", tmp_path / "logs", secrets=[TEST_API_KEY])
    mocked_api.add(responses.GET, URL, status=500)
    mocked_api.add(responses.GET, URL, status=401, json={"error": f"bad key {TEST_API_KEY}"})
    client = make_client(settings)
    with caplog.at_level(logging.DEBUG, logger="ingestion"), pytest.raises(ApiAuthenticationError) as excinfo:
        client.get_json("/v1/matches")
    assert TEST_API_KEY not in str(excinfo.value)
    assert TEST_API_KEY not in repr(client)
    assert TEST_API_KEY not in caplog.text
    log_text = (tmp_path / "logs" / "ingestion.log").read_text(encoding="utf-8")
    assert "api_request" in log_text
    assert TEST_API_KEY not in log_text
    assert TEST_API_KEY not in capsys.readouterr().err


def test_redactor_and_formatters_scrub_secrets() -> None:
    redactor = Redactor([TEST_API_KEY])
    assert TEST_API_KEY not in redactor(f"key={TEST_API_KEY}")
    assert "abc.def" not in redactor("Authorization: Bearer abc.def")
    record = logging.LogRecord("ingestion", logging.INFO, __file__, 1, f"leak {TEST_API_KEY}", None, None)
    record.event = "test_event"
    record.fields = {"header": f"Bearer {TEST_API_KEY}"}
    assert TEST_API_KEY not in JsonFormatter(redactor).format(record)
    assert TEST_API_KEY not in ConsoleFormatter(redactor).format(record)
