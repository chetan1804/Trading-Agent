"""Copy daily bars from a market data provider into PostgreSQL.

A sync replaces the symbol's stored bars in the fetched window with the provider's
bars in one transaction. Re-syncing therefore picks up dividend and split
adjustments, which change all earlier adjusted prices, and drops stale bars from
any other source in that window. Bars outside the window are kept.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from trading.data.providers.base import (
    MarketDataError,
    MarketDataNotFoundError,
    MarketDataProvider,
    MarketDataUnavailableError,
)
from trading.market.trading_calendar import IST

from app.repositories.market_data import MarketDataRepository


@dataclass(frozen=True)
class SymbolSyncResult:
    symbol: str
    # synced | not_found | unavailable | failed
    status: str
    source: str
    stored: int = 0
    previously_stored: int = 0
    first_date: str | None = None
    last_date: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "synced"

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


async def sync_symbol(
    session_factory: async_sessionmaker[AsyncSession],
    provider: MarketDataProvider,
    symbol: str,
    *,
    source: str,
    start: date | None = None,
    end: date | None = None,
) -> SymbolSyncResult:
    """Fetch ``symbol``'s daily bars from ``start`` to ``end`` (IST dates) and store them.

    Provider failures come back as a result; storage errors are raised.
    """
    try:
        frame = await asyncio.to_thread(
            provider.get_historical_data, symbol, _ist_midnight(start), _ist_midnight(end)
        )
    except MarketDataNotFoundError as error:
        return SymbolSyncResult(symbol, "not_found", source, error=str(error))
    except MarketDataUnavailableError as error:
        return SymbolSyncResult(symbol, "unavailable", source, error=str(error))
    except (MarketDataError, ValueError) as error:
        return SymbolSyncResult(symbol, "failed", source, error=str(error))

    if frame.empty:
        return SymbolSyncResult(symbol, "synced", source)
    bars = [
        {
            "symbol": symbol,
            "timestamp": row.timestamp.to_pydatetime(),
            "open": float(row.open),
            "high": float(row.high),
            "low": float(row.low),
            "close": float(row.close),
            "volume": int(row.volume),
        }
        for row in frame.itertuples(index=False)
    ]
    first_date = bars[0]["timestamp"].astimezone(IST).date()
    last_date = bars[-1]["timestamp"].astimezone(IST).date()
    window_start = _ist_midnight(start or first_date)
    window_end = _ist_midnight((end or last_date) + timedelta(days=1))
    async with session_factory() as session:
        previously_stored = await MarketDataRepository(session).replace_range(
            symbol, bars, start=window_start, end=window_end, source=source
        )
    return SymbolSyncResult(
        symbol,
        "synced",
        source,
        stored=len(bars),
        previously_stored=previously_stored,
        first_date=first_date.isoformat(),
        last_date=last_date.isoformat(),
    )


def _ist_midnight(day: date | None) -> datetime | None:
    return None if day is None else datetime.combine(day, time(), tzinfo=IST)
