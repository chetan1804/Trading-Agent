import math

import pandas as pd
import pytest
from app.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient
from trading.backtesting.engine import BacktestConfig, BacktestEngine
from trading.features.technical import relative_strength_index
from trading.strategies.registry import get_strategy
from trading.strategies.rsi_reversion import RsiMeanReversionStrategy

NAN = math.nan


def _frame(rsi: list[float], symbol: str = "TCS.NS") -> pd.DataFrame:
    return pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-01-01", periods=len(rsi), freq="D", tz="UTC"),
            "symbol": symbol,
            "rsi_14": rsi,
        }
    )


def _actions(frame: pd.DataFrame, strategy: RsiMeanReversionStrategy | None = None) -> list[str]:
    strategy = strategy or RsiMeanReversionStrategy()
    return [signal.action for signal in strategy.generate_signals(frame)]


def test_buys_on_the_cross_up_through_oversold_and_sells_above_overbought() -> None:
    rsi = [NAN, 40, 31, 25, 28, 30, 35, 50, 69, 70, 71, 75, 68, 72]
    assert _actions(_frame(rsi)) == [
        "HOLD",  # warm-up
        "HOLD",  # no previous value yet
        "HOLD",
        "HOLD",  # dropping below 30 is not a buy
        "HOLD",  # still oversold
        "BUY",  # 28 -> 30 crosses up through 30
        "HOLD",
        "HOLD",
        "HOLD",
        "HOLD",  # reaching 70 is not above it
        "SELL",  # 70 -> 71
        "HOLD",  # staying overbought does not repeat the sell
        "HOLD",
        "SELL",  # 68 -> 72 rises above again
    ]


def test_signals_explain_the_crossing_and_name_the_parameters() -> None:
    signals = RsiMeanReversionStrategy().generate_signals(_frame([25, 32, 65, 71]))

    assert signals[1].action == "BUY"
    assert signals[1].reason.startswith("RSI 14 crossed up through 30 (25.0 to 32.0)")
    assert signals[3].reason.startswith("RSI 14 rose above 70 (65.0 to 71.0)")
    assert signals[1].confidence == 1.0 and signals[2].confidence == 0.0
    assert {signal.strategy_id for signal in signals} == {"rsi_reversion_14_30_70"}


def test_a_gap_in_rsi_does_not_count_as_a_crossing() -> None:
    # 25 then a missing value then 35: there is no consecutive pair below/above 30.
    assert _actions(_frame([25, NAN, 35])) == ["HOLD", "HOLD", "HOLD"]


def test_each_symbol_is_read_in_time_order_on_its_own() -> None:
    first = _frame([25, 35], symbol="AAA.NS")
    second = _frame([35, 25], symbol="BBB.NS")
    mixed = pd.concat([second, first]).iloc[::-1].reset_index(drop=True)

    signals = RsiMeanReversionStrategy().generate_signals(mixed)

    by_symbol: dict[str, list[str]] = {}
    for signal in signals:
        by_symbol.setdefault(signal.symbol, []).append(signal.action)
    assert by_symbol == {"BBB.NS": ["HOLD", "HOLD"], "AAA.NS": ["HOLD", "BUY"]}


def test_custom_levels_and_window_read_their_own_column() -> None:
    frame = _frame([15, 22, 79, 81]).rename(columns={"rsi_14": "rsi_7"})
    strategy = RsiMeanReversionStrategy(window=7, oversold=20, overbought=80)

    assert _actions(frame, strategy) == ["HOLD", "BUY", "HOLD", "SELL"]
    with pytest.raises(ValueError, match="Missing strategy input columns: rsi_14"):
        RsiMeanReversionStrategy().generate_signals(frame)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"window": 1}, "window must be at least 2"),
        ({"oversold": 70, "overbought": 30}, "0 < oversold < overbought < 100"),
        ({"oversold": 0}, "0 < oversold < overbought < 100"),
        ({"overbought": 100}, "0 < oversold < overbought < 100"),
    ],
)
def test_invalid_settings_are_refused(arguments: dict[str, float], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        RsiMeanReversionStrategy(**arguments)


def test_registry_builds_it_from_parameters() -> None:
    spec = get_strategy("rsi_reversion", "signals")

    assert spec.kind == "rule"
    assert spec.modes == {"single", "walk_forward", "signals"}
    assert spec.build() == RsiMeanReversionStrategy(14, 30.0, 70.0)
    assert spec.build({"rsi_window": 7, "oversold": "25", "overbought": 75.5}) == (
        RsiMeanReversionStrategy(7, 25.0, 75.5)
    )
    assert spec.required_columns() == {"rsi_14"}
    assert spec.required_columns({"rsi_window": 7}) == {"rsi_7"}
    with pytest.raises(ValueError, match="oversold must be between 1.0 and 49.0"):
        spec.build({"oversold": 50})
    with pytest.raises(ValueError, match="overbought must be between 51.0 and 99.0"):
        spec.build({"overbought": 50})
    with pytest.raises(ValueError, match="rsi_window must be a whole number"):
        spec.build({"rsi_window": 14.5})


def test_backtest_buys_after_a_selloff_and_sells_into_the_rally() -> None:
    # Sixty quiet bars, a sharp fall, then a steady recovery to well above the start.
    closes = [100.0 + (index % 2) for index in range(60)]
    closes += [closes[-1] * 0.97**step for step in range(1, 16)]
    closes += [closes[-1] * 1.02**step for step in range(1, 41)]
    bars = pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-01-01", periods=len(closes), freq="D", tz="UTC"),
            "symbol": "TCS.NS",
            "open": closes,
            "high": [close * 1.005 for close in closes],
            "low": [close * 0.995 for close in closes],
            "close": closes,
            "volume": 1_000,
        }
    )
    bars["rsi_14"] = relative_strength_index(bars["close"], 14)

    strategy = RsiMeanReversionStrategy()
    signals = strategy.generate_signals(bars)
    result = BacktestEngine(BacktestConfig()).run(bars, strategy)

    buys = [signal.timestamp for signal in signals if signal.action == "BUY"]
    sells = [signal.timestamp for signal in signals if signal.action == "SELL"]
    low_point = bars["timestamp"][bars["close"].idxmin()]
    assert buys and sells
    # The first buy comes after the bottom (RSI recovering), and a sell follows it.
    assert buys[0] > low_point
    assert any(sell > buys[0] for sell in sells)
    assert not result.trades.empty
    assert result.trades.iloc[0]["return_fraction"] > 0


@pytest.fixture
def client():
    with TestClient(create_app(Settings(app_env="test", enable_trading=False))) as test_client:
        yield test_client


def test_routes_run_it(client: TestClient) -> None:
    single = client.get(
        "/api/backtests/run",
        params={"symbol": "DEMO", "strategy_id": "rsi_reversion", "synthetic": True},
    )
    walk_forward = client.get(
        "/api/backtests/walk-forward",
        params={
            "symbol": "DEMO",
            "strategy_id": "rsi_reversion",
            "limit": 120,
            "training_window": 60,
            "validation_window": 20,
            "test_window": 20,
            "step_size": 20,
            "synthetic": True,
        },
    )
    generated = client.get(
        "/api/strategies/generate",
        params={"symbol": "DEMO", "strategy_id": "rsi_reversion", "synthetic": True},
    )

    assert single.status_code == 200, single.text
    assert single.json()["strategy_id"] == "rsi_reversion"
    assert list(single.json()["comparison"]) == ["moving_average", "buy_and_hold"]
    assert walk_forward.status_code == 200, walk_forward.text
    assert walk_forward.json()["strategy_id"] == "rsi_reversion"
    assert generated.status_code == 200, generated.text
    assert generated.json()["signals"]
    assert all(signal["reason"].startswith("RSI") for signal in generated.json()["signals"])
