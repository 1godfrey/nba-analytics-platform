"""Shared pytest fixtures. Unit tests never touch the network, real credentials or AWS."""

from __future__ import annotations

import copy
import json
import random
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import responses
from responses import matchers

from ingestion.src.api_client import BBSApiClient, InMemoryRequestBudget, PersistentRequestBudget, RateLimiter
from ingestion.src.config import Settings
from ingestion.src.logging_config import shutdown_logging
from ingestion.src.main import IngestionRunner
from ingestion.src.metadata import SQLiteMetadataStore
from ingestion.src.models import SourceMatch
from ingestion.src.storage import LocalStorage

FIXTURES_DIR = Path(__file__).parent / "fixtures"
BASE_URL = "https://api.test.invalid"
TEST_API_KEY = "test-key-NOT-REAL-0123456789abcdef"
GAME_1 = "00000000-0000-4000-8000-000000000001"
GAME_2 = "00000000-0000-4000-8000-000000000002"
GAME_3 = "00000000-0000-4000-8000-000000000003"
GAME_4 = "00000000-0000-4000-8000-000000000004"
GAME_5 = "00000000-0000-4000-8000-000000000005"
ALL_GAMES = [GAME_1, GAME_2, GAME_3, GAME_4, GAME_5]
MATCHES_URL = f"{BASE_URL}/v1/matches"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def box_url(game_id: str) -> str:
    return f"{BASE_URL}/v1/nba/games/{game_id}/box"


def all_match_records() -> list[dict[str, Any]]:
    return load_fixture("matches_page_1.json")["data"] + load_fixture("matches_page_2.json")["data"]


def match_record(game_id: str) -> dict[str, Any]:
    return copy.deepcopy(next(r for r in all_match_records() if r["id"] == game_id))


def source_match(game_id: str = GAME_1, **overrides: Any) -> SourceMatch:
    record = match_record(game_id)
    record.update(overrides)
    return SourceMatch.model_validate(record)


class FakeClock:
    """Controllable wall clock + monotonic clock + sleep that advances time instantly."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 12, 6, 11, 0, tzinfo=UTC)  # 05:00 America/Chicago
        self.mono = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.advance(seconds)

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.now += timedelta(seconds=seconds)


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    settings = Settings(
        api_key=TEST_API_KEY,
        base_url=BASE_URL,
        requests_per_minute=60,
        daily_request_limit=1000,
        daily_request_budget=900,
        timeout_seconds=5.0,
        max_retries=3,
        page_size=3,
        backoff_base_seconds=1.0,
        max_backoff_seconds=120.0,
        include_sport_param=True,
        season=2026,
        lookback_days=7,
        app_env="test",
        log_level="DEBUG",
        timezone_name="America/Chicago",
        storage_mode="local",
        project_root=tmp_path,
        raw_dir=tmp_path / "data" / "raw",
        normalized_dir=tmp_path / "data" / "normalized",
        quarantine_dir=tmp_path / "data" / "quarantine",
        metadata_db_path=tmp_path / "data" / "metadata" / "ingestion.db",
        log_dir=tmp_path / "logs",
        retry_base_minutes=60.0,
        retry_max_hours=20.0,
        run_lock_stale_minutes=120.0,
    )
    return replace(settings, **overrides)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def mocked_api() -> Iterator[responses.RequestsMock]:
    with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        yield rsps


@pytest.fixture
def make_client(clock: FakeClock) -> Callable[..., BBSApiClient]:
    def factory(settings: Settings, budget: Any = None, **kwargs: Any) -> BBSApiClient:
        return BBSApiClient(
            settings,
            budget or InMemoryRequestBudget(settings.daily_request_budget),
            rate_limiter=RateLimiter(settings.requests_per_minute, monotonic=clock.monotonic, sleep=clock.sleep),
            sleep=clock.sleep,
            clock=clock,
            rng=random.Random(42),
            **kwargs,
        )

    return factory


@pytest.fixture
def store(tmp_path: Path) -> SQLiteMetadataStore:
    db = SQLiteMetadataStore(tmp_path / "data" / "metadata" / "ingestion.db")
    db.initialize()
    return db


@pytest.fixture
def local_storage(tmp_path: Path) -> LocalStorage:
    return LocalStorage(
        tmp_path / "data" / "raw", tmp_path / "data" / "normalized", tmp_path / "data" / "quarantine", tmp_path
    )


@pytest.fixture
def make_runner(clock: FakeClock, make_client: Callable[..., BBSApiClient]) -> Callable[..., IngestionRunner]:
    def factory(settings: Settings) -> IngestionRunner:
        metadata = SQLiteMetadataStore(settings.metadata_db_path)
        metadata.initialize()
        budget = PersistentRequestBudget(metadata, settings.daily_request_budget, clock)
        client = make_client(settings, budget)
        storage = LocalStorage(
            settings.raw_dir, settings.normalized_dir, settings.quarantine_dir, settings.project_root
        )
        return IngestionRunner(settings, client=client, storage=storage, metadata=metadata, clock=clock)

    return factory


def register_matches(rsps: responses.RequestsMock, pages: list[dict[str, Any]] | None = None) -> None:
    """Register discovery pages keyed by offset (default: the two fixture pages)."""
    pages = pages if pages is not None else [load_fixture("matches_page_1.json"), load_fixture("matches_page_2.json")]
    for page in pages:
        rsps.add(
            responses.GET,
            MATCHES_URL,
            json=page,
            match=[matchers.query_param_matcher({"offset": str(page["pagination"]["offset"])}, strict_match=False)],
        )


def register_box(rsps: responses.RequestsMock, game_id: str, fixture: str | dict[str, Any], status: int = 200) -> None:
    body = load_fixture(fixture) if isinstance(fixture, str) else fixture
    rsps.add(responses.GET, box_url(game_id), json=body, status=status)


@pytest.fixture(autouse=True)
def _reset_logging() -> Iterator[None]:
    yield
    shutdown_logging()
