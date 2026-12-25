import asyncio
import json
import os
from datetime import UTC, datetime

import pandas as pd
import pytest
from app.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from trading.data.providers.base import MarketDataNotFoundError, MarketDataUnavailableError
from trading.jobs.store import RedisJobStore


def _bars(*days: str, close: float = 100.0) -> pd.DataFrame:
    """Made-up daily bars stamped at 09:15 IST (03:45 UTC), like the Yahoo provider."""
    rows = []
    for offset, day in enumerate(days):
        price = close + offset
        rows.append(
            {
                "timestamp": pd.Timestamp(f"{day}T03:45:00Z"),
                "open": price,
                "high": price + 1,
                "low": price - 1,
                "close": price,
                "volume": 1000 + offset,
            }
        )
    return pd.DataFrame(rows)


class FakeProvider:
    data_source = "yahoo"

    def __init__(self, responses: dict[str, object]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, datetime | None, datetime | None]] = []
        self.closed = False

    def get_historical_data(self, symbol, start=None, end=None):
        self.calls.append((symbol, start, end))
        response = self.responses[symbol]
        if isinstance(response, Exception):
            raise response
        return response

    def close(self) -> None:
        self.closed = True


def _client(provider: FakeProvider) -> TestClient:
    app = create_app(Settings(enable_trading=False))
    app.state.market_data_provider_factory = lambda: provider
    return TestClient(app)


def _sync(client: TestClient, body: dict[str, object]) -> dict[str, object]:
    response = client.post("/api/market-data/sync", json=body)
    assert response.status_code == 202, response.text
    started = response.json()
    assert started["status"] == "queued"
    job = client.get(f"/api/jobs/{started['job_id']}")
    assert job.status_code == 200
    return job.json()


def _stored_rows(symbol: str) -> list[tuple[str, float, str]]:
    async def query() -> list[tuple[str, float, str]]:
        engine = create_async_engine(os.environ["DATABASE_URL"])
        try:
            async with engine.connect() as connection:
                result = await connection.execute(
                    text(
                        "SELECT timestamp, close, source FROM market_data "
                        "WHERE symbol = :symbol ORDER BY timestamp"
                    ),
                    {"symbol": symbol},
                )
                return [
                    (row.timestamp.astimezone(UTC).isoformat(), row.close, row.source)
                    for row in result
                ]
        finally:
            await engine.dispose()

    return asyncio.run(query())


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"symbols": ["DEMO"]}, "exchange symbols"),
        ({"symbols": []}, "at least 1"),
        ({"symbols": [f"S{index}.NS" for index in range(26)]}, "at most 25"),
        (
            {"symbols": ["RELIANCE.NS"], "start": "2026-12-10", "end": "2026-12-01"},
            "start must not be after end",
        ),
        ({"symbols": ["RELIANCE.XX"]}, "symbol"),
    ],
)
def test_sync_rejects_bad_requests(body: dict[str, object], message: str) -> None:
    provider = FakeProvider({})
    with _client(provider) as client:
        response = client.post("/api/market-data/sync", json=body)
    assert response.status_code == 422
    assert message in json.dumps(response.json()["detail"])
    assert provider.calls == []


def test_sync_reports_unavailable_storage_without_database() -> None:
    # Tests point DATABASE_URL at a closed port, so storing the bars fails.
    provider = FakeProvider({"RELIANCE.NS": _bars("2026-12-21")})
    with _client(provider) as client:
        job = _sync(client, {"symbols": ["RELIANCE.NS"]})
    assert job["status"] == "failed"
    assert job["error"] == "market data storage is unavailable"
    assert provider.closed


def test_sync_payload_is_recorded_without_queueing_for_the_worker() -> None:
    class FakeRedis:
        def __init__(self) -> None:
            self.values: dict[str, str] = {}
            self.pushed: list[str] = []

        async def set(self, key: str, value: str, ex: int) -> None:
            self.values[key] = value

        async def get(self, key: str) -> str | None:
            return self.values.get(key)

        async def rpush(self, key: str, value: str) -> None:
            self.pushed.append(value)

    redis = FakeRedis()
    store = RedisJobStore(redis)  # type: ignore[arg-type]
    asyncio.run(store.create("job-1", {"type": "market_data_sync"}))

    assert redis.pushed == []
    assert asyncio.run(store.get("job-1")) == {
        "id": "job-1",
        "status": "queued",
        "payload": {"type": "market_data_sync"},
    }


@pytest.mark.db
def test_sync_stores_provider_bars_and_serves_them() -> None:
    provider = FakeProvider({"RELIANCE.NS": _bars("2026-12-21", "2026-12-22", "2026-12-23")})
    with _client(provider) as client:
        job = _sync(client, {"symbols": ["reliance.ns"]})
        history = client.get("/api/market-data/history", params={"symbol": "RELIANCE.NS"})

    assert job["status"] == "succeeded"
    assert job["payload"]["symbols"] == ["RELIANCE.NS"]
    assert job["result"] == {
        "source": "yahoo",
        "synced": 1,
        "failed": 0,
        "symbols": [
            {
                "symbol": "RELIANCE.NS",
                "status": "synced",
                "source": "yahoo",
                "stored": 3,
                "previously_stored": 0,
                "first_date": "2026-12-21",
                "last_date": "2026-12-23",
                "error": None,
            }
        ],
    }
    assert provider.calls == [("RELIANCE.NS", None, None)]
    assert provider.closed
    assert _stored_rows("RELIANCE.NS") == [
        ("2026-12-21T03:45:00+00:00", 100.0, "yahoo"),
        ("2026-12-22T03:45:00+00:00", 101.0, "yahoo"),
        ("2026-12-23T03:45:00+00:00", 102.0, "yahoo"),
    ]
    assert history.json()["data_source"] == "yahoo"
    assert history.json()["data"][-1]["source"] == "yahoo"
    assert [bar["close"] for bar in history.json()["data"]] == [100.0, 101.0, 102.0]


@pytest.mark.db
def test_resync_replaces_bars_in_the_fetched_window_only() -> None:
    provider = FakeProvider({"RELIANCE.NS": _bars("2026-12-21", "2026-12-22")})
    with _client(provider) as client:
        ingested = client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "RELIANCE.NS",
                "bars": [
                    # Outside the window: kept.
                    {
                        "timestamp": "2026-12-18T03:45:00Z",
                        "open": 90,
                        "high": 91,
                        "low": 89,
                        "close": 90,
                        "volume": 5,
                    },
                    # Inside the window at another time of day: replaced.
                    {
                        "timestamp": "2026-12-21T18:00:00Z",
                        "open": 95,
                        "high": 96,
                        "low": 94,
                        "close": 95,
                        "volume": 5,
                    },
                ],
            },
        )
        assert ingested.status_code == 200
        first = _sync(client, {"symbols": ["RELIANCE.NS"]})

        # A dividend re-adjusts history: the next sync must overwrite stored prices.
        provider.responses["RELIANCE.NS"] = _bars("2026-12-21", "2026-12-22", close=98.0)
        second = _sync(client, {"symbols": ["RELIANCE.NS"]})
        stored = client.get("/api/market-data/stored", params={"symbol": "RELIANCE.NS"})

    assert first["result"]["symbols"][0]["previously_stored"] == 1
    assert second["result"]["symbols"][0]["previously_stored"] == 2
    assert _stored_rows("RELIANCE.NS") == [
        ("2026-12-18T03:45:00+00:00", 90.0, "ingest"),
        ("2026-12-21T03:45:00+00:00", 98.0, "yahoo"),
        ("2026-12-22T03:45:00+00:00", 99.0, "yahoo"),
    ]
    assert [bar["close"] for bar in stored.json()["data"]] == [90.0, 98.0, 99.0]


@pytest.mark.db
def test_ingest_over_a_synced_bar_records_the_new_source() -> None:
    provider = FakeProvider({"INFY.NS": _bars("2026-12-21")})
    with _client(provider) as client:
        _sync(client, {"symbols": ["INFY.NS"]})
        response = client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "INFY.NS",
                "bars": [
                    {
                        "timestamp": "2026-12-21T03:45:00Z",
                        "open": 70,
                        "high": 71,
                        "low": 69,
                        "close": 70,
                        "volume": 1,
                    }
                ],
            },
        )
        assert response.status_code == 200

    assert _stored_rows("INFY.NS") == [("2026-12-21T03:45:00+00:00", 70.0, "ingest")]


@pytest.mark.db
def test_sync_window_follows_requested_dates() -> None:
    provider = FakeProvider({"TCS.NS": _bars("2026-12-22")})
    with _client(provider) as client:
        client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "TCS.NS",
                "bars": [
                    {
                        "timestamp": day,
                        "open": 50,
                        "high": 51,
                        "low": 49,
                        "close": 50,
                        "volume": 1,
                    }
                    # 00:30 IST on 2026-12-20 is inside the window; midnight IST
                    # starting 2026-12-24 is the first instant after it.
                    for day in ("2026-12-19T19:00:00Z", "2026-12-23T18:30:00Z")
                ],
            },
        )
        job = _sync(client, {"symbols": ["TCS.NS"], "start": "2026-12-20", "end": "2026-12-23"})

    ist_midnight = pd.Timestamp("2026-12-20T00:00:00+05:30").to_pydatetime()
    assert provider.calls[0][1] == ist_midnight
    assert provider.calls[0][2] == pd.Timestamp("2026-12-23T00:00:00+05:30").to_pydatetime()
    assert job["result"]["symbols"][0]["previously_stored"] == 1
    assert _stored_rows("TCS.NS") == [
        ("2026-12-22T03:45:00+00:00", 100.0, "yahoo"),
        ("2026-12-23T18:30:00+00:00", 50.0, "ingest"),
    ]


@pytest.mark.db
def test_sync_reports_each_symbol_and_keeps_going() -> None:
    provider = FakeProvider(
        {
            "NOPE.NS": MarketDataNotFoundError("Yahoo Finance has no data for NOPE.NS"),
            "INFY.NS": _bars("2026-12-21"),
            "TCS.BO": MarketDataUnavailableError("Yahoo Finance kept failing after 3 attempts"),
            "WIPRO.NS": _bars(),
        }
    )
    with _client(provider) as client:
        job = _sync(client, {"symbols": ["NOPE.NS", "INFY.NS", "TCS.BO", "WIPRO.NS"]})

    assert job["status"] == "succeeded"
    assert job["result"]["synced"] == 2
    assert job["result"]["failed"] == 2
    statuses = {item["symbol"]: item["status"] for item in job["result"]["symbols"]}
    assert statuses == {
        "NOPE.NS": "not_found",
        "INFY.NS": "synced",
        "TCS.BO": "unavailable",
        "WIPRO.NS": "synced",
    }
    assert job["result"]["symbols"][0]["error"] == "Yahoo Finance has no data for NOPE.NS"
    assert len(_stored_rows("INFY.NS")) == 1
    assert _stored_rows("WIPRO.NS") == []


@pytest.mark.db
def test_sync_fails_the_job_when_every_symbol_fails() -> None:
    provider = FakeProvider({"NOPE.NS": MarketDataNotFoundError("no data for NOPE.NS")})
    with _client(provider) as client:
        job = _sync(client, {"symbols": ["NOPE.NS"]})

    assert job["status"] == "failed"
    assert job["error"] == "NOPE.NS: no data for NOPE.NS"
