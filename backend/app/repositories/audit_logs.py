from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLogRecord


class AuditLogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def save(self, event: dict[str, object]) -> None:
        self.session.add(AuditLogRecord(**event))
        await self.session.commit()

    async def list_recent(self, limit: int = 100) -> list[dict[str, object]]:
        result = await self.session.execute(
            select(AuditLogRecord).order_by(AuditLogRecord.created_at.desc()).limit(limit)
        )
        return [
            {
                "id": row.id,
                "request_id": row.request_id,
                "actor": row.actor,
                "method": row.method,
                "path": row.path,
                "status_code": row.status_code,
                "created_at": row.created_at.isoformat(),
                "details": row.details,
                "llm_cost_usd": row.llm_cost_usd,
            }
            for row in result.scalars()
        ]

    async def llm_spend_since(self, start: datetime) -> float:
        """Estimated LLM cost recorded since ``start``, in US dollars."""
        result = await self.session.execute(
            select(func.coalesce(func.sum(AuditLogRecord.llm_cost_usd), 0.0)).where(
                AuditLogRecord.created_at >= start
            )
        )
        return float(result.scalar_one())
