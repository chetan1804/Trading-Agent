from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import StrategyScheduleRecord

FIELDS = (
    "id",
    "symbol",
    "strategy_id",
    "parameters",
    "stop_loss_fraction",
    "take_profit_fraction",
    "enabled",
    "created_at",
    "updated_at",
)


class StrategyScheduleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_all(self) -> list[dict[str, object]]:
        result = await self.session.execute(
            select(StrategyScheduleRecord).order_by(
                StrategyScheduleRecord.symbol, StrategyScheduleRecord.strategy_id
            )
        )
        return [self._serialize(row) for row in result.scalars()]

    async def get(self, schedule_id: str) -> dict[str, object] | None:
        row = await self.session.get(StrategyScheduleRecord, schedule_id)
        return None if row is None else self._serialize(row)

    async def find(self, symbol: str, strategy_id: str) -> dict[str, object] | None:
        result = await self.session.execute(
            select(StrategyScheduleRecord).where(
                StrategyScheduleRecord.symbol == symbol,
                StrategyScheduleRecord.strategy_id == strategy_id,
            )
        )
        row = result.scalar_one_or_none()
        return None if row is None else self._serialize(row)

    async def count(self) -> int:
        result = await self.session.execute(select(StrategyScheduleRecord.id))
        return len(result.all())

    async def add(self, schedule: dict[str, object]) -> None:
        values = {key: schedule[key] for key in FIELDS}
        for key in ("created_at", "updated_at"):
            values[key] = datetime.fromisoformat(str(values[key]))
        self.session.add(StrategyScheduleRecord(**values))
        await self.session.commit()

    async def update(self, schedule_id: str, changes: dict[str, object]) -> None:
        row = await self.session.get(StrategyScheduleRecord, schedule_id)
        if row is None:
            return
        for key, value in changes.items():
            if key == "updated_at":
                value = datetime.fromisoformat(str(value))
            setattr(row, key, value)
        await self.session.commit()

    async def delete(self, schedule_id: str) -> bool:
        row = await self.session.get(StrategyScheduleRecord, schedule_id)
        if row is None:
            return False
        await self.session.delete(row)
        await self.session.commit()
        return True

    @staticmethod
    def _serialize(row: StrategyScheduleRecord) -> dict[str, object]:
        return {
            "id": row.id,
            "symbol": row.symbol,
            "strategy_id": row.strategy_id,
            "parameters": dict(row.parameters),
            "stop_loss_fraction": row.stop_loss_fraction,
            "take_profit_fraction": row.take_profit_fraction,
            "enabled": row.enabled,
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat(),
        }
