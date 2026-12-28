import json
import math

import pandas as pd
import pytest
from app.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient
from trading.features.feature_pipeline import add_strategy_columns, engineer_features
from trading.features.technical import relative_strength_index, simple_moving_average


def _bars(symbol: str, periods: int, start: float) -> pd.DataFrame:
    closes = [start + 5 * math.sin(index / 6) + index * 0.1 for index in range(periods)]
    return pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-01-01", periods=periods, freq="D", tz="UTC"),
            "symbol": symbol,
            "open": closes,
            "high": [close + 1 for close in closes],
            "low": [close - 1 for close in closes],
            "close": closes,
            "volume": 1000,
        }
    )


def test_missing_windowed_columns_are_computed_per_symbol_from_past_closes() -> None:
    featured = engineer_features(pd.concat([_bars("AAA.NS", 80, 100), _bars("BBB.NS", 60, 500)]))

    result = add_strategy_columns(featured, {"sma_10", "rsi_7", "return_5", "sma_20"})

    for symbol, group in result.groupby("symbol"):
        close = group["close"].reset_index(drop=True)
        pd.testing.assert_series_equal(
            group["sma_10"].reset_index(drop=True),
            simple_moving_average(close, 10),
            check_names=False,
        )
        pd.testing.assert_series_equal(
            group["rsi_7"].reset_index(drop=True),
            relative_strength_index(close, 7),
            check_names=False,
        )
        pd.testing.assert_series_equal(
            group["return_5"].reset_index(drop=True),
            close.pct_change(periods=5, fill_method=None),
            check_names=False,
        )
        # Each symbol's first values are warm-up: nothing leaks across symbols.
        assert group["sma_10"].iloc[:9].isna().all(), symbol
    # Columns that already exist are kept as they were.
    pd.testing.assert_series_equal(result["sma_20"], featured["sma_20"])
    assert add_strategy_columns(featured, {"sma_20", "rsi_14"}) is featured
    with pytest.raises(ValueError, match="cannot compute feature columns: macd_9, sma_0"):
        add_strategy_columns(featured, {"macd_9", "sma_0", "sma_5"})


@pytest.fixture
def client():
    with TestClient(create_app(Settings(app_env="test", enable_trading=False))) as test_client:
        yield test_client


def _get(client: TestClient, path: str, strategy_id: str, parameters: object, **extra):
    params = {"symbol": "DEMO", "strategy_id": strategy_id, "synthetic": True, **extra}
    if parameters is not None:
        params["parameters"] = parameters if isinstance(parameters, str) else json.dumps(parameters)
    return client.get(path, params=params)


WALK_FORWARD = {
    "limit": 160,
    "training_window": 60,
    "validation_window": 20,
    "test_window": 40,
    "step_size": 40,
}


def test_single_backtest_uses_the_parameters_and_still_compares_with_the_defaults(
    client: TestClient,
) -> None:
    default = _get(client, "/api/backtests/run", "moving_average", None, limit=300).json()
    custom = _get(
        client,
        "/api/backtests/run",
        "moving_average",
        {"fast_window": 5, "slow_window": 15},
        limit=300,
    )

    assert custom.status_code == 200, custom.text
    payload = custom.json()
    assert default["parameters"] == {"fast_window": 20, "slow_window": 50}
    assert payload["parameters"] == {"fast_window": 5, "slow_window": 15}
    assert payload["strategy_id"] == "moving_average"
    assert {trade["strategy_id"] for trade in payload["trades"]} == {
        "moving_average_crossover_5_15"
    }
    # Faster windows trade more often than the defaults on the same bars.
    assert payload["trade_count"] > default["trade_count"]
    # The moving-average benchmark keeps its default windows.
    assert payload["comparison"]["moving_average"] == default["metrics"]


def test_every_rule_strategy_runs_with_non_default_windows(client: TestClient) -> None:
    cases = {
        "rsi_reversion": {"rsi_window": 7, "oversold": 25, "overbought": 75},
        "momentum": {"lookback": 10, "trend_window": 30, "entry_return_pct": 1},
    }
    for strategy_id, parameters in cases.items():
        response = _get(client, "/api/backtests/run", strategy_id, parameters, limit=200)
        assert response.status_code == 200, response.text
        assert response.json()["parameters"] == parameters


def test_walk_forward_reports_the_default_benchmark_beside_a_customised_strategy(
    client: TestClient,
) -> None:
    default = _get(client, "/api/backtests/walk-forward", "moving_average", None, **WALK_FORWARD)
    custom = _get(
        client,
        "/api/backtests/walk-forward",
        "moving_average",
        {"fast_window": 5, "slow_window": 15},
        **WALK_FORWARD,
    )

    assert default.status_code == 200 and custom.status_code == 200, custom.text
    # With default windows the selected strategy is the benchmark: shown once.
    assert set(default.json()["summary"]) == {"moving_average", "buy_and_hold"}
    assert set(default.json()["folds"][0]["comparison"]) == {"buy_and_hold"}
    # With custom windows the default moving average is a separate comparison.
    payload = custom.json()
    assert payload["parameters"] == {"fast_window": 5, "slow_window": 15}
    assert set(payload["folds"][0]["comparison"]) == {"moving_average", "buy_and_hold"}
    assert set(payload["summary"]) == {"moving_average", "moving_average_default", "buy_and_hold"}
    assert (
        payload["summary"]["moving_average_default"] == default.json()["summary"]["moving_average"]
    )
    assert payload["summary"]["moving_average"] != payload["summary"]["moving_average_default"]
    assert (
        payload["folds"][0]["comparison"]["moving_average"]
        == (default.json()["folds"][0]["metrics"])
    )


def test_signals_use_the_parameters(client: TestClient) -> None:
    response = _get(
        client,
        "/api/strategies/generate",
        "rsi_reversion",
        {"rsi_window": 7, "oversold": 25, "overbought": 75},
    )

    assert response.status_code == 200, response.text
    assert response.json()["strategy_id"] == "rsi_reversion_7_25_75"
    assert response.json()["parameters"] == {"rsi_window": 7, "oversold": 25.0, "overbought": 75.0}
    assert any(signal["reason"].startswith("RSI 7") for signal in response.json()["signals"])


@pytest.mark.parametrize(
    ("path", "strategy_id", "parameters", "message"),
    [
        ("/api/backtests/run", "moving_average", "{not json", "parameters must be a JSON object"),
        ("/api/backtests/run", "moving_average", "[5, 15]", "parameters must be a JSON object"),
        ("/api/backtests/run", "moving_average", {"window": 5}, "has no parameter window"),
        (
            "/api/backtests/run",
            "moving_average",
            {"fast_window": 30, "slow_window": 20},
            "fast moving-average window must be smaller",
        ),
        ("/api/backtests/run", "buy_and_hold", {"fast_window": 5}, "has no parameter fast_window"),
        (
            "/api/backtests/walk-forward",
            "ml_probability",
            {"fast_window": 5},
            "has no parameter fast_window",
        ),
        (
            "/api/strategies/generate",
            "momentum",
            {"entry_return_pct": 80},
            "entry_return_pct must be between 0.0 and 50.0",
        ),
    ],
)
def test_bad_parameters_are_refused(
    client: TestClient, path: str, strategy_id: str, parameters: object, message: str
) -> None:
    response = _get(client, path, strategy_id, parameters)

    assert response.status_code == 422
    assert message in response.json()["detail"]


def test_strategy_runs_take_parameters_in_the_body(client: TestClient) -> None:
    bad = client.post(
        "/api/strategies/run",
        json={"symbol": "TCS.NS", "strategy_id": "rsi_reversion", "parameters": {"oversold": 60}},
    )
    assert bad.status_code == 422
    assert "oversold must be between 1.0 and 49.0" in bad.json()["detail"]

    bars = _bars("TCS.NS", 80, 100)
    client.app.state.market_data_store["TCS.NS"] = [
        {**row, "timestamp": row["timestamp"].isoformat(), "source": "yahoo"}
        for row in bars.drop(columns="symbol").to_dict("records")
    ]
    response = client.post(
        "/api/strategies/run",
        json={
            "symbol": "TCS.NS",
            "strategy_id": "momentum",
            "parameters": {"lookback": 5, "trend_window": 10},
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["strategy_id"] == "momentum_5_10_0.02"
    assert "5-bar return" in response.json()["reason"]
