from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AutomationRunRecord


class AutomationRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, run: dict[str, object]) -> None:
        values = dict(run)
        for key in ("started_at", "finished_at"):
            values[key] = datetime.fromisoformat(str(values[key]))
        self.session.add(AutomationRunRecord(**values))
        await self.session.commit()

    async def get(self, run_id: str) -> dict[str, object] | None:
        row = await self.session.get(AutomationRunRecord, run_id)
        return None if row is None else self._serialize(row)

    async def list_recent(self, *, kind: str | None, limit: int) -> list[dict[str, object]]:
        query = select(AutomationRunRecord)
        if kind is not None:
            query = query.where(AutomationRunRecord.kind == kind)
        query = query.order_by(
            AutomationRunRecord.started_at.desc(), AutomationRunRecord.id.desc()
        ).limit(limit)
        result = await self.session.execute(query)
        return [self._serialize(row) for row in result.scalars()]

    @staticmethod
    def _serialize(row: AutomationRunRecord) -> dict[str, object]:
        return {
            "id": row.id,
            "kind": row.kind,
            "trigger": row.trigger,
            "status": row.status,
            "reason": row.reason,
            "started_at": row.started_at.isoformat(),
            "finished_at": row.finished_at.isoformat(),
            "symbols": list(row.symbols),
            "summary": dict(row.summary),
            "details": list(row.details),
        }
