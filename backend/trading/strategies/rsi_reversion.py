from dataclasses import dataclass

import pandas as pd

from trading.strategies.base import SignalAction, TradingSignal


@dataclass(frozen=True)
class RsiMeanReversionStrategy:
    """Buy when RSI recovers from oversold; sell when it becomes overbought.

    A BUY is signalled on the bar where RSI crosses up through ``oversold``
    (previous bar below it, this bar at or above it), so the entry waits for the
    selling to ease instead of catching a falling price. A SELL is signalled on
    the bar where RSI crosses up through ``overbought``. Like every strategy here,
    a signal on one bar is acted on no earlier than the next bar's open.
    """

    window: int = 14
    oversold: float = 30.0
    overbought: float = 70.0

    def __post_init__(self) -> None:
        if self.window < 2:
            raise ValueError("RSI window must be at least 2")
        if not 0 < self.oversold < self.overbought < 100:
            raise ValueError("RSI levels must satisfy 0 < oversold < overbought < 100")

    @property
    def strategy_id(self) -> str:
        return f"rsi_reversion_{self.window}_{self.oversold:g}_{self.overbought:g}"

    @property
    def column(self) -> str:
        return f"rsi_{self.window}"

    def generate_signals(self, market_data: pd.DataFrame) -> list[TradingSignal]:
        column = self.column
        required_columns = {"timestamp", "symbol", column}
        missing_columns = sorted(required_columns.difference(market_data.columns))
        if missing_columns:
            raise ValueError(f"Missing strategy input columns: {', '.join(missing_columns)}")

        data = market_data.copy()
        data["timestamp"] = pd.to_datetime(data["timestamp"], utc=True, errors="coerce")
        if data["timestamp"].isna().any():
            raise ValueError("Strategy input contains invalid timestamps")
        data[column] = pd.to_numeric(data[column], errors="coerce")
        data = data.sort_values(["symbol", "timestamp"], kind="stable")

        signals: list[TradingSignal] = []
        for symbol, group in data.groupby("symbol", sort=False):
            previous: float | None = None
            for row in group.itertuples(index=False):
                current = getattr(row, column)
                action: SignalAction = "HOLD"
                if pd.isna(current):
                    reason = "RSI warm-up is incomplete."
                elif previous is None:
                    reason = "Waiting for a previous RSI value."
                elif previous < self.oversold <= current:
                    action = "BUY"
                    reason = (
                        f"RSI {self.window} crossed up through {self.oversold:g} "
                        f"({previous:.1f} to {current:.1f}); evaluate execution no earlier "
                        "than the next bar."
                    )
                elif previous <= self.overbought < current:
                    action = "SELL"
                    reason = (
                        f"RSI {self.window} rose above {self.overbought:g} "
                        f"({previous:.1f} to {current:.1f}); evaluate execution no earlier "
                        "than the next bar."
                    )
                else:
                    reason = f"RSI {self.window} at {current:.1f}; no level crossed."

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
                previous = None if pd.isna(current) else float(current)
        return signals
