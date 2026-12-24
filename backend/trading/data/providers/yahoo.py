"""Daily NSE/BSE bars from Yahoo Finance's chart API.

The API is public but unofficial: it can change, limit requests, or go away, and
its terms cover personal use. Prices are delayed, and only completed sessions are
returned, so a bar never changes after it is first seen except when a later
dividend or split adjusts history.

Prices are adjusted for splits and dividends: each bar's open, high, low and close
are scaled by Yahoo's adjusted-close ratio, so returns across those events are
continuous. Volume is left as reported.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx
import pandas as pd

from trading.data.providers.base import (
    MarketDataError,
    MarketDataNotFoundError,
    MarketDataUnavailableError,
    MarketQuote,
)
from trading.data.validation import validate_ohlcv
from trading.market.symbols import parse_symbol
from trading.market.trading_calendar import IST, SESSION_OPEN, market_status

logger = logging.getLogger(__name__)

BASE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/"
# Yahoo refuses some HTTP libraries' default user agents. This names the app
# generically and carries nothing about the person running it.
USER_AGENT = "trading-research-app/0.1"
# Yahoo keeps updating the day's bar for a while after the close, so a session
# counts as complete only this long after it ends.
SETTLE_DELAY = timedelta(hours=1)
MAX_RETRY_AFTER_SECONDS = 30.0
# Yahoo sends prices with 32-bit float noise (2474.9 arrives as 2474.8999023...).
# Traded NSE/BSE prices move in steps of at least 0.01; adjusted prices are finer.
TRADED_PRICE_DECIMALS = 2
ADJUSTED_PRICE_DECIMALS = 4
RATIO_TOLERANCE = 1e-6
# Before any Indian listing Yahoo covers; Yahoo starts the series at the first trade.
EARLIEST = datetime(1990, 1, 1, tzinfo=UTC)
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class YahooFinanceProvider:
    data_source = "yahoo"

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 10.0,
        max_attempts: int = 3,
        backoff_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self._client = httpx.Client(
            base_url=BASE_URL,
            transport=transport,
            timeout=timeout_seconds,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        self._max_attempts = max_attempts
        self._backoff_seconds = backoff_seconds
        self._sleep = sleep
        self._clock = clock

    def __enter__(self) -> YahooFinanceProvider:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def get_historical_data(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> pd.DataFrame:
        """Completed daily sessions from ``start`` to ``end`` (both optional), oldest first."""
        canonical = _listed_symbol(symbol)
        params: dict[str, str] = {
            "interval": "1d",
            "events": "div,split",
            "includeAdjustedClose": "true",
        }
        # Always send dates: with range=max Yahoo silently returns monthly bars.
        first = _as_utc(start) if start is not None else EARLIEST
        last = _as_utc(end) if end is not None else self._clock()
        if first > last:
            raise ValueError("start must not be after end")
        params["period1"] = str(int(first.timestamp()))
        # period2 is exclusive; include the whole last day.
        params["period2"] = str(int((last + timedelta(days=1)).timestamp()))
        result = self._chart(canonical, params)
        granularity = result.get("meta", {}).get("dataGranularity")
        if granularity not in (None, "1d"):
            raise MarketDataError(
                f"Yahoo returned {granularity} bars for {canonical}, not daily bars"
            )
        frame = self._bars(canonical, result)
        if start is not None:
            frame = frame.loc[frame["timestamp"].dt.date >= _as_utc(start).astimezone(IST).date()]
        if end is not None:
            frame = frame.loc[frame["timestamp"].dt.date <= _as_utc(end).astimezone(IST).date()]
        return frame.reset_index(drop=True)

    def get_latest_price(self, symbol: str) -> float:
        """The close of the latest completed session."""
        recent = self.get_historical_data(symbol, start=self._clock() - timedelta(days=14))
        if recent.empty:
            raise MarketDataNotFoundError(
                f"No completed sessions in the last two weeks for {symbol}"
            )
        return float(recent["close"].iloc[-1])

    def get_quote(self, symbol: str) -> MarketQuote:
        """The latest delayed price Yahoo reports, which may be from an open session."""
        canonical = _listed_symbol(symbol)
        meta = self._chart(canonical, {"range": "1d", "interval": "1d"}).get("meta", {})
        price = meta.get("regularMarketPrice")
        market_time = meta.get("regularMarketTime")
        if not isinstance(price, int | float) or not isinstance(market_time, int):
            raise MarketDataError(f"Yahoo returned no current price for {canonical}")
        return MarketQuote(
            symbol=canonical,
            timestamp=datetime.fromtimestamp(market_time, tz=UTC),
            last_price=float(price),
        )

    def _chart(self, symbol: str, params: dict[str, str]) -> dict[str, Any]:
        path = quote(symbol, safe="")
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = self._client.get(path, params=params)
            except httpx.TransportError as error:
                reason = f"{type(error).__name__}"
                retry_after = None
            else:
                if response.status_code not in RETRYABLE_STATUS:
                    return _chart_result(symbol, response)
                reason = f"HTTP {response.status_code}"
                retry_after = _retry_after(response)
            if attempt == self._max_attempts:
                raise MarketDataUnavailableError(
                    f"Yahoo Finance did not answer for {symbol} after "
                    f"{self._max_attempts} attempts ({reason})"
                )
            delay = (
                retry_after
                if retry_after is not None
                else self._backoff_seconds * 2 ** (attempt - 1)
            )
            logger.warning(
                "yahoo_request_retry symbol=%s attempt=%d reason=%s delay=%.1fs",
                symbol,
                attempt,
                reason,
                delay,
            )
            self._sleep(delay)
        raise AssertionError("unreachable")

    def _bars(self, symbol: str, result: dict[str, Any]) -> pd.DataFrame:
        timestamps = result.get("timestamp") or []
        indicators = result.get("indicators") or {}
        quotes = (indicators.get("quote") or [{}])[0]
        adjusted = (indicators.get("adjclose") or [{}])[0].get("adjclose")
        offset = timedelta(seconds=int(result.get("meta", {}).get("gmtoffset", 19800)))
        frame = pd.DataFrame(
            {
                "date": [
                    (datetime.fromtimestamp(value, tz=UTC) + offset).date() for value in timestamps
                ],
                **{name: quotes.get(name) or [None] * len(timestamps) for name in _QUOTE_FIELDS},
                "adjclose": adjusted if adjusted is not None else [None] * len(timestamps),
            }
        )
        if frame.empty:
            return _empty_frame()
        missing = frame[["open", "high", "low", "close"]].isna().any(axis=1)
        if missing.any():
            logger.info("yahoo_bars_without_prices symbol=%s rows=%d", symbol, int(missing.sum()))
        frame = frame.loc[~missing]
        frame = frame.loc[frame["date"] <= self._last_completed_session()]
        # A day can appear twice when Yahoo appends its live bar; keep the latest.
        frame = frame.drop_duplicates("date", keep="last")
        if frame.empty:
            return _empty_frame()

        ratio = frame["adjclose"].fillna(frame["close"]) / frame["close"]
        adjusted = (ratio - 1).abs() > RATIO_TOLERANCE
        ratio = ratio.where(adjusted, 1.0)
        bars = pd.DataFrame(
            {
                "timestamp": [
                    datetime.combine(day, SESSION_OPEN, tzinfo=IST).astimezone(UTC)
                    for day in frame["date"]
                ],
                "symbol": symbol,
                **{
                    name: _round_prices(frame[name].astype(float) * ratio, adjusted)
                    for name in ("open", "high", "low", "close")
                },
                "volume": frame["volume"].fillna(0).astype("int64"),
            }
        )
        bars["timestamp"] = pd.to_datetime(bars["timestamp"], utc=True)
        report = validate_ohlcv(bars, max_abs_close_return=None)
        if report.has_errors:
            problems = "; ".join(
                issue.message for issue in report.issues if issue.severity == "error"
            )
            raise MarketDataError(f"Yahoo returned invalid bars for {symbol}: {problems}")
        return report.data.reset_index(drop=True)

    def _last_completed_session(self) -> date:
        return market_status(self._clock() - SETTLE_DELAY).last_completed_session


_QUOTE_FIELDS = ("open", "high", "low", "close", "volume")


def _round_prices(prices: pd.Series, adjusted: pd.Series) -> pd.Series:
    return prices.round(ADJUSTED_PRICE_DECIMALS).where(
        adjusted, prices.round(TRADED_PRICE_DECIMALS)
    )


def _listed_symbol(symbol: str) -> str:
    parsed = parse_symbol(symbol)
    if not parsed.is_listed:
        raise ValueError(
            f"Yahoo Finance needs an exchange symbol such as {parsed.ticker}.NS or .BO"
        )
    return str(parsed)


def _chart_result(symbol: str, response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError as error:
        raise MarketDataError(f"Yahoo returned a non-JSON response for {symbol}") from error
    chart = payload.get("chart") if isinstance(payload, dict) else None
    error = (chart or {}).get("error")
    if response.status_code == 404 or (error and error.get("code") == "Not Found"):
        raise MarketDataNotFoundError(f"Yahoo Finance has no data for {symbol}")
    if response.status_code != 200 or error:
        detail = (error or {}).get("description") or f"HTTP {response.status_code}"
        raise MarketDataError(f"Yahoo Finance refused the request for {symbol}: {detail}")
    results = (chart or {}).get("result") or []
    if not results:
        raise MarketDataNotFoundError(f"Yahoo Finance has no data for {symbol}")
    result = results[0]
    meta = result.get("meta") or {}
    if str(meta.get("symbol", "")).upper() != symbol:
        raise MarketDataError(f"Yahoo returned data for {meta.get('symbol')!r} instead of {symbol}")
    if meta.get("currency") not in (None, "INR"):
        raise MarketDataError(f"Yahoo reports {symbol} in {meta.get('currency')}, not INR")
    return result


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    try:
        return min(max(float(value), 0.0), MAX_RETRY_AFTER_SECONDS) if value else None
    except ValueError:
        return None


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _empty_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "timestamp": pd.Series(dtype="datetime64[ns, UTC]"),
            "symbol": pd.Series(dtype="object"),
            **{name: pd.Series(dtype="float64") for name in ("open", "high", "low", "close")},
            "volume": pd.Series(dtype="int64"),
        }
    )
