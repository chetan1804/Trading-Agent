"""Where strategy schedules are kept: Postgres, or memory in test mode and without a database.

A schedule says which strategy, with which parameters, runs on which symbol after
each daily market data refresh. Saving one places no orders; the scheduled run
(added separately) sends its signals through the risk checks like any other run.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.exc import IntegrityError
from starlette.datastructures import State

from app.repositories.strategy_schedules import StrategyScheduleRepository


class DuplicateScheduleError(Exception):
    """A schedule for this symbol and strategy already exists."""


def _memory(state: State) -> dict[str, dict[str, Any]] | None:
    """The in-memory store, or None when Postgres holds the schedules."""
    if getattr(state, "app_env", "") != "test" and getattr(state, "database_session_factory", None):
        return None
    if not hasattr(state, "strategy_schedules"):
        state.strategy_schedules = {}
    return state.strategy_schedules


async def list_schedules(state: State) -> list[dict[str, Any]]:
    memory = _memory(state)
    if memory is not None:
        return sorted(memory.values(), key=lambda s: (s["symbol"], s["strategy_id"]))
    async with state.database_session_factory() as session:
        return await StrategyScheduleRepository(session).list_all()


async def get_schedule(state: State, schedule_id: str) -> dict[str, Any] | None:
    memory = _memory(state)
    if memory is not None:
        return memory.get(schedule_id)
    async with state.database_session_factory() as session:
        return await StrategyScheduleRepository(session).get(schedule_id)


async def count_schedules(state: State) -> int:
    memory = _memory(state)
    if memory is not None:
        return len(memory)
    async with state.database_session_factory() as session:
        return await StrategyScheduleRepository(session).count()


async def add_schedule(state: State, schedule: dict[str, Any]) -> None:
    """Save a new schedule. Raises DuplicateScheduleError for a repeated symbol and strategy."""
    memory = _memory(state)
    if memory is not None:
        if any(
            s["symbol"] == schedule["symbol"] and s["strategy_id"] == schedule["strategy_id"]
            for s in memory.values()
        ):
            raise DuplicateScheduleError
        memory[schedule["id"]] = schedule
        return
    async with state.database_session_factory() as session:
        repository = StrategyScheduleRepository(session)
        if await repository.find(schedule["symbol"], schedule["strategy_id"]) is not None:
            raise DuplicateScheduleError
        try:
            await repository.add(schedule)
        except IntegrityError as error:
            # Two requests raced past the check; the unique constraint caught the second.
            raise DuplicateScheduleError from error


async def update_schedule(state: State, schedule_id: str, changes: dict[str, Any]) -> None:
    memory = _memory(state)
    if memory is not None:
        memory[schedule_id].update(changes)
        return
    async with state.database_session_factory() as session:
        await StrategyScheduleRepository(session).update(schedule_id, changes)


async def delete_schedule(state: State, schedule_id: str) -> bool:
    memory = _memory(state)
    if memory is not None:
        return memory.pop(schedule_id, None) is not None
    async with state.database_session_factory() as session:
        return await StrategyScheduleRepository(session).delete(schedule_id)
