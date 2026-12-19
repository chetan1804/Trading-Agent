"""Paper order requests hold the order lock and undo memory changes when saving fails."""

import asyncio
from datetime import UTC, datetime

import httpx
import pytest
from app.api.routes import paper_trading
from app.config import Settings
from app.main import create_app
from fastapi import FastAPI
from fastapi.testclient import TestClient
from trading.broker.order import OrderStatus


class StorageDown(RuntimeError):
    pass


async def _fail_to_save(*args: object, **kwargs: object) -> None:
    raise StorageDown("database unavailable")


async def _skip_saving(*args: object, **kwargs: object) -> None:
    return None


def _app() -> FastAPI:
    return create_app(Settings(app_env="test", enable_trading=True))


def _open_buy(app: FastAPI) -> str:
    """Stage a buy; call it after startup, which restores orders from storage."""
    broker = app.state.paper_broker
    order = broker.create_order(symbol="DEMO", side="BUY", quantity=10, stop_loss_price=95)
    broker.submit_order(order, market_price=100)
    assert order.status is OrderStatus.OPEN
    return order.id


def test_failed_fill_save_leaves_the_broker_unchanged(monkeypatch) -> None:
    monkeypatch.setattr(paper_trading, "_save_fill_state", _fail_to_save)
    app = _app()

    with TestClient(app, raise_server_exceptions=False) as client:
        broker = app.state.paper_broker  # Startup replaces the broker.
        order_id = _open_buy(app)
        response = client.post(f"/api/paper-trading/orders/{order_id}/fill", json={"price": 100})

    assert response.status_code == 500
    assert broker.orders[order_id].status is OrderStatus.OPEN
    assert broker.cash == pytest.approx(100_000)
    assert broker.positions == {}
    assert broker.executions == []
    # No protective stop was left behind either.
    assert list(broker.orders) == [order_id]


def test_failed_cancel_save_keeps_the_order_open(monkeypatch) -> None:
    monkeypatch.setattr(paper_trading, "_save_order", _fail_to_save)
    app = _app()

    with TestClient(app, raise_server_exceptions=False) as client:
        order_id = _open_buy(app)
        response = client.post(f"/api/paper-trading/orders/{order_id}/cancel")

    assert response.status_code == 500
    assert app.state.paper_broker.orders[order_id].status is OrderStatus.OPEN


def test_market_update_can_be_retried_after_its_save_fails(monkeypatch) -> None:
    app = _app()
    bar = {
        "symbol": "DEMO",
        "timestamp": "2024-01-03T00:00:00Z",
        "open": 94,
        "high": 96,
        "low": 93,
        "close": 94,
    }

    monkeypatch.setattr(paper_trading, "_save_market_update", _fail_to_save)
    with TestClient(app, raise_server_exceptions=False) as client:
        broker = app.state.paper_broker  # Startup replaces the broker.
        order_id = _open_buy(app)
        broker.fill_order(order_id, price=100, timestamp=datetime(2024, 1, 2, tzinfo=UTC))
        failed = client.post("/api/paper-trading/market-update", json=bar)
        assert failed.status_code == 500
        # The protective stop did not fill and the bar was not recorded as processed.
        assert broker.positions == {"DEMO": pytest.approx(10)}
        assert "DEMO" not in broker.last_market_timestamp_by_symbol

        monkeypatch.setattr(paper_trading, "_save_market_update", _skip_saving)
        retried = client.post("/api/paper-trading/market-update", json=bar)

    assert retried.status_code == 200, retried.text
    assert retried.json()["triggered_count"] == 1
    assert broker.positions == {}


def test_failed_order_save_does_not_leave_the_order_in_memory(monkeypatch) -> None:
    monkeypatch.setattr(paper_trading, "_save_order", _fail_to_save)
    app = _app()

    with TestClient(app, raise_server_exceptions=False) as client:
        broker = app.state.paper_broker  # Startup replaces the broker.
        response = client.post(
            "/api/paper-trading/orders",
            json={
                "symbol": "DEMO",
                "side": "BUY",
                "quantity": 5,
                "limit_price": 100,
                "stop_loss_price": 95,
            },
        )

    assert response.status_code == 500
    assert broker.orders == {}
    assert broker.pending_buy_cost_by_symbol == {}


async def test_fill_waits_for_the_paper_order_lock(monkeypatch) -> None:
    monkeypatch.setattr(paper_trading, "_save_fill_state", _skip_saving)
    app = _app()
    order_id = _open_buy(app)  # No startup runs with this transport.
    broker = app.state.paper_broker
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.state.paper_order_lock:
            fill = asyncio.create_task(
                client.post(f"/api/paper-trading/orders/{order_id}/fill", json={"price": 100})
            )
            await asyncio.sleep(0.05)
            assert not fill.done()
            assert broker.executions == []
        response = await fill

    assert response.status_code == 200, response.text
    assert broker.orders[order_id].status is OrderStatus.FILLED
