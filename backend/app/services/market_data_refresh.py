"""Daily refresh of the market data watchlist, and keeping the API's bars in step.

The worker calls :func:`refresh_watchlist` every minute. It syncs every watchlist
symbol once per completed NSE/BSE session (an hour after the close, when Yahoo
Finance has settled the bar) and records the outcome in Redis:

- ``STATE_KEY`` holds the last refreshed session and the last attempt's per-symbol
  results, which monitoring reads to raise staleness alerts.
- ``VERSIONS_KEY`` maps each symbol to when its stored bars last changed. The API
  polls it with :func:`reload_changed_symbols` and reloads only those symbols, so
  bars the worker writes reach the API without a restart.

Each refresh fetches the full history, so dividends and splits re-adjust earlier
prices. If no symbol could be refreshed, the next attempt waits ``RETRY_DELAY``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.datastructures import State
from trading.data.providers.base import MarketDataProvider
from trading.data.providers.yahoo import SETTLE_DELAY
from trading.market.trading_calendar import market_status

from app.repositories.market_data import MarketDataRepository
from app.services.market_bars import freshness, stored_bars
from app.services.market_data_sync import SymbolSyncResult, sync_symbol

logger = logging.getLogger(__name__)

STATE_KEY = "trading-agent:market-data:refresh"
VERSIONS_KEY = "trading-agent:market-data:versions"
LOCK_KEY = "trading-agent:market-data:refresh-lock"
LOCK_SECONDS = 30 * 60
RETRY_DELAY = timedelta(minutes=15)


def due_session(now: datetime) -> date:
    """The latest session a refresh at ``now`` can fetch."""
    return market_status(now - SETTLE_DELAY).last_completed_session


async def read_refresh_state(redis: Redis) -> dict[str, Any] | None:
    raw = await redis.get(STATE_KEY)
    return json.loads(raw) if raw else None


async def mark_symbols_changed(redis: Redis, symbols: list[str], stamp: str) -> None:
    if symbols:
        await redis.hset(VERSIONS_KEY, mapping={symbol: stamp for symbol in symbols})


async def refresh_watchlist(
    *,
    symbols: list[str],
    session_factory: async_sessionmaker[AsyncSession],
    provider_factory: Callable[[], MarketDataProvider],
    redis: Redis,
    now: datetime,
) -> dict[str, Any] | None:
    """Sync the watchlist if a completed session is due; return the recorded state.

    Returns None when nothing is due, a failed attempt is still waiting out its
    retry delay, or another worker holds the refresh lock.
    """
    if not symbols:
        return None
    session = due_session(now).isoformat()
    state = await read_refresh_state(redis) or {}
    if (state.get("session") or "") >= session:
        return None
    retry_at = state.get("retry_at")
    if state.get("attempted_session") == session and retry_at and now.isoformat() < retry_at:
        return None
    if not await redis.set(LOCK_KEY, now.isoformat(), nx=True, ex=LOCK_SECONDS):
        return None
    try:
        results, error = await _sync_all(symbols, session_factory, provider_factory)
        await mark_symbols_changed(
            redis, [result.symbol for result in results if result.stored], now.isoformat()
        )
        succeeded = any(result.ok for result in results) and error is None
        new_state = {
            "session": session if succeeded else state.get("session"),
            "attempted_session": session,
            "attempted_at": now.isoformat(),
            "succeeded": succeeded,
            "error": error,
            "retry_at": None if succeeded else (now + RETRY_DELAY).isoformat(),
            "symbols": [result.as_dict() for result in results],
        }
        await redis.set(STATE_KEY, json.dumps(new_state))
        return new_state
    finally:
        await redis.delete(LOCK_KEY)


async def _sync_all(
    symbols: list[str],
    session_factory: async_sessionmaker[AsyncSession],
    provider_factory: Callable[[], MarketDataProvider],
) -> tuple[list[SymbolSyncResult], str | None]:
    provider = provider_factory()
    source = str(getattr(provider, "data_source", "provider"))
    results: list[SymbolSyncResult] = []
    try:
        for symbol in symbols:
            results.append(await sync_symbol(session_factory, provider, symbol, source=source))
    except (SQLAlchemyError, OSError):
        # A refused connection surfaces as OSError, not as a SQLAlchemy error.
        logger.exception("watchlist refresh could not store bars")
        return results, "market data storage is unavailable"
    finally:
        close = getattr(provider, "close", None)
        if close is not None:
            close()
    if not any(result.ok for result in results):
        return results, "; ".join(f"{result.symbol}: {result.error}" for result in results)
    return results, None


async def reload_changed_symbols(
    state: State, redis: Redis, session_factory: async_sessionmaker[AsyncSession]
) -> list[str]:
    """Reload into the API's bar cache every symbol whose stored bars changed elsewhere."""
    versions: dict[str, str] = await redis.hgetall(VERSIONS_KEY)
    seen: dict[str, str] = state.market_data_versions
    changed = sorted(symbol for symbol, version in versions.items() if seen.get(symbol) != version)
    for symbol in changed:
        async with session_factory() as session:
            bars = await MarketDataRepository(session).list_symbol(symbol)
        if bars:
            state.market_data_store[symbol] = bars
        else:
            state.market_data_store.pop(symbol, None)
        seen[symbol] = versions[symbol]
    return changed


async def watchlist_report(
    state: State, watchlist: list[str], redis: Redis, now: datetime
) -> tuple[dict[str, Any], list[str]]:
    """The watchlist's freshness and last refresh, with an alert for each problem."""
    if not watchlist:
        report = {
            "status": "disabled",
            "watchlist": [],
            "due_session": None,
            "last_refresh": None,
            "symbols": [],
        }
        return report, []
    try:
        refresh = await read_refresh_state(redis)
        refresh_known = True
    except RedisError:
        logger.warning("could not read the watchlist refresh state", exc_info=True)
        refresh, refresh_known = None, False
    attempted = {item["symbol"]: item for item in (refresh or {}).get("symbols", [])}

    symbols: list[dict[str, Any]] = []
    alerts: list[str] = []
    for symbol in watchlist:
        bars = stored_bars(state, symbol)
        fresh = freshness(bars.records, now) if bars is not None else None
        result = attempted.get(symbol)
        symbols.append(
            {
                "symbol": symbol,
                "stored": bars is not None,
                "last_bar_date": fresh["last_bar_date"] if fresh else None,
                "sessions_behind": fresh["sessions_behind"] if fresh else None,
                "stale": fresh["stale"] if fresh else True,
                "refresh_status": result["status"] if result else None,
                "refresh_error": result["error"] if result else None,
            }
        )
        if fresh is None:
            alerts.append(f"No stored market data for watchlist symbol {symbol}.")
        elif fresh["stale"]:
            behind = fresh["sessions_behind"]
            alerts.append(
                f"Market data for {symbol} is {behind} session{'s' if behind != 1 else ''} "
                f"behind (last bar {fresh['last_bar_date']})."
            )
        if result and result["status"] != "synced":
            alerts.append(f"The last refresh of {symbol} failed: {result['error']}")
    if refresh and refresh.get("error"):
        alerts.append(f"The last watchlist refresh failed: {refresh['error']}")
    if not refresh_known:
        alerts.append("The watchlist refresh state is unavailable (Redis unreachable).")

    report = {
        "status": "warning" if alerts else "healthy",
        "watchlist": watchlist,
        "due_session": due_session(now).isoformat(),
        "last_refresh": None
        if refresh is None
        else {
            key: refresh.get(key)
            for key in ("session", "attempted_session", "attempted_at", "succeeded", "error")
        },
        "symbols": symbols,
    }
    return report, alerts
