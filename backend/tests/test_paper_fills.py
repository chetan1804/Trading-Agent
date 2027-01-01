"""Automatic paper fills: staged orders at the next session's open, stops on each new bar."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from app import main as app_main
from fastapi.testclient import TestClient
from test_scheduled_runs import bars, make_client, orders, postgres_client, schedule
from trading.broker.order import OrderStatus
from trading.broker.paper_broker import PaperBroker

RUN = "/api/strategy-schedules/run"
FILL = "/api/paper-trading/fill-from-bars"
SLIPPAGE = 1 + 10 / 10_000  # the paper broker's default 10 bps
FEE_RATE = 0.0005


def later_bar(days: int, *, open_: float, high: float, low: float, close: float) -> dict:
    """A bar whose session opens ``days`` from now, after any order placed in the test."""
    moment = datetime.now(UTC).replace(microsecond=0) + timedelta(days=days)
    return {
        "timestamp": moment.isoformat(),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": 10_000,
        "source": "yahoo",
    }


@pytest.fixture
def client():
    test_client = make_client()
    yield test_client
    test_client.__exit__(None, None, None)


def stage_buy(client: TestClient) -> dict:
    schedule(client)  # momentum on TCS.NS, stop-loss 2% under the close of 110
    [run] = client.post(RUN).json()["runs"]
    assert run["approved"] is True, run["risk_reason"]
    return run


def add_bars(client: TestClient, *new_bars: dict, symbol: str = "TCS.NS") -> None:
    store = client.app.state.market_data_store
    store[symbol] = [*store[symbol], *new_bars]


def by_id(client: TestClient) -> dict[str, dict]:
    return {order["id"]: order for order in orders(client)}


# --- the broker -------------------------------------------------------------------


def broker_with_position_cash() -> PaperBroker:
    return PaperBroker(initial_cash=100_000.0)


def test_a_market_order_fills_at_the_next_open_with_slippage_and_fees() -> None:
    broker = broker_with_position_cash()
    order = broker.create_order(symbol="TCS.NS", side="BUY", quantity=10)
    broker.submit_order(order, market_price=100)
    order.created_at = datetime(2027, 1, 4, 10, tzinfo=UTC)

    match = broker.process_market_bar(
        symbol="TCS.NS",
        open_price=104,
        high=106,
        low=103,
        close=105,
        timestamp=datetime(2027, 1, 5, 3, 45, tzinfo=UTC),
    )

    assert match.triggered_orders == [order]
    assert order.status is OrderStatus.FILLED
    [execution] = broker.executions
    assert execution.price == pytest.approx(104 * SLIPPAGE)
    assert execution.fees == pytest.approx(104 * SLIPPAGE * 10 * FEE_RATE)
    assert broker.cash == pytest.approx(100_000 - 104 * SLIPPAGE * 10 * (1 + FEE_RATE))
    assert broker.positions == {"TCS.NS": 10}
    assert broker.last_prices["TCS.NS"] == 105


def test_a_market_order_placed_after_the_session_opened_waits_for_the_next_bar() -> None:
    broker = broker_with_position_cash()
    order = broker.create_order(symbol="TCS.NS", side="BUY", quantity=10)
    broker.submit_order(order, market_price=100)
    order.created_at = datetime(2027, 1, 5, 10, tzinfo=UTC)

    match = broker.process_market_bar(
        symbol="TCS.NS",
        open_price=104,
        high=106,
        low=103,
        close=105,
        timestamp=datetime(2027, 1, 5, 3, 45, tzinfo=UTC),
    )

    assert match.triggered_orders == []
    assert order.status is OrderStatus.OPEN
    assert broker.executions == []


def test_an_unsubmitted_market_order_never_fills() -> None:
    broker = broker_with_position_cash()
    order = broker.create_order(symbol="TCS.NS", side="BUY", quantity=10)
    order.created_at = datetime(2027, 1, 4, tzinfo=UTC)

    broker.process_market_bar(
        symbol="TCS.NS",
        open_price=104,
        high=106,
        low=103,
        close=105,
        timestamp=datetime(2027, 1, 5, 3, 45, tzinfo=UTC),
    )

    assert order.status is OrderStatus.NEW


def test_the_stop_is_checked_on_the_bar_the_entry_fills() -> None:
    """As in the backtest: fill at the open, then check the stop against the same low."""
    broker = broker_with_position_cash()
    order = broker.create_order(symbol="TCS.NS", side="BUY", quantity=10, stop_loss_price=98)
    broker.submit_order(order, market_price=100)
    order.created_at = datetime(2027, 1, 4, tzinfo=UTC)

    match = broker.process_market_bar(
        symbol="TCS.NS",
        open_price=100,
        high=101,
        low=95,
        close=96,
        timestamp=datetime(2027, 1, 5, 3, 45, tzinfo=UTC),
    )

    [entry, stop] = match.triggered_orders
    assert entry is order
    assert (stop.side, stop.order_type, stop.parent_order_id) == ("SELL", "STOP", order.id)
    assert broker.positions == {}
    assert broker.executions[-1].price == pytest.approx(98 * (2 - SLIPPAGE))
    assert broker.realized_pnl < 0


def test_a_market_buy_that_cannot_be_paid_at_the_open_is_cancelled() -> None:
    broker = broker_with_position_cash()
    order = broker.create_order(symbol="TCS.NS", side="BUY", quantity=900)
    broker.submit_order(order, market_price=100)
    order.created_at = datetime(2027, 1, 4, tzinfo=UTC)

    # A gap up to 120: 900 shares now cost more than the account's cash.
    match = broker.process_market_bar(
        symbol="TCS.NS",
        open_price=120,
        high=121,
        low=119,
        close=120,
        timestamp=datetime(2027, 1, 5, 3, 45, tzinfo=UTC),
    )

    assert match.cancelled_orders == [order]
    assert order.status is OrderStatus.CANCELLED
    assert order.rejection_reason.startswith("could not fill at the open")
    assert broker.cash == 100_000
    assert broker.positions == {}


# --- filling from stored bars -----------------------------------------------------


def test_a_staged_order_fills_at_the_next_sessions_open(client: TestClient) -> None:
    run = stage_buy(client)
    add_bars(client, later_bar(1, open_=110, high=112, low=109.5, close=111.5))

    result = client.post(FILL, json={"symbols": ["tcs.ns"]}).json()

    assert (result["trigger"], result["status"]) == ("manual", "ran")
    [item] = result["symbols"]
    assert (item["symbol"], item["status"], item["error"]) == ("TCS.NS", "processed", None)
    [bar] = item["bars"]
    [fill] = bar["fills"]
    assert (fill["order_id"], fill["side"], fill["reason"]) == (run["order_id"], "BUY", "next_open")
    assert fill["quantity"] == run["quantity"]
    assert fill["price"] == pytest.approx(110 * SLIPPAGE)
    assert fill["fees"] == pytest.approx(fill["price"] * fill["quantity"] * FEE_RATE)
    current = by_id(client)
    assert current[run["order_id"]]["status"] == "FILLED"
    # The fill placed the schedule's protective stop at 107.8.
    [stop] = [o for o in current.values() if o["parent_order_id"] == run["order_id"]]
    assert (stop["status"], stop["stop_price"]) == ("OPEN", pytest.approx(107.8))
    assert client.app.state.paper_broker.positions == {"TCS.NS": run["quantity"]}

    again = client.post(FILL).json()
    assert [(i["symbol"], i["status"]) for i in again["symbols"]] == [
        ("INFY.NS", "processed"),  # first look at INFY: its latest bar sets the marks
        ("TCS.NS", "up_to_date"),
    ]


def test_an_order_never_fills_on_the_bar_that_produced_it(client: TestClient) -> None:
    run = stage_buy(client)

    [item] = client.post(FILL, json={"symbols": ["TCS.NS"]}).json()["symbols"]

    # The only stored bar is the one the decision was made on: nothing to process.
    assert (item["status"], item["bars"]) == ("up_to_date", [])
    assert by_id(client)[run["order_id"]]["status"] == "OPEN"


def test_the_stop_loss_is_checked_on_each_new_bar(client: TestClient) -> None:
    run = stage_buy(client)
    add_bars(
        client,
        later_bar(1, open_=110, high=112, low=109.5, close=111),
        later_bar(2, open_=109, high=109.5, low=105, close=106),
    )

    [item] = client.post(FILL).json()["symbols"][1:]

    [entry_bar, stop_bar] = item["bars"]
    assert [f["reason"] for f in entry_bar["fills"]] == ["next_open"]
    [stop_fill] = stop_bar["fills"]
    assert (stop_fill["side"], stop_fill["reason"]) == ("SELL", "stop_loss")
    assert stop_fill["quantity"] == run["quantity"]
    assert stop_fill["price"] == pytest.approx(107.8 * (2 - SLIPPAGE))
    assert stop_fill["realized_pnl"] < 0
    assert client.app.state.paper_broker.positions == {}
    executions = client.get("/api/paper-trading/executions").json()["executions"]
    assert [e["side"] for e in executions] == ["SELL", "BUY"]


def test_a_gap_up_past_the_risk_limit_cancels_the_staged_buy(client: TestClient) -> None:
    """Sized on the close of 110 up to the position limit: at an open of 112 the same
    quantity costs more than that limit allows, so the fill is refused."""
    run = stage_buy(client)
    add_bars(client, later_bar(1, open_=112, high=113, low=111, close=112))

    [item] = client.post(FILL, json={"symbols": ["TCS.NS"]}).json()["symbols"]

    [bar] = item["bars"]
    assert bar["fills"] == []
    assert bar["cancelled"] == [
        {"order_id": run["order_id"], "reason": "fill would exceed the maximum position size"}
    ]
    assert by_id(client)[run["order_id"]]["status"] == "CANCELLED"
    assert client.app.state.paper_broker.positions == {}


def test_nothing_fills_while_trading_is_disabled() -> None:
    client = make_client(enable_trading=False)
    try:
        result = client.post(FILL).json()
    finally:
        client.__exit__(None, None, None)

    assert result["status"] == "skipped"
    assert result["reason"] == "trading is disabled (ENABLE_TRADING=false)"
    assert result["symbols"] == []


def test_a_bad_bar_stops_only_its_own_symbol(client: TestClient) -> None:
    stage_buy(client)
    broker = client.app.state.paper_broker
    before = broker.snapshot_state()
    # The high is under the open: the broker refuses it, and it is not applied.
    add_bars(client, later_bar(1, open_=111, high=105, low=104, close=105))

    result = client.post(FILL).json()

    by_symbol = {item["symbol"]: item for item in result["symbols"]}
    assert result["status"] == "partial"
    assert by_symbol["TCS.NS"]["status"] == "error"
    assert "high/low" in by_symbol["TCS.NS"]["error"]
    assert by_symbol["INFY.NS"]["status"] == "processed"
    assert broker.positions == before["positions"]
    assert broker.cash == before["cash"]
    assert "TCS.NS" not in broker.last_market_timestamp_by_symbol


def test_symbols_without_stored_bars_are_left_out(client: TestClient) -> None:
    result = client.post(FILL, json={"symbols": ["WIPRO.NS"]}).json()

    assert result["symbols"] == []
    assert result["reason"] == "no stored bars for these symbols"


async def test_a_refresh_fills_staged_orders_before_running_schedules(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real_fill = app_main.fill_from_stored_bars
    real_run = app_main.run_schedules

    async def fill(state, **kwargs):
        calls.append("fill")
        return await real_fill(state, **kwargs)

    async def run(state, **kwargs):
        calls.append("run")
        return await real_run(state, **kwargs)

    changes = [["TCS.NS"]]

    async def reload(state, redis, session_factory) -> list[str]:
        return changes.pop() if changes else []

    monkeypatch.setattr(app_main, "fill_from_stored_bars", fill)
    monkeypatch.setattr(app_main, "run_schedules", run)
    monkeypatch.setattr(app_main, "reload_changed_symbols", reload)
    monkeypatch.setattr(app_main, "MARKET_DATA_POLL_SECONDS", 0)
    run_id = stage_buy(client)["order_id"]
    add_bars(client, later_bar(1, open_=110, high=112, low=109.5, close=111))

    poller = asyncio.create_task(app_main._poll_market_data_versions(client.app))
    try:
        for _ in range(100):
            if calls == ["fill", "run"]:
                break
            await asyncio.sleep(0.01)
    finally:
        poller.cancel()

    assert calls == ["fill", "run"]
    assert by_id(client)[run_id]["status"] == "FILLED"


async def test_a_failed_fill_after_refresh_is_logged_not_raised(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(state, **kwargs):
        raise RuntimeError("store down")

    monkeypatch.setattr(app_main, "fill_from_stored_bars", broken)
    await app_main._fill_orders_after_refresh(client.app, ["TCS.NS"])


def test_filling_from_bars_needs_the_api_key_when_auth_is_on() -> None:
    client = make_client(api_auth_enabled=True, api_key="k" * 32)
    try:
        assert client.post(FILL).status_code == 401
        assert client.post(FILL, headers={"X-API-Key": "k" * 32}).status_code == 200
    finally:
        client.__exit__(None, None, None)


@pytest.mark.db
def test_automatic_fills_are_saved_in_postgres() -> None:
    with postgres_client() as client:
        ingest = client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "TCS.NS",
                "bars": [{k: v for k, v in b.items() if k != "source"} for b in bars()],
            },
        )
        assert ingest.status_code == 200, ingest.text
        run = stage_buy(client)
        add_bars(client, later_bar(1, open_=110, high=112, low=109.5, close=111))
        result = client.post(FILL, json={"symbols": ["TCS.NS"]}).json()

    assert result["symbols"][0]["status"] == "processed", result
    # A restarted API reads the fill, the protective stop and the account back.
    with postgres_client() as client:
        saved = by_id(client)
        executions = client.get("/api/paper-trading/executions").json()["executions"]
        broker = client.app.state.paper_broker

    assert saved[run["order_id"]]["status"] == "FILLED"
    assert any(o["parent_order_id"] == run["order_id"] for o in saved.values())
    assert [e["order_id"] for e in executions] == [run["order_id"]]
    assert broker.positions == {"TCS.NS": run["quantity"]}
