"""Stored data for research briefs: recent bars, indicators computed from them, and news.

Everything here is read from this platform's own storage (bars synced from Yahoo
Finance or ingested, news posted to the ingest endpoint); nothing is fetched.
Stored bars are delayed end-of-day data, and the summary says how many completed
sessions they are behind so the brief can say when they are stale.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Literal

import pandas as pd
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import State
from trading.features.feature_pipeline import engineer_features

from app.repositories.news import NewsRepository
from app.services.market_bars import MarketBars, current_time, stored_bars

logger = logging.getLogger(__name__)

# Enough for the 50-bar indicators and a one-year (about 250 session) range.
MAX_BARS = 300
RANGE_SESSIONS = 250
NEWS_LIMIT = 10

NewsStatus = Literal["ok", "none_stored", "unavailable"]


@dataclass(frozen=True)
class StoredContext:
    """What storage holds for one symbol. ``market`` is None when no bars are stored."""

    market: dict[str, Any] | None = None
    labels: dict[str, Any] | None = None
    news: list[dict[str, Any]] = field(default_factory=list)
    news_status: NewsStatus = "unavailable"

    def data_used(self) -> dict[str, object]:
        return {
            "stored_data": True,
            "market_data": self.labels,
            "stored_bars": self.market["bar_count"] if self.market else 0,
            "stored_news": len(self.news),
            "news_status": self.news_status,
        }


def market_summary(bars: MarketBars) -> dict[str, Any]:
    """Price action and indicators as of the last stored bar. Only finite values are kept."""
    frame = MarketBars(bars.symbol, bars.source, bars.records[-MAX_BARS:]).frame()
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
    frame = frame.sort_values("timestamp").reset_index(drop=True)
    features = engineer_features(frame)
    latest = features.iloc[-1]
    closes = features["close"].astype(float)
    volumes = features["volume"].astype(float)
    recent = features.tail(RANGE_SESSIONS)

    def change(sessions: int) -> float | None:
        if len(closes) <= sessions or closes.iloc[-1 - sessions] == 0:
            return None
        return (closes.iloc[-1] / closes.iloc[-1 - sessions] - 1) * 100

    def date(value: Any) -> str:
        return pd.Timestamp(value).date().isoformat()

    volatility = latest.get("rolling_volatility_20")
    values = {
        "last_close": closes.iloc[-1],
        "change_1d_pct": change(1),
        "return_5d_pct": change(5),
        "return_20d_pct": change(20),
        "range_high": recent["high"].astype(float).max(),
        "range_low": recent["low"].astype(float).min(),
        "volume": volumes.iloc[-1],
        "avg_volume_20": volumes.tail(20).mean() if len(volumes) >= 20 else None,
        "rsi_14": latest.get("rsi_14"),
        "sma_20": latest.get("sma_20"),
        "sma_50": latest.get("sma_50"),
        "ema_20": latest.get("ema_20"),
        "macd_line": latest.get("macd_line"),
        "atr_14": latest.get("atr_14"),
        # Standard deviation of daily returns, in percent.
        "volatility_20_pct": volatility * 100 if _is_finite(volatility) else None,
    }
    summary: dict[str, Any] = {
        key: float(value) for key, value in values.items() if _is_finite(value)
    }
    summary.update(
        symbol=bars.symbol,
        bar_count=len(features),
        range_sessions=len(recent),
        first_bar_date=date(features["timestamp"].iloc[0]),
        last_bar_date=date(latest["timestamp"]),
    )
    return summary


def _is_finite(value: Any) -> bool:
    try:
        return value is not None and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


async def load_stored_context(state: State, symbol: str) -> StoredContext:
    """Stored bars, their indicators and recent news for ``symbol``."""
    market = labels = None
    bars = stored_bars(state, symbol)
    if bars is not None:
        market = market_summary(bars)
        labels = bars.labels(current_time(state))

    news: list[dict[str, Any]] = []
    news_status: NewsStatus = "unavailable"
    session_factory = getattr(state, "database_session_factory", None)
    if session_factory is not None:
        try:
            async with session_factory() as session:
                news = await NewsRepository(session).list_recent(symbol, NEWS_LIMIT)
            news_status = "ok" if news else "none_stored"
        except (SQLAlchemyError, OSError) as error:
            # Research still works from the bars and the caller's inputs.
            logger.warning("stored news unavailable for research: %s", type(error).__name__)
    return StoredContext(market=market, labels=labels, news=news, news_status=news_status)
