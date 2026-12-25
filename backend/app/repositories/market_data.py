from collections import defaultdict
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import MarketBar

_BATCH_SIZE = 1_000
_UPDATED_COLUMNS = ("open", "high", "low", "close", "volume", "source", "stored_at")


class MarketDataRepository:
    """Persist and retrieve OHLCV bars using symbol/timestamp as the natural key."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def upsert_many(self, bars: list[dict[str, object]], *, source: str = "ingest") -> None:
        if not bars:
            return
        await self._upsert(bars, source=source)
        await self.session.commit()

    async def replace_range(
        self,
        symbol: str,
        bars: list[dict[str, object]],
        *,
        start: datetime,
        end: datetime,
        source: str,
    ) -> int:
        """Make ``bars`` the symbol's only bars in ``[start, end)``, in one transaction.

        Returns how many bars the window held before.
        """
        previous = await self.session.scalar(
            select(func.count()).select_from(MarketBar).where(_in_window(symbol, start, end))
        )
        await self.session.execute(delete(MarketBar).where(_in_window(symbol, start, end)))
        await self._upsert(bars, source=source)
        await self.session.commit()
        return int(previous or 0)

    async def list_all(self) -> dict[str, list[dict[str, object]]]:
        result = await self.session.execute(
            select(MarketBar).order_by(MarketBar.symbol, MarketBar.timestamp)
        )
        grouped: dict[str, list[dict[str, object]]] = defaultdict(list)
        for bar in result.scalars():
            grouped[bar.symbol].append(_record(bar))
        return dict(grouped)

    async def list_symbol(self, symbol: str) -> list[dict[str, object]]:
        result = await self.session.execute(
            select(MarketBar).where(MarketBar.symbol == symbol).order_by(MarketBar.timestamp)
        )
        return [_record(bar) for bar in result.scalars()]

    async def _upsert(self, bars: list[dict[str, object]], *, source: str) -> None:
        stored_at = datetime.now(UTC)
        rows = [{**bar, "source": source, "stored_at": stored_at} for bar in bars]
        for offset in range(0, len(rows), _BATCH_SIZE):
            statement = insert(MarketBar).values(rows[offset : offset + _BATCH_SIZE])
            statement = statement.on_conflict_do_update(
                index_elements=[MarketBar.symbol, MarketBar.timestamp],
                set_={column: getattr(statement.excluded, column) for column in _UPDATED_COLUMNS},
            )
            await self.session.execute(statement)


def _in_window(symbol: str, start: datetime, end: datetime):
    return (
        (MarketBar.symbol == symbol) & (MarketBar.timestamp >= start) & (MarketBar.timestamp < end)
    )


def _record(bar: MarketBar) -> dict[str, object]:
    timestamp = bar.timestamp
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    return {
        "timestamp": timestamp.isoformat(),
        "open": float(bar.open),
        "high": float(bar.high),
        "low": float(bar.low),
        "close": float(bar.close),
        "volume": int(bar.volume),
        "source": bar.source,
    }
