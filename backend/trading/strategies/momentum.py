from dataclasses import dataclass

import pandas as pd

from trading.strategies.base import SignalAction, TradingSignal


@dataclass(frozen=True)
class MomentumStrategy:
    """Ride strong rises in an uptrend; step aside when either one fades.

    The rate of change is the close's return over ``lookback`` bars; the trend
    filter is the close against its ``trend_window``-bar simple moving average.

    - Entry condition: rate of change above ``threshold`` (a fraction, 0.02 = 2%)
      and the close above the trend average. A BUY is signalled on the bar where
      this becomes true.
    - Exit condition: rate of change below zero or the close below the trend
      average. A SELL is signalled on the bar where this becomes true.

    Entry needs more than exit undoes, so a return hovering around zero does not
    flip the position on every bar. A signal on one bar is acted on no earlier
    than the next bar's open.
    """

    lookback: int = 20
    trend_window: int = 50
    threshold: float = 0.02

    def __post_init__(self) -> None:
        if self.lookback < 1 or self.trend_window < 2:
            raise ValueError("momentum lookback must be at least 1 and trend window at least 2")
        if not 0 <= self.threshold < 1:
            raise ValueError("momentum threshold must be at least 0 and below 1")

    @property
    def strategy_id(self) -> str:
        return f"momentum_{self.lookback}_{self.trend_window}_{self.threshold:g}"

    @property
    def return_column(self) -> str:
        return f"return_{self.lookback}"

    @property
    def trend_column(self) -> str:
        return f"sma_{self.trend_window}"

    def generate_signals(self, market_data: pd.DataFrame) -> list[TradingSignal]:
        roc_column, trend_column = self.return_column, self.trend_column
        required_columns = {"timestamp", "symbol", "close", roc_column, trend_column}
        missing_columns = sorted(required_columns.difference(market_data.columns))
        if missing_columns:
            raise ValueError(f"Missing strategy input columns: {', '.join(missing_columns)}")

        data = market_data.copy()
        data["timestamp"] = pd.to_datetime(data["timestamp"], utc=True, errors="coerce")
        if data["timestamp"].isna().any():
            raise ValueError("Strategy input contains invalid timestamps")
        for column in ("close", roc_column, trend_column):
            data[column] = pd.to_numeric(data[column], errors="coerce")
        data = data.sort_values(["symbol", "timestamp"], kind="stable")

        signals: list[TradingSignal] = []
        for symbol, group in data.groupby("symbol", sort=False):
            # None means "unknown" (warm-up or missing data): a change from
            # unknown is not a change, so it never triggers a signal.
            was_entry: bool | None = None
            was_exit: bool | None = None
            for row in group.itertuples(index=False):
                close = row.close
                roc = getattr(row, roc_column)
                trend = getattr(row, trend_column)
                action: SignalAction = "HOLD"
                if pd.isna(close) or pd.isna(roc) or pd.isna(trend):
                    is_entry = is_exit = None
                    reason = "Momentum warm-up is incomplete."
                else:
                    is_entry = bool(roc > self.threshold and close > trend)
                    is_exit = bool(roc < 0 or close < trend)
                    summary = (
                        f"{self.lookback}-bar return {roc:+.1%}, close "
                        f"{'above' if close > trend else 'at or below'} SMA {self.trend_window}"
                    )
                    if is_entry and was_entry is False:
                        action = "BUY"
                        reason = (
                            f"{summary}: return rose above {self.threshold:.1%} in an uptrend; "
                            "evaluate execution no earlier than the next bar."
                        )
                    elif is_exit and was_exit is False:
                        action = "SELL"
                        reason = (
                            f"{summary}: momentum or trend faded; evaluate execution no "
                            "earlier than the next bar."
                        )
                    else:
                        reason = f"{summary}; no change."

                signals.append(
                    TradingSignal(
                        symbol=str(symbol),
                        timestamp=row.timestamp.to_pydatetime(),
                        action=action,
                        confidence=1.0 if action != "HOLD" else 0.0,
                        reason=reason,
                        strategy_id=self.strategy_id,
                    )
                )
                was_entry, was_exit = is_entry, is_exit
        return signals
