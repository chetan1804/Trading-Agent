import math

import pandas as pd
import pytest
from app.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient
from trading.backtesting.engine import BacktestConfig, BacktestEngine
from trading.features.feature_pipeline import engineer_features
from trading.strategies.momentum import MomentumStrategy
from trading.strategies.registry import get_strategy

NAN = math.nan


def _frame(
    closes: list[float], returns: list[float], trend: list[float], symbol: str = "TCS.NS"
) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-01-01", periods=len(closes), freq="D", tz="UTC"),
            "symbol": symbol,
            "close": closes,
            "return_20": returns,
            "sma_50": trend,
        }
    )


def _actions(frame: pd.DataFrame, strategy: MomentumStrategy | None = None) -> list[str]:
    return [signal.action for signal in (strategy or MomentumStrategy()).generate_signals(frame)]


def test_buys_when_momentum_turns_on_in_an_uptrend_and_sells_when_it_fades() -> None:
    closes = [100, 101, 103, 104, 104, 103, 102, 99, 101, 103, 104, 103]
    returns = [NAN, 0.01, 0.03, 0.05, 0.01, -0.01, 0.03, 0.03, 0.03, 0.03, 0.03, 0.03]
    trend = [100] * 12
    assert _actions(_frame(closes, returns, trend)) == [
        "HOLD",  # warm-up
        "HOLD",  # first known bar: no change to react to
        "BUY",  # return 3% > 2% with close above the trend
        "HOLD",  # still strong: no repeat
        "HOLD",  # 1% is below entry but not an exit (hysteresis)
        "SELL",  # return turned negative
        "BUY",  # strong again in an uptrend
        "SELL",  # close dropped below the trend average
        "BUY",  # back above the trend with strong momentum
        "HOLD",
        "HOLD",
        "HOLD",
    ]


def test_strong_momentum_below_the_trend_is_not_a_buy() -> None:
    closes = [95, 96, 97, 101]
    returns = [0.0, 0.05, 0.08, 0.08]
    assert _actions(_frame(closes, returns, [100] * 4)) == ["HOLD", "HOLD", "HOLD", "BUY"]


def test_conditions_already_true_at_the_start_or_after_a_gap_do_not_signal() -> None:
    # Strong from the first bar: nothing changed, so no entry.
    assert _actions(_frame([110, 111], [0.05, 0.05], [100, 100])) == ["HOLD", "HOLD"]
    # Weak, then a missing value, then strong: the gap hides the change.
    assert _actions(_frame([101, 102, 103], [0.0, NAN, 0.05], [100] * 3)) == ["HOLD"] * 3


def test_signals_explain_the_reason_and_name_the_parameters() -> None:
    signals = MomentumStrategy().generate_signals(
        _frame([101, 103, 99], [0.0, 0.031, 0.031], [100] * 3)
    )

    assert signals[1].reason.startswith(
        "20-bar return +3.1%, close above SMA 50: return rose above 2.0% in an uptrend"
    )
    assert signals[2].reason.startswith("20-bar return +3.1%, close at or below SMA 50")
    assert [signal.confidence for signal in signals] == [0.0, 1.0, 1.0]
    assert {signal.strategy_id for signal in signals} == {"momentum_20_50_0.02"}


def test_each_symbol_is_read_in_time_order_on_its_own() -> None:
    first = _frame([101, 103], [0.0, 0.05], [100, 100], symbol="AAA.NS")
    second = _frame([103, 101], [0.05, 0.0], [100, 100], symbol="BBB.NS")
    mixed = pd.concat([second, first]).iloc[::-1].reset_index(drop=True)

    by_symbol: dict[str, list[str]] = {}
    for signal in MomentumStrategy().generate_signals(mixed):
        by_symbol.setdefault(signal.symbol, []).append(signal.action)
    assert by_symbol == {"BBB.NS": ["HOLD", "HOLD"], "AAA.NS": ["HOLD", "BUY"]}


def test_custom_settings_read_their_own_columns() -> None:
    frame = _frame([101, 103], [0.0, 0.06], [100, 100]).rename(
        columns={"return_20": "return_5", "sma_50": "sma_20"}
    )

    assert _actions(frame, MomentumStrategy(lookback=5, trend_window=20, threshold=0.05)) == [
        "HOLD",
        "BUY",
    ]
    assert _actions(frame, MomentumStrategy(lookback=5, trend_window=20, threshold=0.07)) == [
        "HOLD",
        "HOLD",
    ]
    with pytest.raises(ValueError, match="Missing strategy input columns: return_20, sma_50"):
        MomentumStrategy().generate_signals(frame)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"lookback": 0}, "lookback must be at least 1"),
        ({"trend_window": 1}, "trend window at least 2"),
        ({"threshold": -0.01}, "threshold must be at least 0"),
        ({"threshold": 1.0}, "threshold must be at least 0 and below 1"),
    ],
)
def test_invalid_settings_are_refused(arguments: dict[str, float], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        MomentumStrategy(**arguments)


def test_registry_builds_it_from_parameters_with_the_entry_level_in_percent() -> None:
    spec = get_strategy("momentum", "signals")

    assert spec.kind == "rule"
    assert spec.modes == {"single", "walk_forward", "signals"}
    assert spec.build() == MomentumStrategy(20, 50, 0.02)
    assert spec.build({"lookback": 5, "trend_window": "20", "entry_return_pct": 0}) == (
        MomentumStrategy(5, 20, 0.0)
    )
    assert spec.required_columns() == {"close", "return_20", "sma_50"}
    assert spec.required_columns({"lookback": 5}) == {"close", "return_5", "sma_50"}
    with pytest.raises(ValueError, match="entry_return_pct must be between 0.0 and 50.0"):
        spec.build({"entry_return_pct": 60})
    with pytest.raises(ValueError, match="lookback must be a whole number"):
        spec.build({"lookback": 2.5})


def test_backtest_rides_a_trend_and_exits_when_it_breaks() -> None:
    # A flat start, a steady 1%-a-bar climb, then a sharp fall.
    closes = [100.0 + (index % 2) for index in range(60)]
    closes += [closes[-1] * 1.01**step for step in range(1, 61)]
    closes += [closes[-1] * 0.97**step for step in range(1, 21)]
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
    featured = engineer_features(bars)

    strategy = MomentumStrategy()
    signals = strategy.generate_signals(featured)
    result = BacktestEngine(BacktestConfig()).run(featured, strategy)

    buys = [signal.timestamp for signal in signals if signal.action == "BUY"]
    climb_start = bars["timestamp"][60]
    peak = bars["timestamp"][bars["close"].idxmax()]
    # The flat start flips around its average, but no BUY comes until the climb.
    assert climb_start <= buys[0] < peak
    first_exit = next(s.timestamp for s in signals if s.action == "SELL" and s.timestamp > buys[0])
    assert first_exit > peak
    assert len(result.trades) == 1
    assert result.trades.iloc[0]["return_fraction"] > 0.2


@pytest.fixture
def client():
    with TestClient(create_app(Settings(app_env="test", enable_trading=False))) as test_client:
        yield test_client


def test_routes_run_it(client: TestClient) -> None:
    single = client.get(
        "/api/backtests/run",
        params={"symbol": "DEMO", "strategy_id": "momentum", "synthetic": True},
    )
    walk_forward = client.get(
        "/api/backtests/walk-forward",
        params={
            "symbol": "DEMO",
            "strategy_id": "momentum",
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
        params={"symbol": "DEMO", "strategy_id": "momentum", "synthetic": True},
    )

    assert single.status_code == 200, single.text
    assert single.json()["strategy_id"] == "momentum"
    assert list(single.json()["comparison"]) == ["moving_average", "buy_and_hold"]
    assert walk_forward.status_code == 200, walk_forward.text
    assert walk_forward.json()["strategy_id"] == "momentum"
    assert generated.status_code == 200, generated.text
    assert generated.json()["signals"]
    assert all(
        "-bar return" in signal["reason"] or "warm-up" in signal["reason"]
        for signal in generated.json()["signals"]
    )
