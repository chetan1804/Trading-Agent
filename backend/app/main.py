import asyncio
import contextlib
import hashlib
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from trading.broker.paper_broker import PaperBroker
from trading.data.providers.yahoo import YahooFinanceProvider
from trading.jobs.store import InMemoryJobStore, RedisJobStore
from trading.risk.limits import RiskLimits
from trading.risk.manager import RiskManager
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.api.routes.agents import router as agents_router
from app.api.routes.ai import router as ai_router
from app.api.routes.audit import router as audit_router
from app.api.routes.automation_runs import router as automation_runs_router
from app.api.routes.backtests import router as backtests_router
from app.api.routes.broker import router as broker_router
from app.api.routes.dashboard import router as dashboard_router
from app.api.routes.deployment import router as deployment_router
from app.api.routes.features import router as features_router
from app.api.routes.health import router as health_router
from app.api.routes.jobs import router as jobs_router
from app.api.routes.market_data import router as market_data_router
from app.api.routes.ml import router as ml_router
from app.api.routes.monitoring import router as monitoring_router
from app.api.routes.news import router as news_router
from app.api.routes.paper_trading import router as paper_trading_router
from app.api.routes.performance import router as performance_router
from app.api.routes.portfolio import router as portfolio_router
from app.api.routes.risk import router as risk_router
from app.api.routes.schedules import router as schedules_router
from app.api.routes.strategies import router as strategies_router
from app.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.security import require_api_key
from app.repositories.audit_logs import AuditLogRepository
from app.repositories.market_data import MarketDataRepository
from app.repositories.paper_equity import PaperEquityRepository
from app.repositories.paper_executions import PaperExecutionRepository
from app.repositories.paper_orders import PaperOrderRepository
from app.repositories.paper_portfolio import PaperPortfolioRepository
from app.services.llm import build_llm_client
from app.services.market_data_refresh import VERSIONS_KEY, reload_changed_symbols
from app.services.paper_fills import fill_from_stored_bars
from app.services.strategy_runs import run_schedules

logger = logging.getLogger(__name__)

MARKET_DATA_POLL_SECONDS = 60

_RATE_LIMIT_SCRIPT = """
local limit = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local max_count = 0
local retry_after = window
for _, key in ipairs(KEYS) do
    local count = redis.call('INCR', key)
    if count == 1 then
        redis.call('EXPIRE', key, window)
    end
    local ttl = redis.call('TTL', key)
    if count > max_count then
        max_count = count
        retry_after = ttl
    end
end
return {max_count, retry_after}
"""


def _build_risk_manager(settings: Settings) -> RiskManager:
    return RiskManager(
        limits=RiskLimits(
            risk_per_trade=settings.risk_per_trade,
            max_position_fraction=settings.max_position_fraction,
            max_portfolio_exposure_fraction=settings.max_portfolio_exposure_fraction,
            max_open_positions=settings.max_open_positions,
            max_daily_loss_fraction=settings.max_daily_loss_fraction,
            max_drawdown_fraction=settings.max_drawdown_fraction,
            cooldown_seconds=settings.symbol_cooldown_seconds,
        ),
        enabled=settings.enable_trading,
    )


async def _poll_market_data_versions(application: FastAPI) -> None:
    """Reload symbols whose stored bars another process (the worker) changed."""
    while True:
        await asyncio.sleep(MARKET_DATA_POLL_SECONDS)
        try:
            changed = await reload_changed_symbols(
                application.state,
                application.state.redis_client,
                application.state.database_session_factory,
            )
        except (RedisError, SQLAlchemyError, OSError):
            logger.warning("could not check for changed market data", exc_info=True)
            continue
        except Exception:
            # Keep polling: a dead poller would leave the API serving old bars.
            logger.exception("market data poll failed unexpectedly")
            continue
        if changed:
            logger.info("reloaded market data for %s", ", ".join(changed))
            # Fill what earlier closes staged before deciding on the new close, so a
            # new decision can never fill on the bar that produced it.
            await _fill_orders_after_refresh(application, changed)
            await _run_schedules_after_refresh(application, changed)


async def _fill_orders_after_refresh(application: FastAPI, symbols: list[str]) -> None:
    """Fill staged paper orders and check stops against the bars just refreshed."""
    try:
        result = await fill_from_stored_bars(application.state, symbols=symbols, trigger="refresh")
    except Exception:
        # A failure must not stop the poller; unsaved bars are retried next time.
        logger.exception("automatic paper fills failed")
        return
    if result["status"] == "skipped":
        logger.info("automatic paper fills skipped: %s", result["reason"])
        return
    for item in result["symbols"]:
        if item["error"]:
            logger.warning("automatic fills for %s stopped: %s", item["symbol"], item["error"])
        for bar in item["bars"]:
            for fill in bar["fills"]:
                logger.info(
                    "filled %s %s %s at %.2f (%s)",
                    fill["side"],
                    fill["quantity"],
                    item["symbol"],
                    fill["price"],
                    fill["reason"],
                )


async def _run_schedules_after_refresh(application: FastAPI, symbols: list[str]) -> None:
    """Run the enabled strategy schedules for symbols whose bars were just refreshed."""
    try:
        result = await run_schedules(application.state, symbols=symbols, trigger="refresh")
    except Exception:
        # A failed run must not stop the poller; the next refresh tries again.
        logger.exception("scheduled strategy runs failed")
        return
    if result["status"] == "skipped":
        logger.info("scheduled strategy runs skipped: %s", result["reason"])
        return
    for run in result["runs"]:
        if run["status"] == "ran":
            logger.info(
                "scheduled %s on %s: %s, %s%s",
                run["strategy_id"],
                run["symbol"],
                run["action"],
                "order " + str(run["order_id"]) if run["order_id"] else run["risk_reason"],
                "" if run["new_decision"] else " (bar already decided)",
            )
        else:
            logger.warning(
                "scheduled %s on %s failed: %s", run["strategy_id"], run["symbol"], run["error"]
            )


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    configure_logging(app_settings.log_level)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        engine = create_async_engine(app_settings.database_url)
        application.state.database_engine = engine
        application.state.database_session_factory = async_sessionmaker(
            engine,
            expire_on_commit=False,
        )
        application.state.redis_client = Redis.from_url(
            app_settings.redis_url, decode_responses=True
        )
        application.state.job_store = (
            InMemoryJobStore()
            if app_settings.app_env == "test"
            else RedisJobStore(application.state.redis_client)
        )
        application.state.risk_manager = _build_risk_manager(app_settings)
        application.state.paper_broker = PaperBroker(
            initial_cash=100_000.0,
            risk_manager=application.state.risk_manager,
        )
        try:
            if app_settings.app_env == "test":
                persisted_bars = {}
                persisted_orders = []
                persisted_executions = []
                persisted_portfolio = None
                equity_history = []
            else:
                # Read the versions before the bars: a change made in between is
                # then reloaded by the poller instead of being missed.
                try:
                    application.state.market_data_versions = (
                        await application.state.redis_client.hgetall(VERSIONS_KEY)
                    )
                except RedisError:
                    logger.warning("could not read market data versions", exc_info=True)
                async with application.state.database_session_factory() as session:
                    market_repository = MarketDataRepository(session)
                    execution_repository = PaperExecutionRepository(session)
                    order_repository = PaperOrderRepository(session)
                    portfolio_repository = PaperPortfolioRepository(session)
                    equity_repository = PaperEquityRepository(session)
                    persisted_bars = await market_repository.list_all()
                    persisted_orders = await order_repository.list_all()
                    persisted_executions = await execution_repository.list_all()
                    persisted_portfolio = await portfolio_repository.load()
            application.state.market_data_store = persisted_bars
            application.state.paper_broker.restore_orders(persisted_orders)
            application.state.paper_broker.restore_executions(persisted_executions)
            if persisted_portfolio is not None:
                application.state.paper_broker.restore_state(persisted_portfolio)
            if app_settings.app_env != "test":
                async with application.state.database_session_factory() as session:
                    equity_repository = PaperEquityRepository(session)
                    await equity_repository.record(
                        "paper-account-baseline",
                        application.state.paper_broker,
                        captured_at=datetime.now(UTC),
                    )
                    equity_history = await equity_repository.list_history()
            application.state.paper_equity_history = equity_history
            poller = (
                None
                if app_settings.app_env == "test"
                else asyncio.create_task(_poll_market_data_versions(application))
            )
            try:
                yield
            finally:
                if poller is not None:
                    poller.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await poller
        finally:
            await application.state.redis_client.aclose()
            await application.state.database_engine.dispose()
            llm_client = getattr(application.state, "llm_client", None)
            if llm_client is not None:
                await llm_client.aclose()

    application = FastAPI(
        title="AI Automated Trading Platform",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.state.app_env = app_settings.app_env
    application.state.settings = app_settings
    allowed_origins = [
        origin.strip() for origin in app_settings.cors_allowed_origins.split(",") if origin.strip()
    ]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-API-Key", "Idempotency-Key"],
    )
    application.state.risk_manager = _build_risk_manager(app_settings)
    application.state.paper_broker = PaperBroker(
        initial_cash=100_000.0,
        risk_manager=application.state.risk_manager,
    )
    application.state.market_data_store: dict[str, list[dict[str, object]]] = {}
    application.state.market_data_versions: dict[str, str] = {}
    application.state.job_store = InMemoryJobStore()
    application.state.market_data_provider_factory = YahooFinanceProvider
    application.state.clock = lambda: datetime.now(UTC)
    application.state.strategy_decisions: dict[str, dict[str, object]] = {}
    application.state.paper_order_lock = asyncio.Lock()
    application.state.audit_events = []
    # None while LLM_ENABLED is false; research then uses its rule-based path.
    application.state.llm_client = build_llm_client(app_settings)

    @application.middleware("http")
    async def rate_limit_api(request, call_next):
        if (
            app_settings.app_env == "test"
            or not request.url.path.startswith("/api/")
            or request.method == "OPTIONS"
        ):
            return await call_next(request)
        client_host = request.client.host if request.client is not None else "unknown"
        identities = [f"ip:{client_host}"]
        api_key = request.headers.get("x-api-key")
        if api_key:
            identities.append(f"key:{hashlib.sha256(api_key.encode()).hexdigest()}")
        redis_keys = [
            f"rate-limit:v1:{hashlib.sha256(identity.encode()).hexdigest()}"
            for identity in identities
        ]
        redis_client = getattr(application.state, "redis_client", None)
        if redis_client is None:
            return JSONResponse(
                status_code=503,
                content={"detail": "rate limit service is unavailable"},
            )
        try:
            count, retry_after = await redis_client.eval(
                _RATE_LIMIT_SCRIPT,
                len(redis_keys),
                *redis_keys,
                app_settings.rate_limit_requests,
                app_settings.rate_limit_window_seconds,
            )
        except RedisError:
            logger.exception("rate_limit_service_failed")
            return JSONResponse(
                status_code=503,
                content={"detail": "rate limit service is unavailable"},
            )
        if int(count) > app_settings.rate_limit_requests:
            return JSONResponse(
                status_code=429,
                content={"detail": "request rate limit exceeded"},
                headers={
                    "Retry-After": str(max(1, int(retry_after))),
                    "X-RateLimit-Limit": str(app_settings.rate_limit_requests),
                    "X-RateLimit-Remaining": "0",
                },
            )
        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(app_settings.rate_limit_requests)
        response.headers["X-RateLimit-Remaining"] = str(
            max(0, app_settings.rate_limit_requests - int(count))
        )
        return response

    @application.middleware("http")
    async def audit_api_writes(request, call_next):
        if request.method not in {
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
        } or not request.url.path.startswith("/api/"):
            return await call_next(request)
        request_id = str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        route = request.scope.get("route")
        event = {
            "id": str(uuid.uuid4()),
            "request_id": request_id,
            "actor": getattr(request.state, "audit_actor", "anonymous"),
            "method": request.method,
            "path": getattr(route, "path", request.url.path),
            "status_code": response.status_code,
            "created_at": datetime.now(UTC),
            # Set by routes that call the LLM: what was used and its estimated cost.
            "details": getattr(request.state, "audit_details", None),
            "llm_cost_usd": getattr(request.state, "audit_llm_cost_usd", None),
        }
        if app_settings.app_env == "test":
            application.state.audit_events.append(
                {**event, "created_at": event["created_at"].isoformat()}
            )
        else:
            try:
                async with application.state.database_session_factory() as session:
                    await AuditLogRepository(session).save(event)
            except SQLAlchemyError:
                logger.exception("audit_event_persist_failed request_id=%s", request_id)
        return response

    # Health checks stay open for container probes. Every route on the other routers
    # needs the key when API_AUTH_ENABLED is true; add new routers to this list.
    application.include_router(health_router)
    private_routers = (
        audit_router,
        jobs_router,
        market_data_router,
        features_router,
        strategies_router,
        schedules_router,
        automation_runs_router,
        backtests_router,
        risk_router,
        paper_trading_router,
        portfolio_router,
        dashboard_router,
        ai_router,
        agents_router,
        monitoring_router,
        news_router,
        deployment_router,
        broker_router,
        performance_router,
        ml_router,
    )
    for router in private_routers:
        application.include_router(router, dependencies=[Depends(require_api_key)])
    if app_settings.trusted_proxies:
        # Added last, so it runs first: rate limits and audit records then see the
        # client behind the proxy. The header is read from the right, so a client
        # cannot choose its own address by sending X-Forwarded-For itself.
        application.add_middleware(
            ProxyHeadersMiddleware, trusted_hosts=app_settings.trusted_proxies
        )
    return application


app = create_app()
