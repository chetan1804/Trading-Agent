"""Scheduled strategy runs: after a refresh, or on request, through the usual risk checks."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager

import pandas as pd
import pytest
from app import main as app_main
from app.config import Settings
from app.main import create_app
from app.services import strategy_runs
from fastapi.testclient import TestClient

SCHEDULES = "/api/strategy-schedules"
RUN = "/api/strategy-schedules/run"


def bars(final_close: float = 110.0, count: int = 70) -> list[dict[str, object]]:
    """Flat at 100, then a jump on the last bar: a fresh momentum entry there."""
    days = pd.bdate_range(end="2026-12-24", periods=count)
    records = []
    for index, day in enumerate(days):
        close = final_close if index == count - 1 else 100.0
        records.append(
            {
                "timestamp": f"{day.date().isoformat()}T03:45:00+00:00",
                "open": 100.0,
                "high": max(close, 100.0) + 1,
                "low": 99.0,
                "close": close,
                "volume": 10_000,
                "source": "yahoo",
            }
        )
    return records


def make_client(**settings: object) -> TestClient:
    values: dict[str, object] = {"app_env": "test", "enable_trading": True}
    values.update(settings)
    client = TestClient(create_app(Settings(**values)))
    client.__enter__()
    client.app.state.market_data_store = {"TCS.NS": bars(), "INFY.NS": bars()}
    return client


@pytest.fixture
def client():
    test_client = make_client()
    yield test_client
    test_client.__exit__(None, None, None)


class AllowingRedis:
    """Redis stand-in for db tests: every request passes the rate limit."""

    async def eval(self, script: str, key_count: int, *args: object) -> tuple[int, int]:
        return 1, 60

    async def hset(self, *args: object, **kwargs: object) -> int:
        return 0

    async def hgetall(self, key: str) -> dict[str, str]:
        return {}

    async def aclose(self) -> None:
        return None


@contextmanager
def postgres_client() -> Iterator[TestClient]:
    """An API that reads and writes PostgreSQL, as outside test mode, with trading on."""
    with TestClient(create_app(Settings(app_env="development", enable_trading=True))) as client:
        client.app.state.redis_client = AllowingRedis()
        yield client


def schedule(client: TestClient, symbol: str = "TCS.NS", **fields: object) -> dict:
    body = {"symbol": symbol, "strategy_id": "momentum", **fields}
    response = client.post(SCHEDULES, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def orders(client: TestClient) -> list[dict]:
    return client.get("/api/paper-trading/orders").json()["orders"]


def test_a_scheduled_run_stages_a_paper_order_through_risk(client: TestClient) -> None:
    created = schedule(client)

    result = client.post(RUN).json()

    assert result["trigger"] == "manual"
    assert result["status"] == "ran"
    [run] = result["runs"]
    assert run["schedule_id"] == created["id"]
    assert (run["status"], run["action"], run["approved"], run["new_decision"]) == (
        "ran",
        "BUY",
        True,
        True,
    )
    assert run["quantity"] > 0
    [order] = orders(client)
    assert order["id"] == run["order_id"]
    assert order["status"] == "OPEN"
    # The order carries the schedule's stop-loss: 2% under the close of 110.
    assert order["stop_loss_price"] == pytest.approx(107.8)
    [decision] = client.get("/api/strategies/decisions").json()["decisions"]
    assert decision["id"] == run["decision_id"]


def test_a_manual_strategy_run_buy_is_staged_not_rejected(client: TestClient) -> None:
    """Regression: buys were sized on the bare close, but the broker re-checks risk on
    the all-in cost (slippage and fees), so every approved BUY came back rejected."""
    decision = client.post(
        "/api/strategies/run", json={"symbol": "TCS.NS", "strategy_id": "momentum"}
    ).json()

    assert decision["action"] == "BUY"
    assert decision["approved"] is True, decision["risk_reason"]
    assert decision["order"]["status"] == "OPEN"
    broker = client.app.state.paper_broker
    # The quantity fits the cash at the all-in cost of a share.
    assert decision["quantity"] * broker.expected_unit_cost(110.0) <= broker.cash


def test_running_again_on_the_same_bar_stages_nothing_new(client: TestClient) -> None:
    schedule(client)
    first = client.post(RUN).json()["runs"][0]
    second = client.post(RUN).json()["runs"][0]

    assert second["decision_id"] == first["decision_id"]
    assert second["new_decision"] is False
    assert len(orders(client)) == 1


def test_nothing_runs_while_trading_is_disabled() -> None:
    client = make_client(enable_trading=False)
    try:
        schedule(client)
        result = client.post(RUN).json()
    finally:
        client.__exit__(None, None, None)

    assert result["status"] == "skipped"
    assert result["reason"] == "trading is disabled (ENABLE_TRADING=false)"
    assert result["runs"] == []


def test_paused_schedules_and_other_symbols_are_left_out(client: TestClient) -> None:
    schedule(client, "TCS.NS")
    schedule(client, "INFY.NS")
    schedule(client, "TCS.NS", strategy_id="rsi_reversion", enabled=False)

    only_infy = client.post(RUN, json={"symbols": ["infy.ns"]}).json()
    assert [(r["symbol"], r["strategy_id"]) for r in only_infy["runs"]] == [("INFY.NS", "momentum")]

    everything = client.post(RUN).json()
    assert [(r["symbol"], r["strategy_id"]) for r in everything["runs"]] == [
        ("INFY.NS", "momentum"),
        ("TCS.NS", "momentum"),
    ]


def test_no_matching_schedules_is_reported(client: TestClient) -> None:
    result = client.post(RUN, json={"symbols": ["TCS.NS"]}).json()

    assert result["runs"] == []
    assert result["reason"] == "no enabled schedules for these symbols"


def test_a_failing_schedule_does_not_stop_the_others(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    schedule(client, "TCS.NS")
    schedule(client, "INFY.NS")
    schedule(client, "WIPRO.NS")  # no stored bars
    real_run = strategy_runs.run_strategy_on_latest_bar

    async def flaky(state, *, symbol, **kwargs):
        if symbol == "INFY.NS":
            raise RuntimeError("boom")
        return await real_run(state, symbol=symbol, **kwargs)

    monkeypatch.setattr(strategy_runs, "run_strategy_on_latest_bar", flaky)
    result = client.post(RUN).json()

    by_symbol = {run["symbol"]: run for run in result["runs"]}
    assert result["status"] == "partial"
    assert by_symbol["INFY.NS"] == {
        "schedule_id": by_symbol["INFY.NS"]["schedule_id"],
        "symbol": "INFY.NS",
        "strategy_id": "momentum",
        "status": "error",
        "error": "unexpected RuntimeError",
    }
    assert by_symbol["WIPRO.NS"]["error"] == "sync or ingest market data before running a strategy"
    assert by_symbol["TCS.NS"]["status"] == "ran"
    assert len(orders(client)) == 1


def test_a_risk_rejection_is_recorded_without_an_order(client: TestClient) -> None:
    schedule(client)
    client.app.state.paper_broker.cash = 0.0

    [run] = client.post(RUN).json()["runs"]

    assert run["status"] == "ran"
    assert run["approved"] is False
    assert run["order_id"] is None
    assert run["risk_reason"]
    assert orders(client) == []


async def test_refreshed_symbols_run_their_schedules(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    schedule(client, "TCS.NS")
    schedule(client, "INFY.NS")
    changes = [["TCS.NS"]]

    async def reload(state, redis, session_factory) -> list[str]:
        return changes.pop() if changes else []

    monkeypatch.setattr(app_main, "reload_changed_symbols", reload)
    monkeypatch.setattr(app_main, "MARKET_DATA_POLL_SECONDS", 0)
    poller = asyncio.create_task(app_main._poll_market_data_versions(client.app))
    try:
        for _ in range(100):
            if orders(client):
                break
            await asyncio.sleep(0.01)
    finally:
        poller.cancel()

    # Only the refreshed symbol ran.
    [order] = orders(client)
    assert order["symbol"] == "TCS.NS"
    assert len(client.get("/api/strategies/decisions").json()["decisions"]) == 1


async def test_a_failed_run_after_refresh_is_logged_not_raised(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(state, **kwargs):
        raise RuntimeError("store down")

    monkeypatch.setattr(app_main, "run_schedules", broken)
    await app_main._run_schedules_after_refresh(client.app, ["TCS.NS"])


def test_running_schedules_needs_the_api_key_when_auth_is_on() -> None:
    client = make_client(api_auth_enabled=True, api_key="k" * 32)
    try:
        assert client.post(RUN).status_code == 401
        assert client.post(RUN, headers={"X-API-Key": "k" * 32}).status_code == 200
    finally:
        client.__exit__(None, None, None)


@pytest.mark.db
def test_scheduled_orders_and_decisions_are_saved_in_postgres() -> None:
    with postgres_client() as client:
        ingest = client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "TCS.NS",
                "bars": [{k: v for k, v in b.items() if k != "source"} for b in bars()],
            },
        )
        assert ingest.status_code == 200, ingest.text
        schedule(client)
        [run] = client.post(RUN).json()["runs"]
    # A restarted API reads them back from PostgreSQL.
    with postgres_client() as client:
        saved_orders = orders(client)
        decisions = client.get("/api/strategies/decisions").json()["decisions"]

    assert run["approved"] is True
    assert [o["id"] for o in saved_orders] == [run["order_id"]]
    assert [d["id"] for d in decisions] == [run["decision_id"]]
