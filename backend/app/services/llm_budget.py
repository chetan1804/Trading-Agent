"""The daily LLM spending cap, counted from the audit log.

Each request that uses the LLM records its estimated cost on its own audit log
entry (``llm_cost_usd``). Before a call, today's total is summed from the log;
at or over ``LLM_DAILY_BUDGET_USD`` the call is not made and the caller uses its
rule-based path. The day starts at midnight India time, like the market day.

The check runs before each call, so calls already in flight are not counted and
the total can pass the cap by about one call's cost. If today's spend cannot be
read, no call is made: the cap fails closed.
"""

from __future__ import annotations

import logging
from datetime import datetime, time
from typing import Any

from fastapi import Request
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import State
from trading.market.trading_calendar import IST

from app.config import Settings
from app.repositories.audit_logs import AuditLogRepository

logger = logging.getLogger(__name__)


def budget_day_start(now: datetime) -> datetime:
    """Midnight India time at the start of ``now``'s day, as an aware datetime."""
    return datetime.combine(now.astimezone(IST).date(), time.min, tzinfo=IST)


async def spent_today(state: State, now: datetime) -> float:
    """Estimated LLM cost recorded since today's start. Raises when it cannot be read."""
    start = budget_day_start(now)
    if state.app_env == "test":
        return sum(
            float(event.get("llm_cost_usd") or 0.0)
            for event in state.audit_events
            if datetime.fromisoformat(event["created_at"]) >= start
        )
    async with state.database_session_factory() as session:
        return await AuditLogRepository(session).llm_spend_since(start)


async def budget_block_reason(state: State, settings: Settings, now: datetime) -> str | None:
    """Why the LLM may not be called now, or None when it may."""
    budget = settings.llm_daily_budget_usd
    try:
        spent = await spent_today(state, now)
    except (SQLAlchemyError, OSError) as error:
        logger.warning("llm spend unreadable, not calling the LLM: %s", type(error).__name__)
        return "today's LLM spend could not be read"
    if spent >= budget:
        logger.info("llm daily budget reached: spent %.4f of %.2f USD", spent, budget)
        return f"today's LLM budget of ${budget:.2f} is used (${spent:.4f} spent)"
    return None


def record_llm_use(request: Request, purpose: str, generation: dict[str, Any]) -> None:
    """Put an LLM call's details and cost on this request's audit log entry."""
    if generation.get("llm_status") == "disabled":
        return
    request.state.audit_details = {"llm": {"purpose": purpose, **generation}}
    request.state.audit_llm_cost_usd = float(generation.get("cost_usd") or 0.0)
    if generation.get("llm_status") == "refused":
        logger.warning(
            "llm %s refused: category=%s request_id=%s",
            purpose,
            generation.get("refusal_category"),
            generation.get("request_id"),
        )
