from __future__ import annotations

import asyncio
import logging
from datetime import UTC, date, datetime
from uuid import uuid4

import pandas as pd
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import BaseModel, Field, model_validator
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from trading.data.validation import validate_ohlcv
from trading.market.holidays import HOLIDAYS_KNOWN_FROM, HOLIDAYS_KNOWN_THROUGH
from trading.market.symbols import parse_symbol
from trading.market.trading_calendar import market_status

from app.api.symbols import SymbolParam
from app.core.security import require_api_key
from app.repositories.market_data import MarketDataRepository
from app.services.market_bars import (
    MarketBars,
    NoStoredBarsError,
    current_time,
    load_bars,
    stored_bars,
)
from app.services.market_data_refresh import mark_symbols_changed
from app.services.market_data_sync import sync_symbol

logger = logging.getLogger(__name__)

MAX_SYNC_SYMBOLS = 25


def _headline_batch(symbol: str, limit: int) -> list[dict[str, object]]:
    ticker = symbol.upper()
    templates = [
        (
            "bullish",
            f"{ticker} expands production and guides revenue higher after strong demand.",
        ),
        (
            "neutral",
            f"{ticker} management says operating conditions remain steady as markets "
            "assess policy shifts.",
        ),
        (
            "bearish",
            f"{ticker} warns of margin pressure as input costs rise and demand "
            "softens in key regions.",
        ),
        (
            "bullish",
            f"Analysts remain optimistic on {ticker} after the latest earnings "
            "beat and raised outlook.",
        ),
        (
            "neutral",
            f"{ticker} continues to monitor demand trends while investors wait "
            "for the next catalyst.",
        ),
        (
            "bearish",
            f"{ticker} faces fresh headwinds as supply chain volatility weighs on guidance.",
        ),
    ]
    items = []
    for idx, (sentiment, headline) in enumerate(templates[: max(limit, 1)]):
        items.append(
            {
                "id": f"news-{symbol.lower()}-{idx}",
                "headline": headline,
                "sentiment": sentiment,
                "source": "synthetic-market-feed",
            }
        )
    return items


router = APIRouter(prefix="/api", tags=["market-data"])


@router.websocket("/market-data/stream")
async def market_data_stream(
    websocket: WebSocket,
    symbol: SymbolParam = "RELIANCE.NS",
    max_updates: int = Query(default=10, ge=1, le=60),
    interval_ms: int = Query(default=1000, ge=100, le=60000),
    synthetic: bool = Query(default=False, description="Use illustrative synthetic bars"),
) -> None:
    """Replay a bounded set of recent bars as quote snapshots; it does not place orders."""
    await websocket.accept()
    symbol_upper = symbol.upper()
    try:
        market_bars = load_bars(
            websocket.app.state, symbol_upper, synthetic=synthetic, synthetic_periods=max_updates
        )
    except NoStoredBarsError:
        await websocket.close(
            code=4404, reason=f"no stored market data for {symbol_upper}; sync it first"
        )
        return
    labels = market_bars.labels(current_time(websocket.app.state))
    try:
        for bar in market_bars.records[-max_updates:]:
            timestamp = pd.to_datetime(bar["timestamp"], utc=True)
            await websocket.send_json(
                {
                    "symbol": symbol_upper,
                    "data_source": labels["data_source"],
                    "delayed": labels["delayed"],
                    "timestamp": timestamp.isoformat(),
                    "last_price": float(bar["close"]),
                    "open": float(bar["open"]),
                    "high": float(bar["high"]),
                    "low": float(bar["low"]),
                    "volume": int(bar["volume"]),
                }
            )
            await asyncio.sleep(interval_ms / 1000)
    except WebSocketDisconnect:
        return


@router.get("/market-data/calendar")
async def market_calendar(at: datetime | None = None) -> dict[str, object]:
    """NSE/BSE equity session status at a moment (default: now), in IST."""
    if at is not None and at.tzinfo is None:
        raise HTTPException(status_code=422, detail="at must include a timezone offset")
    status = market_status(at or datetime.now(UTC))
    today = status.today
    return {
        "at": status.at.isoformat(),
        "timezone": "IST (UTC+05:30)",
        "is_open": status.is_open,
        "date": today.day.isoformat(),
        "is_trading_day": today.is_trading_day,
        "closed_reason": today.closed_reason,
        "holiday_name": today.holiday_name,
        "session_open": status.session_open.isoformat() if status.session_open else None,
        "session_close": status.session_close.isoformat() if status.session_close else None,
        "next_open": status.next_open.isoformat(),
        "last_completed_session": status.last_completed_session.isoformat(),
        "holidays_known": today.holidays_known,
        "holidays_known_from": HOLIDAYS_KNOWN_FROM.isoformat(),
        "holidays_known_through": HOLIDAYS_KNOWN_THROUGH.isoformat(),
    }


@router.get("/market-data/status")
async def market_data_status(
    request: Request, symbol: SymbolParam = "RELIANCE.NS"
) -> dict[str, object]:
    """What is stored for a symbol: source, date range and freshness. Never synthetic."""
    symbol_upper = symbol.upper()
    market_bars = stored_bars(request.app.state, symbol_upper)
    if market_bars is None:
        return {
            "symbol": symbol_upper,
            "stored": False,
            "bar_count": 0,
            "first_bar_at": None,
            "data_source": None,
            "delayed": None,
            "freshness": None,
        }
    return {
        "symbol": symbol_upper,
        "stored": True,
        "bar_count": len(market_bars.records),
        "first_bar_at": pd.Timestamp(market_bars.records[0]["timestamp"]).isoformat(),
        **market_bars.labels(current_time(request.app.state)),
    }


@router.get("/market-data/quote")
async def market_data_quote(
    request: Request,
    symbol: SymbolParam = "RELIANCE.NS",
    synthetic: bool = Query(default=False, description="Use illustrative synthetic bars"),
) -> dict[str, object]:
    """The latest stored daily bar; delayed end-of-day data, not a live quote."""
    symbol_upper = symbol.upper()
    market_bars = load_bars(
        request.app.state, symbol_upper, synthetic=synthetic, synthetic_periods=50
    )
    latest = market_bars.records[-1]
    values = {name: float(latest[name]) for name in ("open", "high", "low", "close")}
    return {
        "symbol": symbol_upper,
        **market_bars.labels(current_time(request.app.state)),
        "timestamp": pd.Timestamp(latest["timestamp"]).isoformat(),
        "last_price": values["close"],
        **values,
    }


@router.get("/market-data/history")
async def market_data_history(
    request: Request,
    symbol: SymbolParam = "RELIANCE.NS",
    limit: int = Query(default=20, ge=1, le=500),
    synthetic: bool = Query(default=False, description="Use illustrative synthetic bars"),
) -> dict[str, object]:
    symbol_upper = symbol.upper()
    market_bars = load_bars(
        request.app.state, symbol_upper, synthetic=synthetic, synthetic_periods=limit
    )
    records = market_bars.records[-limit:]
    return {
        "symbol": symbol_upper,
        **market_bars.labels(current_time(request.app.state)),
        "count": len(records),
        "data": records,
    }


@router.get("/market-data/news")
async def market_data_news(
    symbol: SymbolParam = "RELIANCE.NS",
    limit: int = Query(default=5, ge=1, le=10),
) -> dict[str, object]:
    items = _headline_batch(symbol=symbol, limit=limit)
    return {
        "symbol": symbol.upper(),
        "count": len(items),
        "items": items,
    }


@router.get("/market-data/validate")
async def market_data_validate(
    request: Request,
    symbol: SymbolParam = "RELIANCE.NS",
    limit: int = Query(default=20, ge=1, le=500),
    expected_interval: str | None = Query(default=None, min_length=1, max_length=32),
    max_abs_close_return: float | None = Query(default=1.0, gt=0),
    check_outliers: bool = True,
    synthetic: bool = Query(default=False, description="Use illustrative synthetic bars"),
) -> dict[str, object]:
    market_bars = load_bars(
        request.app.state, symbol.upper(), synthetic=synthetic, synthetic_periods=limit
    )
    frame = MarketBars(market_bars.symbol, market_bars.source, market_bars.records[-limit:]).frame()
    try:
        report = validate_ohlcv(
            frame,
            expected_interval=expected_interval,
            max_abs_close_return=max_abs_close_return if check_outliers else None,
        )
    except (TypeError, ValueError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    null_count = int(report.data.isna().sum().sum())
    quality_issues = [
        {
            "code": issue.code,
            "severity": issue.severity,
            "message": issue.message,
            "row_count": issue.row_count,
        }
        for issue in report.issues
    ]

    return {
        "symbol": symbol.upper(),
        **market_bars.labels(current_time(request.app.state)),
        "rows": int(len(report.data)),
        "null_count": null_count,
        "issues": [issue.message for issue in report.issues],
        "quality_issues": quality_issues,
        "expected_interval": expected_interval,
        "max_abs_close_return": max_abs_close_return if check_outliers else None,
        "outlier_check_enabled": check_outliers,
        "missing_intervals": sum(
            issue.row_count for issue in report.issues if issue.code == "data_gaps"
        ),
        "valid": not report.has_errors,
    }


class OHLCVBar(BaseModel):
    timestamp: datetime
    open: float = Field(..., gt=0)
    high: float = Field(..., gt=0)
    low: float = Field(..., gt=0)
    close: float = Field(..., gt=0)
    volume: int = Field(..., ge=0)

    @model_validator(mode="after")
    def validate_price_range(self) -> OHLCVBar:
        if self.high < max(self.open, self.close):
            raise ValueError("high must be greater than or equal to open and close")
        if self.low > min(self.open, self.close):
            raise ValueError("low must be less than or equal to open and close")
        return self

    @model_validator(mode="after")
    def normalize_timestamp(self) -> OHLCVBar:
        if self.timestamp.tzinfo is None:
            object.__setattr__(self, "timestamp", self.timestamp.replace(tzinfo=UTC))
        else:
            object.__setattr__(self, "timestamp", self.timestamp.astimezone(UTC))
        return self


class MarketDataIngestRequest(BaseModel):
    symbol: SymbolParam
    bars: list[OHLCVBar] = Field(default_factory=list, max_length=10_000)

    @model_validator(mode="after")
    def reject_duplicate_timestamps(self) -> MarketDataIngestRequest:
        timestamps = [bar.timestamp for bar in self.bars]
        if len(timestamps) != len(set(timestamps)):
            raise ValueError("bars must not contain duplicate timestamps after UTC normalization")
        return self


@router.post("/market-data/ingest")
async def market_data_ingest(
    request: Request,
    payload: MarketDataIngestRequest,
    _auth: None = Depends(require_api_key),
) -> dict[str, object]:
    store = getattr(request.app.state, "market_data_store", None)
    if store is None:
        store = {}
        request.app.state.market_data_store = store

    symbol = payload.symbol.strip().upper()
    if not symbol:
        raise HTTPException(status_code=422, detail="symbol cannot be blank")
    by_timestamp: dict[pd.Timestamp, dict[str, object]] = {}
    for bar in payload.bars:
        record = bar.model_dump()
        record["symbol"] = symbol
        by_timestamp[pd.Timestamp(bar.timestamp)] = record
    accepted = sorted(by_timestamp.values(), key=lambda bar: bar["timestamp"])

    session_factory = getattr(request.app.state, "database_session_factory", None)
    if session_factory is None:
        raise HTTPException(status_code=503, detail="market data storage is unavailable")
    async with session_factory() as session:
        await MarketDataRepository(session).upsert_many(accepted)

    bars_by_timestamp = {
        pd.to_datetime(bar["timestamp"], utc=True): bar for bar in store.get(symbol, [])
    }
    for bar in accepted:
        timestamp = pd.to_datetime(bar["timestamp"], utc=True)
        bars_by_timestamp[timestamp] = {
            "timestamp": timestamp.isoformat(),
            "open": float(bar["open"]),
            "high": float(bar["high"]),
            "low": float(bar["low"]),
            "close": float(bar["close"]),
            "volume": int(bar["volume"]),
            "source": "ingest",
        }

    store[symbol] = sorted(
        bars_by_timestamp.values(),
        key=lambda bar: pd.to_datetime(bar["timestamp"], utc=True),
    )
    await _record_change(request.app, symbol)
    return {
        "status": "ok",
        "symbol": symbol,
        "stored": len(accepted),
        "total_records": len(store[symbol]),
    }


class MarketDataSyncRequest(BaseModel):
    symbols: list[SymbolParam] = Field(min_length=1, max_length=MAX_SYNC_SYMBOLS)
    start: date | None = None
    end: date | None = None

    @model_validator(mode="after")
    def check_request(self) -> MarketDataSyncRequest:
        bare = [symbol for symbol in self.symbols if not parse_symbol(symbol).is_listed]
        if bare:
            raise ValueError(
                "sync needs exchange symbols such as RELIANCE.NS or RELIANCE.BO, got "
                + ", ".join(bare)
            )
        if self.start is not None and self.end is not None and self.start > self.end:
            raise ValueError("start must not be after end")
        self.symbols = list(dict.fromkeys(self.symbols))
        return self


@router.post("/market-data/sync", status_code=202)
async def market_data_sync(
    request: Request,
    payload: MarketDataSyncRequest,
    background_tasks: BackgroundTasks,
    _auth: None = Depends(require_api_key),
) -> dict[str, object]:
    """Start copying completed daily bars from Yahoo Finance into storage.

    Poll ``GET /api/jobs/{job_id}`` for the result. The job runs in this API
    process, so it also refreshes the bars this process serves.
    """
    if getattr(request.app.state, "database_session_factory", None) is None:
        raise HTTPException(status_code=503, detail="market data storage is unavailable")
    job_id = str(uuid4())
    body = {"type": "market_data_sync", **payload.model_dump(mode="json")}
    try:
        await request.app.state.job_store.create(job_id, body)
    except RedisError as error:
        raise HTTPException(status_code=503, detail="job queue is unavailable") from error
    background_tasks.add_task(_run_market_data_sync, request.app, job_id, payload)
    return {"job_id": job_id, "status": "queued", "symbols": payload.symbols}


async def _run_market_data_sync(app: FastAPI, job_id: str, payload: MarketDataSyncRequest) -> None:
    store = app.state.job_store
    session_factory = app.state.database_session_factory
    try:
        await store.set_running(job_id)
        provider = app.state.market_data_provider_factory()
        source = str(getattr(provider, "data_source", "provider"))
        results = []
        try:
            for symbol in payload.symbols:
                result = await sync_symbol(
                    session_factory,
                    provider,
                    symbol,
                    source=source,
                    start=payload.start,
                    end=payload.end,
                )
                results.append(result)
                if result.stored:
                    async with session_factory() as session:
                        bars = await MarketDataRepository(session).list_symbol(symbol)
                    app.state.market_data_store[symbol] = bars
                    await _record_change(app, symbol)
        finally:
            close = getattr(provider, "close", None)
            if close is not None:
                close()
    except (SQLAlchemyError, OSError):
        # A refused connection surfaces as OSError, not as a SQLAlchemy error.
        logger.exception("market data sync %s could not store bars", job_id)
        await _fail_quietly(store, job_id, "market data storage is unavailable")
        return
    except Exception:
        logger.exception("market data sync %s failed", job_id)
        await _fail_quietly(store, job_id, "market data sync failed unexpectedly")
        return

    if not any(result.ok for result in results):
        message = "; ".join(f"{result.symbol}: {result.error}" for result in results)
        await _fail_quietly(store, job_id, message)
        return
    try:
        await store.set_succeeded(
            job_id,
            {
                "source": source,
                "synced": sum(result.ok for result in results),
                "failed": sum(not result.ok for result in results),
                "symbols": [result.as_dict() for result in results],
            },
        )
    except RedisError:
        logger.exception("market data sync %s could not record its result", job_id)


async def _record_change(app: FastAPI, symbol: str) -> None:
    """Tell other API processes that this symbol's stored bars changed."""
    stamp = current_time(app.state).isoformat()
    app.state.market_data_versions[symbol] = stamp
    try:
        await mark_symbols_changed(app.state.redis_client, [symbol], stamp)
    except RedisError:
        logger.warning("could not record a market data change for %s", symbol, exc_info=True)


async def _fail_quietly(store: object, job_id: str, message: str) -> None:
    try:
        await store.set_failed(job_id, message)  # type: ignore[attr-defined]
    except RedisError:
        logger.exception("market data sync %s could not record its failure", job_id)


@router.get("/market-data/stored")
async def market_data_stored(
    request: Request,
    symbol: SymbolParam = "RELIANCE.NS",
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, object]:
    store = getattr(request.app.state, "market_data_store", {})
    symbol_upper = symbol.upper()
    records = list(store.get(symbol_upper, []))[-limit:]
    return {
        "symbol": symbol_upper,
        "count": len(records),
        "data": records,
    }
