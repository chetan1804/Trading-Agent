"""Save paper broker changes made by a market bar, for routes and background work alike."""

from __future__ import annotations

from datetime import datetime

from starlette.datastructures import State
from trading.broker.order import Execution, Order
from trading.broker.paper_broker import PaperBroker

from app.repositories.paper_equity import PaperEquityRepository
from app.repositories.paper_executions import PaperExecutionRepository
from app.repositories.paper_orders import PaperOrderRepository
from app.repositories.paper_portfolio import PaperPortfolioRepository


async def save_market_update(
    state: State,
    orders: list[Order],
    executions: list[Execution],
    broker: PaperBroker,
    symbol: str,
    timestamp: datetime,
) -> None:
    """Save the orders and fills a bar changed, an equity point and the account, in one commit."""
    equity_key = f"market:{symbol.strip().upper()}:{timestamp.isoformat()}"
    async with state.database_session_factory() as session:
        repository = PaperOrderRepository(session)
        for order in orders:
            await repository.save(order, commit=False)
        execution_repository = PaperExecutionRepository(session)
        for execution in executions:
            await execution_repository.save(execution, commit=False)
        equity_repository = PaperEquityRepository(session)
        await equity_repository.record(equity_key, broker, captured_at=timestamp, commit=False)
        await PaperPortfolioRepository(session).save(broker.snapshot_state(), commit=False)
        await session.commit()
    state.paper_equity_history = equity_repository.cache_daily_snapshot(
        getattr(state, "paper_equity_history", []),
        equity_key,
        broker,
        captured_at=timestamp,
    )
