import math

import numpy as np
import pandas as pd

TRADING_DAYS_PER_YEAR = 252.0
CALENDAR_DAYS_PER_YEAR = 365.0
NSE_SESSION = pd.Timedelta(hours=6, minutes=15)


def infer_periods_per_year(timestamps: pd.Series) -> float:
    """Estimate how many bars a year holds, to annualize per-bar returns.

    Pass the longest available history: a window of a few bars cannot show how
    many bars a trading day has or whether the market trades at weekends.
    """
    times = pd.DatetimeIndex(pd.to_datetime(timestamps, utc=True)).unique().sort_values()
    if len(times) < 2:
        return TRADING_DAYS_PER_YEAR
    dates = times.tz_convert("Asia/Kolkata").tz_localize(None).normalize()
    bars_by_date = pd.Series(1, index=dates).groupby(level=0).sum()
    gaps = times.to_series().diff().dropna()

    # The first and last dates may be cut off, so only the dates between count.
    complete = bars_by_date.iloc[1:-1]
    if len(complete):
        bars_per_day = float(complete.median())
    elif bars_by_date.max() > 1:
        # No complete day: assume an NSE session, unless more bars were seen.
        bars_per_day = float(max(math.ceil(NSE_SESSION / gaps.median()), bars_by_date.max()))
    else:
        bars_per_day = 1.0

    if bars_per_day <= 1:
        gap_days = gaps.median() / pd.Timedelta(days=1)
        # Weekends and holidays put up to four days between daily bars.
        if gap_days > 4:
            return 365.25 / gap_days
    round_the_clock = bars_per_day > 1 and bars_per_day * gaps.median() >= pd.Timedelta(hours=23)
    trades_weekends = _trades_weekends(bars_by_date.index, default=round_the_clock)
    return bars_per_day * (CALENDAR_DAYS_PER_YEAR if trades_weekends else TRADING_DAYS_PER_YEAR)


def _trades_weekends(dates: pd.DatetimeIndex, *, default: bool) -> bool:
    """Check for regular Saturday and Sunday bars, ignoring rare special sessions."""
    calendar = pd.date_range(dates[0], dates[-1], freq="D")
    for weekday in (5, 6):
        expected = int((calendar.weekday == weekday).sum())
        if expected == 0:
            return default
        if int((dates.weekday == weekday).sum()) < expected / 2:
            return False
    return True


def calculate_performance_metrics(
    equity_curve: pd.DataFrame,
    trades: pd.DataFrame,
    periods_per_year: float | None = None,
    turnover_value: float = 0.0,
) -> dict[str, float | int]:
    """Summarize a run; `periods_per_year` is inferred from its timestamps if omitted."""
    if equity_curve.empty:
        raise ValueError("equity_curve cannot be empty")
    if periods_per_year is None:
        periods_per_year = infer_periods_per_year(equity_curve["timestamp"])
    if periods_per_year <= 0:
        raise ValueError("periods_per_year must be positive")
    equity = pd.to_numeric(equity_curve["equity"], errors="raise")
    returns = equity.pct_change(fill_method=None).dropna()
    initial_equity = float(equity.iloc[0])
    final_equity = float(equity.iloc[-1])
    total_return = final_equity / initial_equity - 1

    duration_days = (
        pd.Timestamp(equity_curve["timestamp"].iloc[-1])
        - pd.Timestamp(equity_curve["timestamp"].iloc[0])
    ).total_seconds() / 86_400
    cagr = (
        (final_equity / initial_equity) ** (365.25 / duration_days) - 1
        if duration_days > 0 and final_equity > 0
        else 0.0
    )
    volatility = float(returns.std(ddof=1)) if len(returns) > 1 else 0.0
    sharpe = float(returns.mean() / volatility * math.sqrt(periods_per_year)) if volatility else 0.0
    downside = returns.clip(upper=0)
    downside_deviation = float(np.sqrt(np.mean(np.square(downside)))) if len(downside) else 0.0
    sortino = (
        float(returns.mean() / downside_deviation * math.sqrt(periods_per_year))
        if downside_deviation
        else 0.0
    )
    drawdown = equity / equity.cummax() - 1
    max_drawdown = float(drawdown.min())
    calmar = cagr / abs(max_drawdown) if max_drawdown < 0 else 0.0

    trade_pnl = pd.to_numeric(trades.get("pnl", pd.Series(dtype=float)), errors="raise")
    winners = trade_pnl[trade_pnl > 0]
    losers = trade_pnl[trade_pnl < 0]
    gross_profit = float(winners.sum())
    gross_loss = float(-losers.sum())
    profit_factor = gross_profit / gross_loss if gross_loss else (math.inf if gross_profit else 0.0)
    exposure = (pd.to_numeric(equity_curve["exposure"], errors="raise") / equity).mean()
    holding_periods = pd.to_numeric(trades.get("holding_bars", pd.Series(dtype=float)))
    average_equity = float(equity.mean())

    return {
        "total_return": total_return,
        "cagr": cagr,
        "sharpe_ratio": sharpe,
        "sortino_ratio": sortino,
        "periods_per_year": float(periods_per_year),
        "max_drawdown": max_drawdown,
        "calmar_ratio": calmar,
        "win_rate": float((trade_pnl > 0).mean()) if len(trade_pnl) else 0.0,
        "loss_rate": float((trade_pnl < 0).mean()) if len(trade_pnl) else 0.0,
        "profit_factor": profit_factor,
        "average_win": float(winners.mean()) if len(winners) else 0.0,
        "average_loss": float(losers.mean()) if len(losers) else 0.0,
        "expectancy": float(trade_pnl.mean()) if len(trade_pnl) else 0.0,
        "trade_count": int(len(trade_pnl)),
        "average_holding_bars": float(holding_periods.mean()) if len(holding_periods) else 0.0,
        "exposure": float(exposure),
        "turnover": float(turnover_value),
        "turnover_ratio": float(turnover_value / average_equity) if average_equity else 0.0,
    }


def calculate_monthly_returns(equity_curve: pd.DataFrame) -> dict[str, float]:
    if equity_curve.empty:
        return {}
    values = pd.to_numeric(equity_curve["equity"], errors="raise")
    timestamps = pd.to_datetime(equity_curve["timestamp"], utc=True, errors="raise")
    series = pd.Series(values.to_numpy(), index=timestamps).sort_index()
    first_timestamp = series.index[0]
    month_start = first_timestamp.replace(
        day=1, hour=0, minute=0, second=0, microsecond=0, nanosecond=0
    )
    baseline_time = month_start - pd.Timedelta(days=1)
    # The engine's first equity value is the starting capital before any return interval.
    series.loc[baseline_time] = float(values.iloc[0])
    month_ends = series.resample("ME").last().dropna()
    returns = month_ends.pct_change(fill_method=None).dropna()
    return {timestamp.strftime("%Y-%m"): float(value) for timestamp, value in returns.items()}


def calculate_trade_distribution(trades: pd.DataFrame) -> dict[str, object]:
    pnl = pd.to_numeric(trades.get("pnl", pd.Series(dtype=float)), errors="raise")
    holding = pd.to_numeric(trades.get("holding_bars", pd.Series(dtype=float)), errors="raise")
    return {
        "outcomes": {
            "wins": int((pnl > 0).sum()),
            "losses": int((pnl < 0).sum()),
            "breakeven": int((pnl == 0).sum()),
        },
        "holding_bars": {
            "1": int((holding <= 1).sum()),
            "2_to_5": int(holding.between(2, 5).sum()),
            "6_to_20": int(holding.between(6, 20).sum()),
            "over_20": int((holding > 20).sum()),
        },
    }
