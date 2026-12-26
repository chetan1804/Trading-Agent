"""The background worker: runs queued jobs and refreshes the market data watchlist.

Configured from the environment, not from the API's settings:

- ``REDIS_URL``: the job queue and refresh state.
- ``DATABASE_URL``: where refreshed bars are stored.
- ``MARKET_DATA_WATCHLIST``: comma-separated .NS/.BO symbols; empty disables the refresh.
- ``LOG_LEVEL``.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from trading.data.providers.base import MarketDataProvider
from trading.data.providers.yahoo import YahooFinanceProvider
from trading.jobs.service import execute_job
from trading.jobs.store import RedisJobStore
from trading.market.symbols import parse_watchlist

from app.core.logging import configure_logging
from app.services.market_data_refresh import refresh_watchlist

logger = logging.getLogger(__name__)

REFRESH_CHECK_SECONDS = 60


async def run_jobs(store: RedisJobStore) -> None:
    while True:
        item = await store.claim()
        if item is None:
            continue
        job_id = str(item["id"])
        await store.set_running(job_id)
        try:
            # In a thread, so a long job does not hold up the watchlist refresh.
            result = await asyncio.to_thread(execute_job, item["payload"])
            await store.set_succeeded(job_id, result)
        except (TypeError, ValueError, OverflowError) as error:
            await store.set_failed(job_id, str(error))


async def run_market_data_refresh(
    *,
    watchlist: list[str],
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
    provider_factory: Callable[[], MarketDataProvider] = YahooFinanceProvider,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    interval_seconds: float = REFRESH_CHECK_SECONDS,
    max_checks: int | None = None,
) -> None:
    """Check every ``interval_seconds`` whether a refresh is due, and run it."""
    checks = 0
    while max_checks is None or checks < max_checks:
        checks += 1
        try:
            state = await refresh_watchlist(
                symbols=watchlist,
                session_factory=session_factory,
                provider_factory=provider_factory,
                redis=redis,
                now=clock(),
            )
        except RedisError:
            logger.warning("watchlist refresh skipped: Redis is unavailable", exc_info=True)
        except Exception:
            logger.exception("watchlist refresh failed unexpectedly")
        else:
            if state is not None:
                synced = sum(item["status"] == "synced" for item in state["symbols"])
                log = logger.info if state["succeeded"] else logger.warning
                log(
                    "watchlist refresh for %s: %d of %d symbols synced%s",
                    state["attempted_session"],
                    synced,
                    len(watchlist),
                    f"; {state['error']}" if state["error"] else "",
                )
        if max_checks is None or checks < max_checks:
            await asyncio.sleep(interval_seconds)


async def main() -> None:
    configure_logging(os.getenv("LOG_LEVEL", "INFO"))
    watchlist = parse_watchlist(os.getenv("MARKET_DATA_WATCHLIST", ""))
    redis = Redis.from_url(
        os.getenv("REDIS_URL", "redis://localhost:56379/0"),
        decode_responses=True,
    )
    engine = create_async_engine(
        os.getenv("DATABASE_URL", "postgresql+asyncpg://trading:trading@localhost:55432/trading")
    )
    tasks = [asyncio.create_task(run_jobs(RedisJobStore(redis)))]
    if watchlist:
        logger.info("refreshing %d watchlist symbols after each session", len(watchlist))
        tasks.append(
            asyncio.create_task(
                run_market_data_refresh(
                    watchlist=watchlist,
                    session_factory=async_sessionmaker(engine, expire_on_commit=False),
                    redis=redis,
                )
            )
        )
    else:
        logger.info("MARKET_DATA_WATCHLIST is empty: no daily market data refresh")
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await redis.aclose()
        await engine.dispose()
