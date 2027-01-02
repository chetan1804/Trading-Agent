"""Run history: a record of each scheduled strategy run and automatic fill pass.

Every pass is recorded, whether a refresh or a manual call started it, including
skipped ones, so the history shows when automation ran and what it did. Records
live in Postgres, or in memory in test mode and without a database. Failing to
record a pass is logged and never undoes or fails the pass itself.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from starlette.datastructures import State

from app.repositories.automation_runs import AutomationRunRepository

logger = logging.getLogger(__name__)

KINDS = ("schedules", "fills")
# Test mode keeps only the most recent records.
MEMORY_LIMIT = 500


def _memory(state: State) -> dict[str, dict[str, Any]] | None:
    """The in-memory store, or None when Postgres holds the history."""
    if getattr(state, "app_env", "") != "test" and getattr(state, "database_session_factory", None):
        return None
    if not hasattr(state, "automation_runs"):
        state.automation_runs = {}
    return state.automation_runs


def _summarize(kind: str, result: dict[str, Any]) -> tuple[list[str], dict[str, int], list]:
    """The symbols a pass covered, its counts, and its per-item results."""
    if kind == "schedules":
        runs = list(result["runs"])
        summary = {
            "schedules": len(runs),
            "new_decisions": sum(1 for r in runs if r.get("new_decision")),
            "orders_staged": sum(1 for r in runs if r.get("new_decision") and r.get("order_id")),
            "errors": sum(1 for r in runs if r["status"] == "error"),
        }
        return sorted({str(r["symbol"]) for r in runs}), summary, runs
    items = list(result["symbols"])
    bars = [bar for item in items for bar in item["bars"]]
    summary = {
        "symbols": len(items),
        "bars": len(bars),
        "fills": sum(len(bar["fills"]) for bar in bars),
        "cancelled": sum(len(bar["cancelled"]) for bar in bars),
        "errors": sum(1 for item in items if item["status"] == "error"),
    }
    return [str(item["symbol"]) for item in items], summary, items


async def record_run(state: State, kind: str, result: dict[str, Any]) -> str | None:
    """Save a finished pass; return its id, or None if it could not be saved."""
    symbols, summary, details = _summarize(kind, result)
    record = {
        "id": str(uuid.uuid4()),
        "kind": kind,
        "trigger": result["trigger"],
        "status": result["status"],
        "reason": result.get("reason"),
        "started_at": result["started_at"],
        "finished_at": datetime.now(UTC).isoformat(),
        "symbols": symbols,
        "summary": summary,
        "details": details,
    }
    try:
        memory = _memory(state)
        if memory is not None:
            memory[record["id"]] = record
            while len(memory) > MEMORY_LIMIT:
                memory.pop(next(iter(memory)))
        else:
            async with state.database_session_factory() as session:
                await AutomationRunRepository(session).add(record)
    except Exception:
        logger.exception("could not record the %s run", kind)
        return None
    return str(record["id"])


async def list_runs(state: State, *, kind: str | None, limit: int) -> list[dict[str, Any]]:
    """The most recent passes, newest first."""
    memory = _memory(state)
    if memory is not None:
        runs = [
            (r["started_at"], order, r)
            for order, r in enumerate(memory.values())
            if kind is None or r["kind"] == kind
        ]
        runs.sort(key=lambda item: item[:2], reverse=True)
        return [r for _, _, r in runs[:limit]]
    async with state.database_session_factory() as session:
        return await AutomationRunRepository(session).list_recent(kind=kind, limit=limit)


async def get_run(state: State, run_id: str) -> dict[str, Any] | None:
    memory = _memory(state)
    if memory is not None:
        return memory.get(run_id)
    async with state.database_session_factory() as session:
        return await AutomationRunRepository(session).get(run_id)
