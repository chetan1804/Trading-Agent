"""Strategy schedules: list, add, change and remove which strategies run after each refresh.

Saving a schedule places no orders. Scheduled runs send their signals through the
same risk checks as POST /api/strategies/run, and nothing runs while trading is
disabled.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.strategy_parameters import resolve_parameters, strategy_spec
from app.api.symbols import SymbolParam
from app.services.market_bars import current_time
from app.services.strategy_runs import run_schedules
from app.services.strategy_schedules import (
    DuplicateScheduleError,
    add_schedule,
    count_schedules,
    delete_schedule,
    get_schedule,
    list_schedules,
    update_schedule,
)

router = APIRouter(prefix="/api", tags=["strategy schedules"])

MAX_SCHEDULES = 50


class ScheduleCreate(BaseModel):
    symbol: SymbolParam
    strategy_id: str = Field(..., min_length=1, max_length=64)
    parameters: dict[str, object] = Field(default_factory=dict, max_length=20)
    stop_loss_fraction: float = Field(default=0.02, gt=0, lt=1)
    # Sell at this fraction above the entry close; omit for no take-profit.
    take_profit_fraction: float | None = Field(default=None, gt=0, le=1)
    enabled: bool = True


class ScheduleRunRequest(BaseModel):
    # Only these symbols' schedules; omit to run every enabled schedule.
    symbols: list[SymbolParam] | None = Field(default=None, max_length=MAX_SCHEDULES)


class ScheduleUpdate(BaseModel):
    parameters: dict[str, object] | None = Field(default=None, max_length=20)
    stop_loss_fraction: float | None = Field(default=None, gt=0, lt=1)
    # Send null to remove the take-profit.
    take_profit_fraction: float | None = Field(default=None, gt=0, le=1)
    enabled: bool | None = None


def _with_notes(request: Request, schedule: dict[str, object]) -> dict[str, object]:
    """The schedule, plus whether the daily refresh keeps its symbol's bars current."""
    in_watchlist = schedule["symbol"] in request.app.state.settings.watchlist
    return {
        **schedule,
        "in_watchlist": in_watchlist,
        "note": None
        if in_watchlist
        else (
            "This symbol is not in MARKET_DATA_WATCHLIST, so the daily refresh will not "
            "update its bars; add it there or sync it yourself."
        ),
    }


async def _existing(request: Request, schedule_id: str) -> dict[str, object]:
    schedule = await get_schedule(request.app.state, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail=f"no strategy schedule {schedule_id}")
    return schedule


@router.get("/strategy-schedules")
async def list_strategy_schedules(request: Request) -> dict[str, object]:
    schedules = [_with_notes(request, s) for s in await list_schedules(request.app.state)]
    return {
        "count": len(schedules),
        "schedules": schedules,
        "trading_enabled": request.app.state.settings.enable_trading,
    }


@router.post("/strategy-schedules", status_code=201)
async def create_strategy_schedule(body: ScheduleCreate, request: Request) -> dict[str, object]:
    spec = strategy_spec(body.strategy_id, "signals")
    parameters = resolve_parameters(spec, body.parameters)
    if await count_schedules(request.app.state) >= MAX_SCHEDULES:
        raise HTTPException(status_code=422, detail=f"at most {MAX_SCHEDULES} schedules")
    now = current_time(request.app.state).isoformat()
    schedule: dict[str, object] = {
        "id": str(uuid.uuid4()),
        "symbol": body.symbol.strip().upper(),
        "strategy_id": spec.id,
        "parameters": dict(parameters),
        "stop_loss_fraction": body.stop_loss_fraction,
        "take_profit_fraction": body.take_profit_fraction,
        "enabled": body.enabled,
        "created_at": now,
        "updated_at": now,
    }
    try:
        await add_schedule(request.app.state, schedule)
    except DuplicateScheduleError:
        raise HTTPException(
            status_code=409,
            detail=f"{schedule['symbol']} already has a {spec.id} schedule; change that one",
        ) from None
    return _with_notes(request, schedule)


@router.post("/strategy-schedules/run")
async def run_strategy_schedules(
    request: Request, body: ScheduleRunRequest | None = None
) -> dict[str, object]:
    """Run the enabled schedules now, as the daily refresh does. Nothing runs while
    trading is disabled; a bar already decided stages nothing new."""
    symbols = None
    if body is not None and body.symbols is not None:
        symbols = [symbol.strip().upper() for symbol in body.symbols]
    return await run_schedules(request.app.state, symbols=symbols, trigger="manual")


@router.patch("/strategy-schedules/{schedule_id}")
async def update_strategy_schedule(
    schedule_id: str, body: ScheduleUpdate, request: Request
) -> dict[str, object]:
    schedule = await _existing(request, schedule_id)
    changes: dict[str, object] = {}
    if body.parameters is not None:
        spec = strategy_spec(str(schedule["strategy_id"]), "signals")
        changes["parameters"] = dict(resolve_parameters(spec, body.parameters))
    if body.stop_loss_fraction is not None:
        changes["stop_loss_fraction"] = body.stop_loss_fraction
    if "take_profit_fraction" in body.model_fields_set:
        changes["take_profit_fraction"] = body.take_profit_fraction
    if body.enabled is not None:
        changes["enabled"] = body.enabled
    if changes:
        changes["updated_at"] = current_time(request.app.state).isoformat()
        await update_schedule(request.app.state, schedule_id, changes)
    return _with_notes(request, await _existing(request, schedule_id))


@router.delete("/strategy-schedules/{schedule_id}", status_code=204)
async def delete_strategy_schedule(schedule_id: str, request: Request) -> Response:
    if not await delete_schedule(request.app.state, schedule_id):
        raise HTTPException(status_code=404, detail=f"no strategy schedule {schedule_id}")
    return Response(status_code=204)
