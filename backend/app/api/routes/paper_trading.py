from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field, model_validator
from trading.broker.order import Execution, Order
from trading.broker.paper_broker import FillBlockedByRisk, PaperBroker
from trading.portfolio.manager import PortfolioManager

from app.core.security import require_api_key
from app.repositories.paper_equity import PaperEquityRepository
from app.repositories.paper_executions import PaperExecutionRepository
from app.repositories.paper_orders import PaperOrderRepository
from app.repositories.paper_portfolio import PaperPortfolioRepository

router = APIRouter(prefix="/api", tags=["paper-trading"])


async def _save_order(request: Request, order: Order) -> None:
    session_factory = getattr(request.app.state, "database_session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="paper order storage is unavailable")
    async with session_factory() as session:
        await PaperOrderRepository(session).save(order)


async def _save_fill_state(
    request: Request,
    orders: list[Order],
    executions: list[Execution],
    broker: PaperBroker,
    new_executions: list[Execution],
) -> None:
    session_factory = getattr(request.app.state, "database_session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="paper trading storage is unavailable")
    async with session_factory() as session:
        order_repository = PaperOrderRepository(session)
        for order in orders:
            await order_repository.save(order, commit=False)
        execution_repository = PaperExecutionRepository(session)
        for execution in executions:
            await execution_repository.save(execution, commit=False)
        equity_repository = PaperEquityRepository(session)
        for execution in new_executions:
            await equity_repository.record(
                f"execution:{execution.id}",
                broker,
                captured_at=execution.executed_at,
                commit=False,
            )
        await PaperPortfolioRepository(session).save(broker.snapshot_state(), commit=False)
        await session.commit()
    history = getattr(request.app.state, "paper_equity_history", [])
    for execution in new_executions:
        history = equity_repository.cache_daily_snapshot(
            history,
            f"execution:{execution.id}",
            broker,
            captured_at=execution.executed_at,
        )
    request.app.state.paper_equity_history = history


async def _save_market_update(
    request: Request,
    orders: list[Order],
    executions: list[Execution],
    broker: PaperBroker,
    symbol: str,
    timestamp: datetime,
) -> None:
    session_factory = getattr(request.app.state, "database_session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="paper trading storage is unavailable")
    async with session_factory() as session:
        repository = PaperOrderRepository(session)
        for order in orders:
            await repository.save(order, commit=False)
        execution_repository = PaperExecutionRepository(session)
        for execution in executions:
            await execution_repository.save(execution, commit=False)
        equity_repository = PaperEquityRepository(session)
        await equity_repository.record(
            f"market:{symbol.strip().upper()}:{timestamp.isoformat()}",
            broker,
            captured_at=timestamp,
            commit=False,
        )
        await PaperPortfolioRepository(session).save(broker.snapshot_state(), commit=False)
        await session.commit()
    history = getattr(request.app.state, "paper_equity_history", [])
    history = equity_repository.cache_daily_snapshot(
        history,
        f"market:{symbol.strip().upper()}:{timestamp.isoformat()}",
        broker,
        captured_at=timestamp,
    )
    request.app.state.paper_equity_history = history


class PaperTradeRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=32)
    side: str = Field(..., pattern="^(BUY|SELL)$")
    quantity: float = Field(..., gt=0, allow_inf_nan=False)
    order_type: str = Field(default="MARKET", pattern="^(MARKET|LIMIT|STOP)$")
    limit_price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # Trigger price; only for STOP orders.
    stop_price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    # Planned exit for a buy, used for risk sizing.
    stop_loss_price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    oco_group: str | None = Field(default=None, min_length=1, max_length=64)
    reduce_only: bool = False


class PaperFillRequest(BaseModel):
    price: float = Field(..., gt=0, allow_inf_nan=False)
    quantity: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class PaperMarketBarRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=32)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    open: float = Field(..., gt=0, allow_inf_nan=False)
    high: float = Field(..., gt=0, allow_inf_nan=False)
    low: float = Field(..., gt=0, allow_inf_nan=False)
    close: float = Field(..., gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_bar(self) -> PaperMarketBarRequest:
        if self.timestamp.tzinfo is None:
            self.timestamp = self.timestamp.replace(tzinfo=UTC)
        else:
            self.timestamp = self.timestamp.astimezone(UTC)
        if self.high < max(self.open, self.close):
            raise ValueError("high must be greater than or equal to open and close")
        if self.low > min(self.open, self.close) or self.low > self.high:
            raise ValueError("low must be less than or equal to open, close, and high")
        return self


def _serialize_order(order: Order) -> dict[str, object]:
    return {
        "id": order.id,
        "symbol": order.symbol,
        "side": order.side,
        "quantity": order.quantity,
        "status": order.status.value,
        "order_type": order.order_type,
        "filled_quantity": order.filled_quantity,
        "avg_fill_price": order.avg_fill_price,
        "limit_price": order.limit_price,
        "stop_price": order.stop_price,
        "stop_loss_price": order.stop_loss_price,
        "oco_group": order.oco_group,
        "reduce_only": order.reduce_only,
        "parent_order_id": order.parent_order_id,
        "rejection_reason": order.rejection_reason,
        "idempotency_key": order.idempotency_key,
        "created_at": order.created_at.isoformat(),
    }


def _serialize_execution(execution: Execution) -> dict[str, object]:
    return {
        "id": execution.id,
        "order_id": execution.order_id,
        "symbol": execution.symbol,
        "side": execution.side,
        "quantity": execution.quantity,
        "price": execution.price,
        "fees": execution.fees,
        "realized_pnl": execution.realized_pnl,
        "executed_at": execution.executed_at.isoformat(),
        "idempotency_key": execution.idempotency_key,
    }


@router.post("/paper-trading/orders")
async def create_paper_trade(
    request: Request,
    payload: PaperTradeRequest,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", min_length=8, max_length=128
    ),
    _auth: None = Depends(require_api_key),
) -> dict[str, object]:
    lock = getattr(request.app.state, "paper_order_lock", None)
    if lock is None:
        return await _create_paper_trade(request, payload, idempotency_key)
    async with lock:
        return await _create_paper_trade(request, payload, idempotency_key)


async def _create_paper_trade(
    request: Request,
    payload: PaperTradeRequest,
    idempotency_key: str | None,
) -> dict[str, object]:
    broker = getattr(request.app.state, "paper_broker", None)
    if broker is None:
        raise HTTPException(status_code=500, detail="paper broker is not initialized")
    if payload.reduce_only and payload.side != "SELL":
        raise HTTPException(status_code=422, detail="reduce_only orders must use side SELL")

    symbol = payload.symbol.strip().upper()
    if not symbol:
        raise HTTPException(status_code=422, detail="symbol cannot be blank")
    store = getattr(request.app.state, "market_data_store", {})
    stored_bars = store.get(symbol, [])
    market_price = payload.limit_price
    if market_price is None and stored_bars:
        market_price = float(stored_bars[-1]["close"])
    if market_price is None or market_price <= 0:
        raise HTTPException(
            status_code=422,
            detail="a positive limit price or an ingested market price is required",
        )

    try:
        order = broker.create_order(
            symbol=symbol,
            side=payload.side,
            quantity=float(payload.quantity),
            order_type=payload.order_type,
            limit_price=payload.limit_price,
            stop_price=payload.stop_price,
            stop_loss_price=payload.stop_loss_price,
            oco_group=payload.oco_group,
            reduce_only=payload.reduce_only,
            idempotency_key=idempotency_key,
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if order.status.value != "NEW":
        await _save_order(request, order)
        return _serialize_order(order)
    broker.submit_order(
        order,
        market_price=market_price,
        timestamp=datetime.now(UTC),
    )
    await _save_order(request, order)

    return _serialize_order(order)


@router.post("/paper-trading/orders/{order_id}/cancel")
async def cancel_paper_trade(
    request: Request, order_id: str, _auth: None = Depends(require_api_key)
) -> dict[str, object]:
    broker = getattr(request.app.state, "paper_broker", None)
    if broker is None:
        raise HTTPException(status_code=500, detail="paper broker is not initialized")
    try:
        order = broker.cancel_order(order_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="paper order not found") from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    await _save_order(request, order)
    return _serialize_order(order)


@router.post("/paper-trading/orders/{order_id}/fill")
async def fill_paper_trade(
    request: Request,
    order_id: str,
    payload: PaperFillRequest,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", min_length=8, max_length=128
    ),
    _auth: None = Depends(require_api_key),
) -> dict[str, object]:
    broker = getattr(request.app.state, "paper_broker", None)
    if broker is None:
        raise HTTPException(status_code=500, detail="paper broker is not initialized")
    previous_execution_ids = {execution.id for execution in broker.executions}
    try:
        order = broker.fill_order(
            order_id,
            price=payload.price,
            quantity=payload.quantity,
            idempotency_key=idempotency_key,
        )
    except KeyError as error:
        raise HTTPException(status_code=404, detail="paper order not found") from error
    except FillBlockedByRisk as error:
        # The broker cancelled the order; keep the database in step before reporting.
        await _save_order(request, error.order)
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    executions = broker.executions_for_orders({order.id})
    new_executions = [
        execution for execution in executions if execution.id not in previous_execution_ids
    ]
    related_orders = broker.take_related_order_changes()
    await _save_fill_state(request, [order, *related_orders], executions, broker, new_executions)
    portfolio = PortfolioManager.from_broker(broker).snapshot()
    execution = (
        broker.execution_by_idempotency_key(idempotency_key)
        if idempotency_key is not None
        else executions[-1]
        if executions
        else None
    )
    return {
        "order": _serialize_order(order),
        "execution": _serialize_execution(execution) if execution is not None else None,
        # Protective stops created or enlarged, and sells reduced or cancelled.
        "related_orders": [_serialize_order(related) for related in related_orders],
        "portfolio": portfolio,
    }


@router.post("/paper-trading/market-update")
async def process_paper_market_update(
    request: Request,
    payload: PaperMarketBarRequest,
    _auth: None = Depends(require_api_key),
) -> dict[str, object]:
    broker = getattr(request.app.state, "paper_broker", None)
    if broker is None:
        raise HTTPException(status_code=500, detail="paper broker is not initialized")
    lock = getattr(request.app.state, "paper_order_lock", None)
    if lock is None:
        return await _process_paper_market_update(request, payload, broker)
    async with lock:
        return await _process_paper_market_update(request, payload, broker)


async def _process_paper_market_update(
    request: Request,
    payload: PaperMarketBarRequest,
    broker: PaperBroker,
) -> dict[str, object]:
    try:
        match = broker.process_market_bar(
            symbol=payload.symbol,
            open_price=payload.open,
            high=payload.high,
            low=payload.low,
            close=payload.close,
            timestamp=payload.timestamp,
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    related_orders = broker.take_related_order_changes()
    changed_orders = list(
        {
            order.id: order
            for order in [*match.triggered_orders, *match.cancelled_orders, *related_orders]
        }.values()
    )
    executions = broker.executions_for_orders({order.id for order in match.triggered_orders})
    await _save_market_update(
        request,
        changed_orders,
        executions,
        broker,
        symbol=payload.symbol,
        timestamp=payload.timestamp,
    )
    portfolio = PortfolioManager.from_broker(broker).snapshot()
    return {
        "symbol": payload.symbol.strip().upper(),
        "timestamp": payload.timestamp.isoformat(),
        "triggered_count": len(match.triggered_orders),
        "cancelled_count": len(match.cancelled_orders),
        "orders": [_serialize_order(order) for order in match.triggered_orders],
        "cancelled_orders": [_serialize_order(order) for order in match.cancelled_orders],
        "related_orders": [_serialize_order(order) for order in related_orders],
        "executions": [_serialize_execution(execution) for execution in executions],
        "portfolio": portfolio,
    }


@router.get("/paper-trading/orders")
async def list_paper_trades(
    request: Request, _auth: None = Depends(require_api_key)
) -> dict[str, object]:
    broker = getattr(request.app.state, "paper_broker", None)
    if broker is None:
        raise HTTPException(status_code=500, detail="paper broker is not initialized")

    orders = [_serialize_order(order) for order in broker.list_orders()]
    return {"count": len(orders), "orders": orders}


@router.get("/paper-trading/executions")
async def list_paper_executions(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    _auth: None = Depends(require_api_key),
) -> dict[str, object]:
    broker = getattr(request.app.state, "paper_broker", None)
    if broker is None:
        raise HTTPException(status_code=500, detail="paper broker is not initialized")
    executions = list(reversed(broker.list_executions(limit=limit)))
    return {
        "count": len(executions),
        "executions": [_serialize_execution(execution) for execution in executions],
    }
