"""Take-profit: a buy's fill places a LIMIT sell that is one-cancels-other with its stop."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from test_paper_fills import FILL, RUN, SLIPPAGE, add_bars, by_id, later_bar
from test_scheduled_runs import SCHEDULES, bars, make_client, postgres_client, schedule
from trading.broker.order import Order, OrderStatus
from trading.broker.paper_broker import PaperBroker

DAY = datetime(2027, 1, 5, 3, 45, tzinfo=UTC)


@pytest.fixture
def client():
    test_client = make_client()
    yield test_client
    test_client.__exit__(None, None, None)


def filled_buy(
    *, stop_loss: float | None = 95, take_profit: float | None = 110
) -> tuple[PaperBroker, Order]:
    broker = PaperBroker(initial_cash=100_000.0)
    order = broker.create_order(
        symbol="TCS.NS",
        side="BUY",
        quantity=10,
        stop_loss_price=stop_loss,
        take_profit_price=take_profit,
    )
    broker.submit_order(order, market_price=100)
    broker.fill_order(order.id, price=100, timestamp=datetime(2027, 1, 4, 3, 45, tzinfo=UTC))
    return broker, order


def exits(broker: PaperBroker, order: Order) -> dict[str, Order]:
    return {o.order_type: o for o in broker.orders.values() if o.parent_order_id == order.id}


def bar(broker: PaperBroker, *, open_: float, high: float, low: float, close: float):
    return broker.process_market_bar(
        symbol="TCS.NS", open_price=open_, high=high, low=low, close=close, timestamp=DAY
    )


# --- the broker -------------------------------------------------------------------


def test_a_buy_fill_places_a_take_profit_beside_its_stop() -> None:
    broker, order = filled_buy()

    placed = exits(broker, order)

    stop, target = placed["STOP"], placed["LIMIT"]
    assert (stop.stop_price, target.limit_price) == (95, 110)
    for exit_order in (stop, target):
        assert (exit_order.side, exit_order.quantity, exit_order.status) == (
            "SELL",
            10,
            OrderStatus.OPEN,
        )
        assert exit_order.reduce_only is True
    assert stop.oco_group == target.oco_group == f"exits-{order.id}"


def test_reaching_the_take_profit_sells_at_it_and_cancels_the_stop() -> None:
    broker, order = filled_buy()
    placed = exits(broker, order)

    match = bar(broker, open_=105, high=112, low=104, close=111)

    assert match.triggered_orders == [placed["LIMIT"]]
    assert placed["STOP"].status is OrderStatus.CANCELLED
    assert broker.executions[-1].price == 110  # the limit, as in the backtest
    assert broker.positions == {}
    assert broker.realized_pnl > 0


def test_a_gap_over_the_take_profit_sells_at_the_better_open() -> None:
    broker, order = filled_buy()

    bar(broker, open_=115, high=116, low=114, close=115)

    assert broker.executions[-1].price == pytest.approx(115 * (2 - SLIPPAGE))
    assert exits(broker, order)["STOP"].status is OrderStatus.CANCELLED


def test_when_one_bar_reaches_both_the_stop_is_assumed_first() -> None:
    broker, order = filled_buy()
    placed = exits(broker, order)

    match = bar(broker, open_=100, high=111, low=94, close=100)

    assert match.triggered_orders == [placed["STOP"]]
    assert placed["LIMIT"].status is OrderStatus.CANCELLED
    assert broker.realized_pnl < 0


def test_partial_fills_grow_both_exits() -> None:
    broker = PaperBroker(initial_cash=100_000.0)
    order = broker.create_order(
        symbol="TCS.NS", side="BUY", quantity=10, stop_loss_price=95, take_profit_price=110
    )
    broker.submit_order(order, market_price=100)
    broker.fill_order(order.id, price=100, quantity=4)
    broker.fill_order(order.id, price=100, quantity=6)

    placed = exits(broker, order)

    assert len([o for o in broker.orders.values() if o.parent_order_id == order.id]) == 2
    assert placed["STOP"].quantity == placed["LIMIT"].quantity == 10


def test_a_take_profit_without_a_stop_stands_alone() -> None:
    broker, order = filled_buy(stop_loss=None)

    placed = exits(broker, order)

    assert list(placed) == ["LIMIT"]
    assert placed["LIMIT"].oco_group is None


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"side": "SELL", "take_profit_price": 110}, "buy orders only"),
        ({"stop_loss_price": 95, "take_profit_price": 95}, "above the stop-loss"),
        (
            {"order_type": "LIMIT", "limit_price": 100, "take_profit_price": 99},
            "above the entry price",
        ),
    ],
)
def test_a_take_profit_must_sit_above_the_entry_and_the_stop(fields, message) -> None:
    with pytest.raises(ValueError, match=message):
        Order(**{"symbol": "TCS.NS", "side": "BUY", "quantity": 1, **fields})


# --- schedules and automatic fills ------------------------------------------------


def test_a_scheduled_buy_takes_profit_on_a_later_bar(client: TestClient) -> None:
    created = schedule(client, take_profit_fraction=0.05)
    assert created["take_profit_fraction"] == 0.05
    [run] = client.post(RUN).json()["runs"]
    staged = by_id(client)[run["order_id"]]
    # 5% above the close of 110 the signal was made on; the stop is 2% under it.
    assert staged["take_profit_price"] == pytest.approx(115.5)
    add_bars(
        client,
        later_bar(1, open_=110, high=112, low=109.5, close=111),
        later_bar(2, open_=113, high=116, low=112, close=115),
    )

    [item] = client.post(FILL, json={"symbols": ["TCS.NS"]}).json()["symbols"]

    [entry_bar, exit_bar] = item["bars"]
    assert [f["reason"] for f in entry_bar["fills"]] == ["next_open"]
    [exit_fill] = exit_bar["fills"]
    assert (exit_fill["side"], exit_fill["reason"]) == ("SELL", "take_profit")
    assert exit_fill["price"] == pytest.approx(115.5)
    assert exit_fill["realized_pnl"] > 0
    [stop] = [
        o
        for o in by_id(client).values()
        if o["parent_order_id"] == run["order_id"] and o["order_type"] == "STOP"
    ]
    assert stop["status"] == "CANCELLED"
    assert exit_bar["cancelled"] == [
        {"order_id": stop["id"], "reason": "position closed by another sell"}
    ]
    assert client.app.state.paper_broker.positions == {}


def test_a_schedule_without_a_take_profit_places_only_the_stop(client: TestClient) -> None:
    created = schedule(client)
    assert created["take_profit_fraction"] is None
    [run] = client.post(RUN).json()["runs"]
    add_bars(client, later_bar(1, open_=110, high=112, low=109.5, close=111))

    client.post(FILL)

    placed = [o for o in by_id(client).values() if o["parent_order_id"] == run["order_id"]]
    assert [(o["order_type"], o["oco_group"]) for o in placed] == [("STOP", None)]


def test_a_schedule_take_profit_can_be_changed_and_removed(client: TestClient) -> None:
    created = schedule(client, take_profit_fraction=0.05)
    url = f"{SCHEDULES}/{created['id']}"

    changed = client.patch(url, json={"take_profit_fraction": 0.1}).json()
    untouched = client.patch(url, json={"enabled": False}).json()
    removed = client.patch(url, json={"take_profit_fraction": None}).json()

    assert changed["take_profit_fraction"] == 0.1
    assert untouched["take_profit_fraction"] == 0.1
    assert removed["take_profit_fraction"] is None


@pytest.mark.parametrize("fraction", [0, -0.1, 1.5])
def test_a_take_profit_fraction_must_be_above_zero_and_at_most_one(
    client: TestClient, fraction: float
) -> None:
    body = {"symbol": "TCS.NS", "strategy_id": "momentum", "take_profit_fraction": fraction}
    assert client.post(SCHEDULES, json=body).status_code == 422
    run_body = {"symbol": "TCS.NS", "strategy_id": "momentum", "take_profit_fraction": fraction}
    assert client.post("/api/strategies/run", json=run_body).status_code == 422


def test_a_manual_strategy_run_can_set_a_take_profit(client: TestClient) -> None:
    decision = client.post(
        "/api/strategies/run",
        json={"symbol": "TCS.NS", "strategy_id": "momentum", "take_profit_fraction": 0.1},
    ).json()

    assert decision["order"]["take_profit_price"] == pytest.approx(121.0)


@pytest.mark.db
def test_take_profits_are_saved_in_postgres() -> None:
    with postgres_client() as client:
        ingest = client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "TCS.NS",
                "bars": [{k: v for k, v in b.items() if k != "source"} for b in bars()],
            },
        )
        assert ingest.status_code == 200, ingest.text
        created = schedule(client, take_profit_fraction=0.05)
        [run] = client.post(RUN).json()["runs"]
        add_bars(client, later_bar(1, open_=110, high=112, low=109.5, close=111))
        client.post(FILL, json={"symbols": ["TCS.NS"]})

    # A restarted API reads the schedule, the buy and both exits back.
    with postgres_client() as client:
        [saved_schedule] = client.get(SCHEDULES).json()["schedules"]
        saved = by_id(client)

    assert saved_schedule["id"] == created["id"]
    assert saved_schedule["take_profit_fraction"] == 0.05
    assert saved[run["order_id"]]["take_profit_price"] == pytest.approx(115.5)
    placed = {o["order_type"]: o for o in saved.values() if o["parent_order_id"] == run["order_id"]}
    assert placed["LIMIT"]["limit_price"] == pytest.approx(115.5)
    assert placed["LIMIT"]["oco_group"] == placed["STOP"]["oco_group"] is not None
