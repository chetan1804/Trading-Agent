"""The one place API routes get OHLCV bars from.

Routes use the bars stored for a symbol (synced from Yahoo Finance or posted to
the ingest endpoint). Synthetic bars are used only when the caller asks for them
with ``synthetic=true``; they are never a silent fallback. Every response built
from these bars says where they came from, that they are delayed end-of-day data
rather than live prices, and how many completed sessions they are behind.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pandas as pd
from fastapi import HTTPException
from starlette.datastructures import State
from trading.data.providers.yahoo import SETTLE_DELAY
from trading.data.synthetic import generate_synthetic_ohlcv
from trading.market.trading_calendar import IST, market_status, trading_days_between

SYNTHETIC = "synthetic"


class NoStoredBarsError(HTTPException):
    def __init__(self, symbol: str) -> None:
        super().__init__(
            status_code=404,
            detail=(
                f"no stored market data for {symbol}: sync it with POST /api/market-data/sync "
                "or ingest bars, or pass synthetic=true for illustrative sample data"
            ),
        )


@dataclass(frozen=True)
class MarketBars:
    symbol: str
    # "yahoo", "ingest", several joined with "+", or "synthetic"
    source: str
    records: list[dict[str, object]]

    @property
    def synthetic(self) -> bool:
        return self.source == SYNTHETIC

    def frame(self) -> pd.DataFrame:
        """The bars as a DataFrame with a symbol column, ready for feature engineering."""
        frame = pd.DataFrame(self.records).drop(columns=["source"], errors="ignore")
        frame["symbol"] = self.symbol
        return frame

    def labels(self, now: datetime) -> dict[str, object]:
        """``data_source``, ``delayed`` and ``freshness`` fields for a response."""
        return {
            "data_source": self.source,
            "delayed": not self.synthetic,
            "freshness": None if self.synthetic else freshness(self.records, now),
        }


def current_time(state: State) -> datetime:
    """Now, from ``state.clock`` when tests set one."""
    clock = getattr(state, "clock", None)
    return clock() if clock is not None else datetime.now(UTC)


def stored_bars(state: State, symbol: str) -> MarketBars | None:
    records = list(getattr(state, "market_data_store", {}).get(symbol, []))
    if not records:
        return None
    sources = sorted({str(record.get("source", "ingest")) for record in records})
    return MarketBars(symbol, "+".join(sources), records)


def load_bars(state: State, symbol: str, *, synthetic: bool, synthetic_periods: int) -> MarketBars:
    """Stored bars for ``symbol``, or synthetic sample bars when asked for.

    Raises a 404 when nothing is stored and synthetic data was not requested.
    """
    if synthetic:
        return synthetic_bars(symbol, synthetic_periods)
    bars = stored_bars(state, symbol)
    if bars is None:
        raise NoStoredBarsError(symbol)
    return bars


def synthetic_bars(symbol: str, periods: int) -> MarketBars:
    samples = generate_synthetic_ohlcv(symbol=symbol, periods=max(periods, 1), seed=7)
    records = [
        {
            "timestamp": row["timestamp"].isoformat(),
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": int(row["volume"]),
        }
        for row in samples.to_dict(orient="records")
    ]
    return MarketBars(symbol, SYNTHETIC, records)


def freshness(records: list[dict[str, object]], now: datetime) -> dict[str, object]:
    """How far the last stored bar is behind the last completed NSE/BSE session.

    A session counts as completed once Yahoo Finance has settled it, an hour after
    the close, matching when a sync can first fetch it.
    """
    last_bar_at = pd.Timestamp(records[-1]["timestamp"]).tz_convert("UTC").to_pydatetime()
    last_bar_date = last_bar_at.astimezone(IST).date()
    expected = market_status(now - SETTLE_DELAY).last_completed_session
    behind = sum(1 for _ in trading_days_between(last_bar_date + timedelta(days=1), expected))
    return {
        "last_bar_at": last_bar_at.isoformat(),
        "last_bar_date": last_bar_date.isoformat(),
        "last_completed_session": expected.isoformat(),
        "sessions_behind": behind,
        "stale": behind > 0,
    }
