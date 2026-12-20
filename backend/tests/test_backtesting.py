from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest
from trading.backtesting.costs import TransactionCosts
from trading.backtesting.engine import BacktestConfig, BacktestEngine
from trading.backtesting.metrics import calculate_performance_metrics, infer_periods_per_year
from trading.backtesting.walk_forward import WalkForwardConfig, run_walk_forward
from trading.data.synthetic import generate_synthetic_ohlcv
from trading.strategies.buy_hold import BuyAndHoldStrategy
from trading.strategies.moving_average import MovingAverageCrossoverStrategy


def _bars() -> pd.DataFrame:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    return pd.DataFrame(
        {
            "timestamp": [start + timedelta(days=index) for index in range(6)],
            "symbol": "DEMO",
            "open": [100, 100, 100, 120, 110, 105],
            "high": [101, 101, 111, 121, 111, 106],
            "low": [99, 99, 99, 109, 104, 104],
            "close": [100, 100, 110, 115, 105, 105],
            "volume": [1000] * 6,
            "sma_2": [0.5, 0.8, 2.0, 2.0, 1.0, 1.0],
            "sma_3": [1.0, 1.0, 1.0, 2.0, 2.0, 1.0],
        }
    )


def _engine(costs: TransactionCosts | None = None) -> BacktestEngine:
    return BacktestEngine(
        BacktestConfig(
            initial_cash=1_000,
            position_size_fraction=1,
            costs=costs
            if costs is not None
            else TransactionCosts(
                commission_rate=0,
                slippage_bps=0,
                spread_bps=0,
            ),
        )
    )


def test_backtest_fills_next_bar_open_and_closes_position() -> None:
    result = _engine().run(_bars(), MovingAverageCrossoverStrategy(2, 3))

    assert len(result.trades) == 1
    trade = result.trades.iloc[0]
    assert trade["entry_price"] == 120
    assert trade["exit_price"] == 105
    assert trade["holding_bars"] == 2
    assert result.open_position is None
    assert result.ending_cash == pytest.approx(875)
    assert result.ending_equity == pytest.approx(875)


def test_transaction_costs_use_adverse_fills_and_commissions() -> None:
    costs = TransactionCosts(commission_rate=0.001, slippage_bps=20, spread_bps=10)
    result = _engine(costs).run(_bars(), MovingAverageCrossoverStrategy(2, 3))
    trade = result.trades.iloc[0]

    assert trade["entry_price"] == pytest.approx(120.3)
    assert trade["exit_price"] == pytest.approx(104.7375)
    assert trade["entry_commission"] > 0
    assert trade["exit_commission"] > 0
    assert result.ending_cash < 875


def test_default_transaction_costs_are_not_frictionless() -> None:
    costs = TransactionCosts()

    assert costs.fill_price(100, "BUY") > 100
    assert costs.fill_price(100, "SELL") < 100
    assert costs.commission(100) > 0


def test_final_unclosed_position_is_marked_to_market() -> None:
    data = _bars().iloc[:4]
    result = _engine().run(data, MovingAverageCrossoverStrategy(2, 3))

    assert result.open_position is not None
    assert result.open_position.entry_time == data.iloc[3]["timestamp"].to_pydatetime()
    assert len(result.trades) == 0
    expected_equity = result.ending_cash + result.open_position.quantity * 115
    assert result.ending_equity == pytest.approx(expected_equity)


def test_stop_loss_exits_intrabar_with_conservative_stop_priority() -> None:
    bars = _bars()
    bars.loc[4, "high"] = 140.0
    result = BacktestEngine(
        BacktestConfig(
            initial_cash=1_000,
            costs=TransactionCosts(commission_rate=0, slippage_bps=0, spread_bps=0),
            stop_loss_fraction=0.1,
            take_profit_fraction=0.1,
        )
    ).run(bars, MovingAverageCrossoverStrategy(2, 3))

    trade = result.trades.iloc[0]
    assert trade["exit_reason"] == "stop_loss"
    assert trade["exit_price"] == pytest.approx(108.0)
    assert result.open_position is None


def test_take_profit_exits_at_limit_when_stop_is_not_touched() -> None:
    bars = _bars()
    bars.loc[4, "high"] = 140.0
    bars.loc[4, "low"] = 109.0
    bars.loc[4, "close"] = 130.0
    result = BacktestEngine(
        BacktestConfig(
            initial_cash=1_000,
            costs=TransactionCosts(commission_rate=0, slippage_bps=0, spread_bps=0),
            stop_loss_fraction=0.1,
            take_profit_fraction=0.1,
        )
    ).run(bars, MovingAverageCrossoverStrategy(2, 3))

    trade = result.trades.iloc[0]
    assert trade["exit_reason"] == "take_profit"
    assert trade["exit_price"] == pytest.approx(132.0)
    assert result.open_position is None


def test_stop_loss_uses_worse_open_when_price_gaps_through_stop() -> None:
    bars = _bars()
    bars.loc[4, "open"] = 100.0
    bars.loc[4, "high"] = 106.0
    bars.loc[4, "low"] = 95.0
    result = BacktestEngine(
        BacktestConfig(
            initial_cash=1_000,
            costs=TransactionCosts(commission_rate=0, slippage_bps=0, spread_bps=0),
            stop_loss_fraction=0.1,
        )
    ).run(bars, MovingAverageCrossoverStrategy(2, 3))

    trade = result.trades.iloc[0]
    assert trade["exit_reason"] == "stop_loss"
    assert trade["exit_price"] == pytest.approx(100.0)


def test_backtest_requires_one_symbol_and_valid_configuration() -> None:
    data = pd.concat([_bars(), _bars().assign(symbol="OTHER")], ignore_index=True)
    with pytest.raises(ValueError, match="exactly one symbol"):
        _engine().run(data, MovingAverageCrossoverStrategy(2, 3))
    with pytest.raises(ValueError, match="initial_cash"):
        BacktestConfig(initial_cash=0)
    with pytest.raises(ValueError, match="stop_loss_fraction"):
        BacktestConfig(stop_loss_fraction=0)
    with pytest.raises(ValueError, match="cannot be negative"):
        TransactionCosts(slippage_bps=-1)


def test_metrics_calculate_returns_drawdown_and_trade_statistics() -> None:
    result = _engine().run(_bars(), MovingAverageCrossoverStrategy(2, 3))
    metrics = calculate_performance_metrics(result.equity_curve, result.trades)

    assert metrics["total_return"] == pytest.approx(-0.125)
    assert metrics["trade_count"] == 1
    assert metrics["win_rate"] == 0
    assert metrics["max_drawdown"] == pytest.approx(-0.125)
    assert metrics["exposure"] > 0


def _session_bars(dates: pd.DatetimeIndex, start: str, count: int, freq: str, tz: str) -> pd.Series:
    """Build intraday timestamps for a market that opens at `start` on each date."""
    return pd.Series(
        [
            stamp
            for date in dates
            for stamp in pd.date_range(
                f"{date.date()} {start}", periods=count, freq=freq, tz=tz
            ).tz_convert("UTC")
        ]
    )


WEEKDAYS = pd.bdate_range("2024-01-01", "2024-03-29")
HOLIDAYS = pd.to_datetime(["2024-01-26", "2024-03-08", "2024-03-25"])
# NSE held special Saturday sessions on these dates.
SPECIAL_SATURDAYS = pd.to_datetime(["2024-01-20", "2024-03-02"])
NSE_DATES = WEEKDAYS.difference(HOLIDAYS).union(SPECIAL_SATURDAYS)


@pytest.mark.parametrize(
    ("timestamps", "expected"),
    [
        pytest.param(pd.Series(NSE_DATES.tz_localize("UTC")), 252, id="daily"),
        # Midnight IST is the previous day in UTC, so Monday looks like Sunday there.
        pytest.param(pd.Series(NSE_DATES.tz_localize("Asia/Kolkata")), 252, id="daily-ist"),
        pytest.param(
            _session_bars(NSE_DATES, "09:15", 7, "1h", "Asia/Kolkata"), 7 * 252, id="nse-hourly"
        ),
        pytest.param(
            _session_bars(NSE_DATES, "09:15", 25, "15min", "Asia/Kolkata"),
            25 * 252,
            id="nse-15-minute",
        ),
        # These sessions run past midnight in India.
        pytest.param(
            _session_bars(WEEKDAYS, "09:30", 7, "1h", "America/New_York"), 7 * 252, id="us-hourly"
        ),
        pytest.param(
            pd.Series(pd.date_range("2024-01-01", periods=300, freq="1h", tz="UTC")),
            24 * 365,
            id="round-the-clock-hourly",
        ),
        pytest.param(
            pd.Series(pd.date_range("2024-01-01", periods=90, freq="1h", tz="UTC")),
            24 * 365,
            id="round-the-clock-without-a-weekend",
        ),
        pytest.param(
            pd.Series(pd.date_range("2024-01-01", periods=60, freq="D", tz="UTC")),
            365,
            id="daily-including-weekends",
        ),
        pytest.param(
            pd.Series(pd.date_range("2024-01-05", periods=60, freq="7D", tz="UTC")),
            365.25 / 7,
            id="weekly",
        ),
        pytest.param(
            _session_bars(WEEKDAYS[:1], "09:15", 4, "1h", "Asia/Kolkata"),
            7 * 252,
            id="part-of-one-nse-day",
        ),
        pytest.param(pd.Series([pd.Timestamp("2024-01-01", tz="UTC")]), 252, id="single-bar"),
    ],
)
def test_periods_per_year_is_inferred_from_bar_timestamps(
    timestamps: pd.Series, expected: float
) -> None:
    assert infer_periods_per_year(timestamps) == pytest.approx(expected)


def test_sharpe_and_sortino_are_annualized_for_the_bar_size() -> None:
    equity = [100.0 + index * 0.1 + (index % 3) for index in range(len(NSE_DATES) * 7)]

    def metrics(timestamps: pd.Series) -> dict[str, float | int]:
        values = equity[: len(timestamps)]
        curve = pd.DataFrame({"timestamp": timestamps, "equity": values, "exposure": 0.0})
        return calculate_performance_metrics(curve, pd.DataFrame())

    hourly = _session_bars(NSE_DATES, "09:15", 7, "1h", "Asia/Kolkata")
    inferred = metrics(hourly)
    as_daily = calculate_performance_metrics(
        pd.DataFrame({"timestamp": hourly, "equity": equity, "exposure": 0.0}),
        pd.DataFrame(),
        periods_per_year=252,
    )

    assert inferred["periods_per_year"] == 7 * 252
    for ratio in ("sharpe_ratio", "sortino_ratio"):
        assert as_daily[ratio] > 0
        assert inferred[ratio] == pytest.approx(as_daily[ratio] * 7**0.5)
    assert metrics(pd.Series(NSE_DATES.tz_localize("UTC")))["periods_per_year"] == 252


def test_walk_forward_folds_shorter_than_a_day_use_the_full_history() -> None:
    result = run_walk_forward(
        generate_synthetic_ohlcv(periods=300),
        lambda training, validation: BuyAndHoldStrategy(),
        config=WalkForwardConfig(
            training_window=100, validation_window=10, test_window=10, step_size=50
        ),
    )

    for fold in result.folds:
        assert fold.metrics["periods_per_year"] == 24 * 365
        assert fold.comparison["buy_and_hold"]["periods_per_year"] == 24 * 365
