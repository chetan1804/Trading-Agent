import json
import os
from datetime import datetime, timedelta

import pandas as pd
import pytest
from app.config import Settings
from app.main import create_app
from app.services.market_data_refresh import (
    LOCK_KEY,
    STATE_KEY,
    VERSIONS_KEY,
    due_session,
    refresh_watchlist,
    reload_changed_symbols,
    watchlist_report,
)
from app.worker import run_market_data_refresh
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.datastructures import State
from trading.data.providers.base import MarketDataNotFoundError
from trading.market.symbols import InvalidSymbolError, parse_watchlist

# Tuesday 2026-12-22, 17:00 IST: that day's session has settled.
AFTER_SETTLE = datetime.fromisoformat("2026-12-22T17:00:00+05:30")
CLOSED_DATABASE = "postgresql+asyncpg://unused:unused@127.0.0.1:9/unused"


class FakeRedis:
    """The few Redis commands the refresh uses, in memory."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, nx: bool = False, ex: int | None = None):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.hashes.setdefault(key, {}).update(mapping)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def aclose(self) -> None:
        pass


class BrokenRedis(FakeRedis):
    async def get(self, key: str) -> str | None:
        raise RedisConnectionError("Redis is down")


def _bars(*days: str, close: float = 100.0) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "timestamp": pd.Timestamp(f"{day}T03:45:00Z"),
                "open": close + index,
                "high": close + index + 1,
                "low": close + index - 1,
                "close": close + index,
                "volume": 1000,
            }
            for index, day in enumerate(days)
        ]
    )


class FakeProvider:
    data_source = "yahoo"

    def __init__(self, responses: dict[str, object]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def get_historical_data(self, symbol, start=None, end=None):
        self.calls.append(symbol)
        response = self.responses[symbol]
        if isinstance(response, Exception):
            raise response
        return response

    def close(self) -> None:
        pass


def _session_factory(url: str):
    return async_sessionmaker(create_async_engine(url), expire_on_commit=False)


async def _refresh(redis, provider, symbols, now=AFTER_SETTLE, url=CLOSED_DATABASE):
    return await refresh_watchlist(
        symbols=symbols,
        session_factory=_session_factory(url),
        provider_factory=lambda: provider,
        redis=redis,
        now=now,
    )


def test_watchlist_is_normalized_and_needs_exchange_symbols() -> None:
    assert parse_watchlist(" reliance.ns, TCS.BO,,RELIANCE.NS ") == ["RELIANCE.NS", "TCS.BO"]
    assert parse_watchlist("") == []
    with pytest.raises(InvalidSymbolError, match="exchange suffix"):
        parse_watchlist("DEMO")
    with pytest.raises(InvalidSymbolError, match="unknown exchange suffix"):
        parse_watchlist("TCS.XX")
    with pytest.raises(InvalidSymbolError, match="at most 100"):
        parse_watchlist(",".join(f"S{index}.NS" for index in range(101)))


def test_settings_reject_a_bad_watchlist() -> None:
    assert Settings(market_data_watchlist="tcs.ns").watchlist == ["TCS.NS"]
    with pytest.raises(ValidationError, match="MARKET_DATA_WATCHLIST"):
        Settings(market_data_watchlist="TCS")


def test_a_session_is_due_an_hour_after_the_close() -> None:
    assert due_session(datetime.fromisoformat("2026-12-22T16:29:00+05:30")).isoformat() == (
        "2026-12-21"
    )
    assert due_session(datetime.fromisoformat("2026-12-22T16:30:00+05:30")).isoformat() == (
        "2026-12-22"
    )
    # Christmas is a holiday: the latest session stays 24 December.
    assert due_session(datetime.fromisoformat("2026-12-25T18:00:00+05:30")).isoformat() == (
        "2026-12-24"
    )


async def test_nothing_happens_without_a_watchlist_or_a_due_session() -> None:
    redis = FakeRedis()
    provider = FakeProvider({})
    redis.values[STATE_KEY] = json.dumps({"session": "2026-12-22"})

    assert await _refresh(redis, provider, []) is None
    assert await _refresh(redis, provider, ["TCS.NS"]) is None
    assert provider.calls == []


async def test_a_refresh_that_syncs_nothing_waits_before_retrying() -> None:
    redis = FakeRedis()
    redis.values[STATE_KEY] = json.dumps({"session": "2026-12-21"})
    provider = FakeProvider({"NOPE.NS": MarketDataNotFoundError("no data for NOPE.NS")})

    state = await _refresh(redis, provider, ["NOPE.NS"])
    too_soon = await _refresh(redis, provider, ["NOPE.NS"], AFTER_SETTLE + timedelta(minutes=14))
    retried = await _refresh(redis, provider, ["NOPE.NS"], AFTER_SETTLE + timedelta(minutes=15))

    assert state["succeeded"] is False
    assert state["session"] == "2026-12-21"
    assert state["attempted_session"] == "2026-12-22"
    assert state["error"] == "NOPE.NS: no data for NOPE.NS"
    assert state["symbols"][0]["status"] == "not_found"
    assert too_soon is None
    assert retried is not None
    assert provider.calls == ["NOPE.NS", "NOPE.NS"]
    assert LOCK_KEY not in redis.values


async def test_another_worker_holding_the_lock_skips_the_refresh() -> None:
    redis = FakeRedis()
    redis.values[LOCK_KEY] = "other worker"
    provider = FakeProvider({"TCS.NS": _bars("2026-12-22")})

    assert await _refresh(redis, provider, ["TCS.NS"]) is None
    assert provider.calls == []
    assert redis.values[LOCK_KEY] == "other worker"


async def test_unavailable_storage_fails_the_refresh_and_releases_the_lock() -> None:
    redis = FakeRedis()
    provider = FakeProvider({"TCS.NS": _bars("2026-12-22")})

    state = await _refresh(redis, provider, ["TCS.NS"])

    assert state["succeeded"] is False
    assert state["error"] == "market data storage is unavailable"
    assert state["session"] is None
    assert state["retry_at"] == (AFTER_SETTLE + timedelta(minutes=15)).isoformat()
    assert LOCK_KEY not in redis.values
    assert VERSIONS_KEY not in redis.hashes


async def test_worker_loop_survives_redis_outages() -> None:
    redis = BrokenRedis()
    provider = FakeProvider({"TCS.NS": _bars("2026-12-22")})

    await run_market_data_refresh(
        watchlist=["TCS.NS"],
        session_factory=_session_factory(CLOSED_DATABASE),
        redis=redis,
        provider_factory=lambda: provider,
        clock=lambda: AFTER_SETTLE,
        interval_seconds=0,
        max_checks=2,
    )

    assert provider.calls == []


async def test_watchlist_report_is_disabled_without_a_watchlist() -> None:
    report, alerts = await watchlist_report(State(), [], FakeRedis(), AFTER_SETTLE)

    assert report["status"] == "disabled"
    assert alerts == []


async def test_watchlist_report_alerts_on_stale_missing_and_failed_symbols() -> None:
    state = State()
    state.market_data_store = {
        "TCS.NS": [{"timestamp": "2026-12-22T03:45:00+00:00", "close": 1.0, "source": "yahoo"}],
        "INFY.NS": [{"timestamp": "2026-12-18T03:45:00+00:00", "close": 1.0, "source": "yahoo"}],
    }
    redis = FakeRedis()
    redis.values[STATE_KEY] = json.dumps(
        {
            "session": "2026-12-22",
            "attempted_session": "2026-12-22",
            "attempted_at": AFTER_SETTLE.isoformat(),
            "succeeded": True,
            "error": None,
            "symbols": [
                {"symbol": "TCS.NS", "status": "synced", "error": None},
                {"symbol": "INFY.NS", "status": "unavailable", "error": "Yahoo kept failing"},
            ],
        }
    )

    report, alerts = await watchlist_report(
        state, ["TCS.NS", "INFY.NS", "WIPRO.NS"], redis, AFTER_SETTLE
    )

    assert report["status"] == "warning"
    assert report["due_session"] == "2026-12-22"
    assert report["last_refresh"]["session"] == "2026-12-22"
    by_symbol = {item["symbol"]: item for item in report["symbols"]}
    assert by_symbol["TCS.NS"]["stale"] is False
    assert by_symbol["INFY.NS"]["sessions_behind"] == 2
    assert by_symbol["WIPRO.NS"] == {
        "symbol": "WIPRO.NS",
        "stored": False,
        "last_bar_date": None,
        "sessions_behind": None,
        "stale": True,
        "refresh_status": None,
        "refresh_error": None,
    }
    assert alerts == [
        "Market data for INFY.NS is 2 sessions behind (last bar 2026-12-18).",
        "The last refresh of INFY.NS failed: Yahoo kept failing",
        "No stored market data for watchlist symbol WIPRO.NS.",
    ]


async def test_watchlist_report_says_when_redis_is_unreachable() -> None:
    state = State()
    state.market_data_store = {
        "TCS.NS": [{"timestamp": "2026-12-22T03:45:00+00:00", "close": 1.0, "source": "yahoo"}]
    }

    report, alerts = await watchlist_report(state, ["TCS.NS"], BrokenRedis(), AFTER_SETTLE)

    assert report["last_refresh"] is None
    assert alerts == ["The watchlist refresh state is unavailable (Redis unreachable)."]


def test_monitoring_overview_includes_watchlist_alerts() -> None:
    app = create_app(Settings(app_env="test", market_data_watchlist="TCS.NS"))
    app.state.clock = lambda: AFTER_SETTLE
    with TestClient(app) as client:
        app.state.redis_client = FakeRedis()
        payload = client.get("/api/monitoring/overview").json()

    assert payload["market_data"]["status"] == "warning"
    assert payload["market_data"]["watchlist"] == ["TCS.NS"]
    assert "No stored market data for watchlist symbol TCS.NS." in payload["alerts"]


@pytest.mark.db
async def test_refresh_stores_the_watchlist_once_per_session() -> None:
    url = os.environ["DATABASE_URL"]
    redis = FakeRedis()
    provider = FakeProvider(
        {
            "TCS.NS": _bars("2026-12-21", "2026-12-22"),
            "NOPE.NS": MarketDataNotFoundError("no data for NOPE.NS"),
        }
    )

    state = await _refresh(redis, provider, ["TCS.NS", "NOPE.NS"], url=url)
    again = await _refresh(redis, provider, ["TCS.NS", "NOPE.NS"], url=url)

    assert state["succeeded"] is True
    assert state["session"] == "2026-12-22"
    assert state["error"] is None
    assert [item["status"] for item in state["symbols"]] == ["synced", "not_found"]
    assert redis.hashes[VERSIONS_KEY] == {"TCS.NS": AFTER_SETTLE.isoformat()}
    assert again is None
    assert provider.calls == ["TCS.NS", "NOPE.NS"]


@pytest.mark.db
async def test_api_reloads_only_symbols_changed_elsewhere() -> None:
    url = os.environ["DATABASE_URL"]
    redis = FakeRedis()
    provider = FakeProvider({"TCS.NS": _bars("2026-12-21", "2026-12-22")})
    await _refresh(redis, provider, ["TCS.NS"], url=url)
    state = State()
    state.market_data_store = {"INFY.NS": [{"close": 1.0}]}
    state.market_data_versions = {}
    session_factory = _session_factory(url)

    first = await reload_changed_symbols(state, redis, session_factory)
    second = await reload_changed_symbols(state, redis, session_factory)
    provider.responses["TCS.NS"] = _bars("2026-12-21", "2026-12-22", "2026-12-23", close=90.0)
    await _refresh(redis, provider, ["TCS.NS"], AFTER_SETTLE + timedelta(days=1), url=url)
    third = await reload_changed_symbols(state, redis, session_factory)

    assert first == ["TCS.NS"]
    assert second == []
    assert third == ["TCS.NS"]
    assert [bar["close"] for bar in state.market_data_store["TCS.NS"]] == [90.0, 91.0, 92.0]
    assert state.market_data_store["INFY.NS"] == [{"close": 1.0}]


@pytest.mark.db
def test_api_sync_and_ingest_record_changes_for_other_processes() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    app.state.market_data_provider_factory = lambda: FakeProvider({"TCS.NS": _bars("2026-12-22")})
    app.state.clock = lambda: AFTER_SETTLE
    with TestClient(app) as client:
        redis = FakeRedis()
        app.state.redis_client = redis
        client.post("/api/market-data/sync", json={"symbols": ["TCS.NS"]})
        client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "DEMO",
                "bars": [
                    {
                        "timestamp": "2026-12-22T03:45:00Z",
                        "open": 1,
                        "high": 1,
                        "low": 1,
                        "close": 1,
                        "volume": 1,
                    }
                ],
            },
        )

    stamp = AFTER_SETTLE.isoformat()
    assert redis.hashes[VERSIONS_KEY] == {"TCS.NS": stamp, "DEMO": stamp}
    assert app.state.market_data_versions == {"TCS.NS": stamp, "DEMO": stamp}


async def test_api_poller_keeps_checking_after_errors(monkeypatch) -> None:
    import asyncio

    from app import main

    calls: list[int] = []

    async def reload(state, redis, session_factory):
        calls.append(len(calls))
        if len(calls) == 1:
            raise RedisConnectionError("Redis is down")
        if len(calls) == 2:
            raise KeyError("unexpected")
        return ["TCS.NS"]

    monkeypatch.setattr(main, "reload_changed_symbols", reload)
    monkeypatch.setattr(main, "MARKET_DATA_POLL_SECONDS", 0)
    app = create_app(Settings(app_env="test"))
    app.state.redis_client = FakeRedis()
    app.state.database_session_factory = None
    poller = asyncio.create_task(main._poll_market_data_versions(app))

    async def three_calls() -> None:
        while len(calls) < 3:
            await asyncio.sleep(0.01)

    try:
        await asyncio.wait_for(three_calls(), timeout=5)
    finally:
        poller.cancel()

    assert calls[:3] == [0, 1, 2]
