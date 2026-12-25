from datetime import UTC, datetime

import pytest
from app.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient


def test_health_and_portfolio_api_endpoints_work() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        portfolio = client.get("/api/portfolio/summary")
        assert portfolio.status_code == 200
        payload = portfolio.json()
        assert payload["cash"] >= 0
        assert payload["positions"] == {}
        assert payload["total_value"] >= 0
        assert "exposure" in payload


def test_market_data_api_endpoints_work() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        quote = client.get("/api/market-data/quote?symbol=DEMO&synthetic=true")
        assert quote.status_code == 200
        payload = quote.json()
        assert payload["symbol"] == "DEMO"
        assert payload["last_price"] > 0

        history = client.get("/api/market-data/history?symbol=DEMO&synthetic=true&limit=5")
        assert history.status_code == 200
        payload = history.json()
        assert payload["symbol"] == "DEMO"
        assert len(payload["data"]) == 5
        assert payload["data"][0]["close"] > 0


def test_market_data_websocket_stream_labels_synthetic_data() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/market-data/stream?symbol=DEMO&synthetic=true&max_updates=2&interval_ms=100"
        ) as websocket:
            first = websocket.receive_json()
            second = websocket.receive_json()

    assert first["symbol"] == "DEMO"
    assert first["data_source"] == "synthetic"
    assert first["delayed"] is False
    assert first["last_price"] > 0
    assert second["timestamp"] != first["timestamp"]


def test_feature_engineering_api_endpoints_work() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        response = client.get("/api/features/engineer?symbol=DEMO&synthetic=true&limit=20")
        assert response.status_code == 200
        payload = response.json()
        assert payload["symbol"] == "DEMO"
        assert payload["count"] == 20
        assert "sma_20" in payload["feature_columns"]
        assert payload["rows"][0]["close"] > 0


@pytest.mark.db
def test_market_data_history_prefers_ingested_bars() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        ingested_bars = [
            {
                "timestamp": "2024-02-01T00:00:00Z",
                "open": 49.0,
                "high": 51.0,
                "low": 48.5,
                "close": 50.5,
                "volume": 900,
            },
            {
                "timestamp": "2024-02-02T00:00:00Z",
                "open": 50.5,
                "high": 52.0,
                "low": 50.0,
                "close": 51.25,
                "volume": 1100,
            },
        ]
        client.post(
            "/api/market-data/ingest",
            json={"symbol": "DEMO", "bars": ingested_bars},
        )

        response = client.get("/api/market-data/history?symbol=DEMO&limit=2")

        assert response.status_code == 200
        payload = response.json()
        assert payload["count"] == 2
        assert payload["data_source"] == "ingest"
        assert [bar["close"] for bar in payload["data"]] == [50.5, 51.25]


@pytest.mark.db
def test_feature_engineering_uses_ingested_market_data() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        bars = [
            {
                "timestamp": "2024-02-01T00:00:00Z",
                "open": 49.0,
                "high": 51.0,
                "low": 48.5,
                "close": 50.5,
                "volume": 900,
            },
            {
                "timestamp": "2024-02-02T00:00:00Z",
                "open": 50.5,
                "high": 52.0,
                "low": 50.0,
                "close": 51.25,
                "volume": 1100,
            },
        ]
        ingest_response = client.post(
            "/api/market-data/ingest",
            json={"symbol": "DEMO", "bars": bars},
        )
        assert ingest_response.status_code == 200

        response = client.get("/api/features/engineer?symbol=DEMO&limit=2")

        assert response.status_code == 200
        payload = response.json()
        assert payload["count"] == 2
        assert [row["close"] for row in payload["rows"]] == [50.5, 51.25]


@pytest.mark.db
def test_strategy_generation_uses_ingested_market_data() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        bars = [
            {
                "timestamp": "2024-03-01T00:00:00Z",
                "open": 49.0,
                "high": 51.0,
                "low": 48.5,
                "close": 50.5,
                "volume": 900,
            },
            {
                "timestamp": "2024-03-02T00:00:00Z",
                "open": 50.5,
                "high": 52.0,
                "low": 50.0,
                "close": 51.25,
                "volume": 1100,
            },
        ]
        ingest_response = client.post(
            "/api/market-data/ingest",
            json={"symbol": "DEMO", "bars": bars},
        )
        assert ingest_response.status_code == 200

        response = client.get("/api/strategies/generate?symbol=DEMO&limit=2")

        assert response.status_code == 200
        payload = response.json()
        assert payload["count"] == 2
        assert [signal["timestamp"] for signal in payload["signals"]] == [
            "2024-03-01T00:00:00+00:00",
            "2024-03-02T00:00:00+00:00",
        ]


def test_strategy_api_endpoints_work() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        response = client.get("/api/strategies/generate?symbol=DEMO&synthetic=true&limit=40")
        assert response.status_code == 200
        payload = response.json()
        assert payload["symbol"] == "DEMO"
        assert payload["count"] == 40
        assert payload["signals"][0]["action"] in {"BUY", "SELL", "HOLD"}
        assert payload["strategy_id"].startswith("moving_average_crossover")


def test_backtesting_api_endpoints_work() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        response = client.get(
            "/api/backtests/run?symbol=DEMO&synthetic=true&limit=30&stop_loss_fraction=0.02&take_profit_fraction=0.05"
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["symbol"] == "DEMO"
        assert payload["initial_cash"] > 0
        assert payload["ending_equity"] > 0
        assert "metrics" in payload
        assert "total_return" in payload["metrics"]


@pytest.mark.db
def test_registered_model_backtest_rejects_missing_active_model() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        response = client.get(
            "/api/backtests/run",
            params={
                "symbol": "DEMO",
                "synthetic": True,
                "limit": 30,
                "strategy_id": "registered_model",
            },
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "no active registered model"


def test_registered_model_backtest_runs_with_active_artifact(monkeypatch) -> None:
    from types import SimpleNamespace

    from app.repositories.models import ModelRegistryRepository
    from trading.ml.trainer import SignalModelTrainer

    _, artifact = SignalModelTrainer().train_with_artifact(
        features={"sma_20": [0.0, 1.0, 0.0, 1.0, 0.0, 1.0]},
        labels=[0, 1, 0, 1, 0, 1],
    )

    async def get_active(self):
        return (
            SimpleNamespace(
                artifact=artifact,
                feature_names=["sma_20"],
                model_version="logistic-test",
            ),
            UTC,
        )

    monkeypatch.setattr(ModelRegistryRepository, "get_active", get_active)
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        response = client.get(
            "/api/backtests/run",
            params={
                "symbol": "DEMO",
                "synthetic": True,
                "limit": 30,
                "strategy_id": "registered_model",
            },
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["strategy_id"] == "registered_model:logistic-test"
    assert "metrics" in payload


def test_ml_walk_forward_backtest_fits_only_before_test_windows() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        response = client.get(
            "/api/backtests/walk-forward",
            params={
                "symbol": "DEMO",
                "synthetic": True,
                "limit": 120,
                "training_window": 60,
                "validation_window": 20,
                "test_window": 20,
                "step_size": 20,
                "strategy_id": "ml_probability",
            },
        )

        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["strategy_id"] == "ml_probability"
        assert payload["model_type"] == "logistic_regression"
        assert payload["fold_count"] == 2
        assert set(payload["summary"]) == {"ml_probability", "moving_average", "buy_and_hold"}
        assert payload["summary"]["ml_probability"]["folds"] == payload["fold_count"]
        assert 0 <= payload["summary"]["ml_probability"]["profitable_fold_rate"] <= 1
        assert "worst_drawdown" in payload["summary"]["ml_probability"]
        assert all("metrics" in fold for fold in payload["folds"])
        assert all(
            set(fold["comparison"]) == {"moving_average", "buy_and_hold"}
            for fold in payload["folds"]
        )


def test_risk_api_evaluation_endpoints_work() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        response = client.post(
            "/api/risk/evaluate",
            json={
                "enabled": True,
                "symbol": "DEMO",
                "side": "BUY",
                "entry_price": 100,
                "stop_loss_price": 95,
                "timestamp": "2024-01-02T00:00:00Z",
                "account": {"equity": 100000, "available_cash": 100000},
            },
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["approved"] is True
        assert payload["quantity"] > 0
        assert payload["capital_required"] > 0


def test_risk_api_rejects_invalid_request_boundaries() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        side_response = client.post(
            "/api/risk/evaluate",
            json={
                "symbol": "DEMO",
                "side": "HOLD",
                "entry_price": 100,
                "account": {"equity": 100000, "available_cash": 100000},
            },
        )
        price_response = client.post(
            "/api/risk/evaluate",
            json={
                "symbol": "DEMO",
                "side": "BUY",
                "entry_price": -1,
                "account": {"equity": 100000, "available_cash": 100000},
            },
        )

    assert side_response.status_code == 422
    assert price_response.status_code == 422


def test_portfolio_api_snapshot_endpoint_works() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        response = client.get("/api/portfolio/snapshot")
        assert response.status_code == 200
        payload = response.json()
        assert payload["cash"] >= 0
        assert payload["positions"] == {}
        assert payload["total_value"] >= 0
        assert "exposure" in payload


def test_monitoring_api_overview_endpoint_works() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        response = client.get("/api/monitoring/overview")
        assert response.status_code == 200
        payload = response.json()
        assert "execution" in payload
        assert "model" in payload
        assert payload["execution"]["open_orders"] >= 0
        assert payload["model"]["status"] == "unavailable"


@pytest.mark.db
def test_paper_trading_order_api_endpoints_work() -> None:
    app = create_app(Settings(app_env="test", enable_trading=True))
    with TestClient(app) as client:
        create_response = client.post(
            "/api/paper-trading/orders",
            json={
                "symbol": "DEMO",
                "side": "BUY",
                "quantity": 5,
                "limit_price": 100.0,
                "stop_loss_price": 95.0,
            },
        )
        assert create_response.status_code == 200
        payload = create_response.json()
        assert payload["symbol"] == "DEMO"
        assert payload["status"] in {"NEW", "OPEN"}
        assert payload["quantity"] == 5
        assert payload["stop_loss_price"] == 95.0
        assert payload["stop_price"] is None

        # stop_price is now only a STOP order's trigger, not a buy's stop-loss.
        old_shape = client.post(
            "/api/paper-trading/orders",
            json={
                "symbol": "OTHER",
                "side": "BUY",
                "quantity": 5,
                "limit_price": 100.0,
                "stop_price": 95.0,
            },
        )
        assert old_shape.status_code == 409
        assert "use stop_loss_price" in old_shape.json()["detail"]

        list_response = client.get("/api/paper-trading/orders")
        assert list_response.status_code == 200
        listed = list_response.json()
        assert listed["count"] >= 1
        assert listed["orders"][0]["symbol"] == "DEMO"


def test_paper_market_update_triggers_submitted_stop_order(monkeypatch) -> None:
    from app.api.routes import paper_trading
    from trading.broker.order import OrderStatus

    async def skip_persistence(request, orders, executions, broker, symbol, timestamp) -> None:
        return None

    monkeypatch.setattr(paper_trading, "_save_market_update", skip_persistence)
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        broker = app.state.paper_broker
        broker.risk_manager = None
        entry = broker.create_order(symbol="DEMO", side="BUY", quantity=10)
        broker.submit_order(entry, market_price=100)
        broker.fill_order(entry.id, price=100, timestamp=datetime(2024, 1, 2, tzinfo=UTC))
        stop = broker.create_order(
            symbol="DEMO",
            side="SELL",
            quantity=10,
            order_type="STOP",
            stop_price=95,
            oco_group="position-1",
        )
        target = broker.create_order(
            symbol="DEMO",
            side="SELL",
            quantity=10,
            order_type="LIMIT",
            limit_price=110,
            oco_group="position-1",
        )
        broker.submit_order(stop, market_price=100)
        broker.submit_order(target, market_price=100)
        response = client.post(
            "/api/paper-trading/market-update",
            json={
                "symbol": "DEMO",
                "timestamp": "2024-01-03T00:00:00Z",
                "open": 90,
                "high": 115,
                "low": 90,
                "close": 105,
            },
        )

        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["triggered_count"] == 1
        assert payload["cancelled_count"] == 1
        assert len(payload["executions"]) == 1
        assert payload["executions"][0]["order_id"] == stop.id
        assert payload["orders"][0]["status"] == OrderStatus.FILLED.value
        assert payload["cancelled_orders"][0]["status"] == OrderStatus.CANCELLED.value
        assert broker.positions == {}
        assert broker.last_prices["DEMO"] == 105

        duplicate = client.post(
            "/api/paper-trading/market-update",
            json={
                "symbol": "DEMO",
                "timestamp": "2024-01-03T00:00:00Z",
                "open": 90,
                "high": 115,
                "low": 90,
                "close": 105,
            },
        )
        assert duplicate.status_code == 409

        executions = client.get("/api/paper-trading/executions")
        assert executions.status_code == 200
        assert executions.json()["count"] == 2


def test_paper_fill_api_uses_execution_idempotency_key(monkeypatch) -> None:
    from app.api.routes import paper_trading

    async def skip_persistence(request, order, executions, broker, new_executions) -> None:
        return None

    monkeypatch.setattr(paper_trading, "_save_fill_state", skip_persistence)
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        broker = app.state.paper_broker
        broker.risk_manager = None
        order = broker.create_order(symbol="DEMO", side="BUY", quantity=10)
        broker.submit_order(order, market_price=100)
        headers = {"Idempotency-Key": "fill-request-123"}
        body = {"price": 100, "quantity": 4}

        first = client.post(
            f"/api/paper-trading/orders/{order.id}/fill", json=body, headers=headers
        )
        retry = client.post(
            f"/api/paper-trading/orders/{order.id}/fill", json=body, headers=headers
        )
        conflict = client.post(
            f"/api/paper-trading/orders/{order.id}/fill",
            json={"price": 101, "quantity": 4},
            headers=headers,
        )

        assert first.status_code == 200
        assert retry.status_code == 200
        assert first.json()["execution"]["id"] == retry.json()["execution"]["id"]
        assert order.filled_quantity == 4
        assert len(broker.executions) == 1
        assert conflict.status_code == 409


def test_paper_fill_api_saves_order_cancelled_by_fill_risk_check(monkeypatch) -> None:
    from app.api.routes import paper_trading
    from trading.broker.order import OrderStatus

    saved = []

    async def record_order(request, order) -> None:
        saved.append((order.id, order.status))

    monkeypatch.setattr(paper_trading, "_save_order", record_order)
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        broker = app.state.paper_broker
        broker.risk_manager.set_enabled(True)
        order = broker.create_order(symbol="DEMO", side="BUY", quantity=10, stop_loss_price=95)
        broker.submit_order(order, market_price=100)
        assert order.status is OrderStatus.OPEN
        broker.risk_manager.set_enabled(False)

        response = client.post(f"/api/paper-trading/orders/{order.id}/fill", json={"price": 100})

        assert response.status_code == 409
        assert "trading kill switch is disabled" in response.json()["detail"]
        assert saved == [(order.id, OrderStatus.CANCELLED)]
        assert broker.positions == {}


def test_paper_fill_api_saves_and_returns_the_protective_stop(monkeypatch) -> None:
    from app.api.routes import paper_trading

    saved_orders = []

    async def record_fill(request, orders, executions, broker, new_executions) -> None:
        saved_orders.extend(orders)

    monkeypatch.setattr(paper_trading, "_save_fill_state", record_fill)
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        broker = app.state.paper_broker
        broker.risk_manager.set_enabled(True)
        entry = broker.create_order(symbol="DEMO", side="BUY", quantity=10, stop_loss_price=95)
        broker.submit_order(entry, market_price=100)

        response = client.post(f"/api/paper-trading/orders/{entry.id}/fill", json={"price": 100})

        assert response.status_code == 200, response.text
        (stop,) = response.json()["related_orders"]
        assert stop["parent_order_id"] == entry.id
        assert (stop["side"], stop["order_type"], stop["stop_price"]) == ("SELL", "STOP", 95)
        assert stop["quantity"] == 10
        assert [order.id for order in saved_orders] == [entry.id, stop["id"]]


def test_ai_sentiment_api_endpoint_works() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        response = client.post(
            "/api/ai/sentiment",
            json={
                "symbol": "DEMO",
                "headlines": [
                    "Earnings beat expectations and management raised guidance.",
                    "Analysts remain optimistic as demand expands globally.",
                ],
            },
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["symbol"] == "DEMO"
        assert payload["sentiment"] in {"bullish", "neutral", "bearish"}
        assert payload["score"] >= -1.0
        assert payload["score"] <= 1.0


def test_agent_run_api_includes_sentiment_context() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        response = client.post(
            "/api/agents/run",
            json={
                "symbol": "DEMO",
                "objective": "Assess near-term direction.",
                "market_snapshot": {"price": 101.25, "change_pct": 1.5, "volume": 250000},
                "news": [
                    "Revenue expanded strongly and management raised full-year guidance.",
                ],
            },
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["symbol"] == "DEMO"
        assert payload["status"] == "ok"
        assert payload["sentiment"]["sentiment"] in {"bullish", "neutral", "bearish"}
        assert payload["signal"]["trend"] in {"bullish", "neutral", "bearish"}


def test_broker_status_api_endpoint_works() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        response = client.get("/api/broker/status")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ok"
        assert payload["mode"] in {"paper", "live"}
        assert payload["paper_enabled"] is True
        assert payload["live_enabled"] is False


def test_market_data_news_endpoint_works() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        response = client.get("/api/market-data/news?symbol=DEMO&limit=3")
        assert response.status_code == 200
        payload = response.json()
        assert payload["symbol"] == "DEMO"
        assert payload["count"] == 3
        assert payload["items"][0]["headline"]
        assert payload["items"][0]["sentiment"] in {"bullish", "neutral", "bearish"}


def test_market_data_validation_endpoint_works() -> None:
    app = create_app(Settings(enable_trading=False, app_env="test"))
    with TestClient(app) as client:
        response = client.get("/api/market-data/validate?symbol=DEMO&synthetic=true&limit=20")
        assert response.status_code == 200
        payload = response.json()
        assert payload["symbol"] == "DEMO"
        assert payload["valid"] is True
        assert payload["rows"] == 20
        assert payload["null_count"] == 0
        assert payload["issues"] == []
        assert payload["max_abs_close_return"] == 1.0
        assert payload["outlier_check_enabled"] is True

        disabled_response = client.get(
            "/api/market-data/validate"
            "?symbol=DEMO&synthetic=true&limit=20&max_abs_close_return=0.25&check_outliers=false"
        )
        assert disabled_response.status_code == 200
        disabled_payload = disabled_response.json()
        assert disabled_payload["max_abs_close_return"] is None
        assert disabled_payload["outlier_check_enabled"] is False

        custom_response = client.get(
            "/api/market-data/validate?symbol=DEMO&synthetic=true&limit=20&max_abs_close_return=0.25"
        )
        assert custom_response.status_code == 200
        custom_payload = custom_response.json()
        assert custom_payload["max_abs_close_return"] == 0.25
        assert custom_payload["outlier_check_enabled"] is True


@pytest.mark.db
def test_market_data_ingest_endpoint_works() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        response = client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "DEMO",
                "bars": [
                    {
                        "timestamp": "2024-01-01T00:00:00Z",
                        "open": 99.0,
                        "high": 101.0,
                        "low": 98.5,
                        "close": 100.5,
                        "volume": 1200,
                    },
                    {
                        "timestamp": "2024-01-02T00:00:00Z",
                        "open": 100.5,
                        "high": 102.0,
                        "low": 99.0,
                        "close": 101.25,
                        "volume": 1300,
                    },
                ],
            },
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ok"
        assert payload["symbol"] == "DEMO"
        assert payload["stored"] == 2

        validation = client.get("/api/market-data/validate?symbol=DEMO&limit=20")
        assert validation.status_code == 200
        validation_payload = validation.json()
        assert validation_payload["rows"] == 2
        assert validation_payload["valid"] is True


def test_market_data_ingest_rejects_invalid_ohlcv_bar() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        response = client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "DEMO",
                "bars": [
                    {
                        "timestamp": "2024-01-01T00:00:00Z",
                        "open": 99.0,
                        "high": 98.0,
                        "low": 97.0,
                        "close": 99.5,
                        "volume": 1200,
                    }
                ],
            },
        )

        assert response.status_code == 422


def test_market_data_ingest_rejects_duplicate_timestamps_in_one_batch() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        response = client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "DEMO",
                "bars": [
                    {
                        "timestamp": "2024-01-05T00:00:00Z",
                        "open": 102.0,
                        "high": 104.0,
                        "low": 101.0,
                        "close": 103.0,
                        "volume": 1500,
                    },
                    {
                        "timestamp": "2024-01-04T19:00:00-05:00",
                        "open": 103.0,
                        "high": 105.0,
                        "low": 102.0,
                        "close": 104.0,
                        "volume": 1600,
                    },
                ],
            },
        )

        assert response.status_code == 422
        assert "duplicate timestamps" in str(response.json()["detail"]).lower()


@pytest.mark.db
def test_market_data_ingest_upserts_duplicate_timestamps() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        original_bar = {
            "timestamp": "2024-01-05T00:00:00Z",
            "open": 102.0,
            "high": 104.0,
            "low": 101.0,
            "close": 103.0,
            "volume": 1500,
        }
        replacement_bar = {
            "timestamp": "2024-01-04T19:00:00-05:00",
            "open": 103.0,
            "high": 105.0,
            "low": 102.0,
            "close": 104.0,
            "volume": 1600,
        }
        first_ingest = client.post(
            "/api/market-data/ingest",
            json={"symbol": "DEMO", "bars": [original_bar]},
        )
        second_ingest = client.post(
            "/api/market-data/ingest",
            json={"symbol": "DEMO", "bars": [replacement_bar]},
        )
        assert first_ingest.status_code == 200
        assert second_ingest.status_code == 200
        assert second_ingest.json()["total_records"] == 1

        stored_response = client.get("/api/market-data/stored?symbol=DEMO")
        assert stored_response.status_code == 200
        stored_payload = stored_response.json()
        assert stored_payload["count"] == 1
        assert stored_payload["data"][0]["close"] == 104.0

        validation_response = client.get("/api/market-data/validate?symbol=DEMO")
        assert validation_response.status_code == 200
        assert validation_response.json()["valid"] is True


@pytest.mark.db
def test_market_data_store_retrieval_endpoint_works() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "DEMO",
                "bars": [
                    {
                        "timestamp": "2024-01-03T00:00:00Z",
                        "open": 101.0,
                        "high": 103.0,
                        "low": 100.0,
                        "close": 102.0,
                        "volume": 1400,
                    },
                    {
                        "timestamp": "2024-01-04T00:00:00Z",
                        "open": 102.0,
                        "high": 104.0,
                        "low": 101.0,
                        "close": 103.0,
                        "volume": 1500,
                    },
                ],
            },
        )

        response = client.get("/api/market-data/stored?symbol=DEMO")
        assert response.status_code == 200
        payload = response.json()
        assert payload["symbol"] == "DEMO"
        assert payload["count"] == 2
        assert payload["data"][0]["close"] > 0


@pytest.mark.db
def test_market_data_history_sorts_out_of_order_ingestion() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        bars = [
            {
                "timestamp": "2024-01-07T00:00:00Z",
                "open": 102.0,
                "high": 104.0,
                "low": 101.0,
                "close": 103.0,
                "volume": 1500,
            },
            {
                "timestamp": "2024-01-06T00:00:00Z",
                "open": 101.0,
                "high": 103.0,
                "low": 100.0,
                "close": 102.0,
                "volume": 1400,
            },
        ]
        ingest_response = client.post(
            "/api/market-data/ingest",
            json={"symbol": "DEMO", "bars": bars},
        )
        assert ingest_response.status_code == 200

        response = client.get("/api/market-data/history?symbol=DEMO&limit=2")

        assert response.status_code == 200
        timestamps = [bar["timestamp"] for bar in response.json()["data"]]
        assert timestamps == [
            "2024-01-06T00:00:00+00:00",
            "2024-01-07T00:00:00+00:00",
        ]


def test_performance_summary_api_endpoint_works() -> None:
    app = create_app(Settings(app_env="test", enable_trading=False))
    with TestClient(app) as client:
        app.state.paper_broker.cash = 105_000.0
        app.state.paper_equity_history = [
            {"captured_at": "2024-01-01T12:00:00Z", "equity": 100_000, "exposure": 0},
            {"captured_at": "2024-01-02T12:00:00Z", "equity": 110_000, "exposure": 10_000},
            {"captured_at": "2024-01-03T12:00:00Z", "equity": 105_000, "exposure": 0},
        ]
        response = client.get("/api/performance/summary")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ok"
        assert abs(payload["total_return"] - 0.05) < 1e-9
        assert payload["final_equity"] == 105_000.0
        assert payload["realized_pnl"] == 0
        assert payload["execution_count"] == 0
        assert payload["win_rate"] is None
        assert payload["profit_factor"] is None
        assert payload["history_observations"] == 3
        assert abs(payload["max_drawdown"] - (105_000 / 110_000 - 1)) < 1e-9
        assert "sharpe_ratio" in payload
