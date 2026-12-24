"""The Yahoo Finance provider against a fake chart API: no network access."""

from datetime import UTC, date, datetime, timedelta

import httpx
import pandas as pd
import pytest
from trading.data.providers.base import (
    MarketDataError,
    MarketDataNotFoundError,
    MarketDataUnavailableError,
)
from trading.data.providers.yahoo import USER_AGENT, YahooFinanceProvider
from trading.market.trading_calendar import IST

IST_OFFSET = 19800


def session_epoch(day: date, hour: int = 9, minute: int = 15) -> int:
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST).timestamp())


def chart(
    symbol: str,
    days: list[date],
    closes: list[float | None],
    *,
    adjcloses: list[float | None] | None = None,
    volumes: list[int | None] | None = None,
    timestamps: list[int] | None = None,
    currency: str = "INR",
    meta: dict | None = None,
) -> dict:
    """A chart API response shaped like Yahoo's, with made-up prices."""
    return {
        "chart": {
            "result": [
                {
                    "meta": {
                        "symbol": symbol,
                        "currency": currency,
                        "gmtoffset": IST_OFFSET,
                        **(meta or {}),
                    },
                    "timestamp": timestamps or [session_epoch(day) for day in days],
                    "indicators": {
                        "quote": [
                            {
                                "open": [None if c is None else c - 1 for c in closes],
                                "high": [None if c is None else c + 2 for c in closes],
                                "low": [None if c is None else c - 2 for c in closes],
                                "close": closes,
                                "volume": volumes or [1000] * len(closes),
                            }
                        ],
                        "adjclose": [{"adjclose": adjcloses or closes}],
                    },
                }
            ],
            "error": None,
        }
    }


class FakeYahoo:
    """Answers chart requests from a queue of responses and records each request."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.responses.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def provider(
        self, now: datetime = datetime(2026, 12, 24, 18, 0, tzinfo=IST)
    ) -> YahooFinanceProvider:
        return YahooFinanceProvider(
            transport=httpx.MockTransport(self.handler),
            sleep=self.sleeps.append,
            clock=lambda: now,
        )


def ok(payload: dict) -> httpx.Response:
    return httpx.Response(200, json=payload)


DAYS = [date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 24)]


def test_returns_completed_daily_bars_stamped_at_the_ist_open() -> None:
    fake = FakeYahoo(ok(chart("RELIANCE.NS", DAYS, [100.0, 101.0, 102.0, 103.0])))
    with fake.provider() as provider:
        bars = provider.get_historical_data("reliance.ns")

    assert list(bars.columns) == ["timestamp", "symbol", "open", "high", "low", "close", "volume"]
    assert bars["close"].tolist() == [100.0, 101.0, 102.0, 103.0]
    assert set(bars["symbol"]) == {"RELIANCE.NS"}
    assert bars["timestamp"].iloc[0] == pd.Timestamp("2026-12-21T03:45:00Z")
    request = fake.requests[0]
    assert request.url.path.endswith("/v8/finance/chart/RELIANCE.NS")
    assert "range" not in request.url.params
    assert int(request.url.params["period1"]) == int(datetime(1990, 1, 1, tzinfo=UTC).timestamp())
    assert request.url.params["interval"] == "1d"
    assert request.headers["User-Agent"] == USER_AGENT


@pytest.mark.parametrize(
    ("now", "last_day"),
    [
        (datetime(2026, 12, 24, 14, 0, tzinfo=IST), date(2026, 12, 23)),  # session still open
        (datetime(2026, 12, 24, 15, 45, tzinfo=IST), date(2026, 12, 23)),  # closed, not settled
        (datetime(2026, 12, 24, 16, 30, tzinfo=IST), date(2026, 12, 24)),  # settled
    ],
)
def test_leaves_out_the_session_that_is_not_complete(now: datetime, last_day: date) -> None:
    fake = FakeYahoo(ok(chart("TCS.NS", DAYS, [1.0, 2.0, 3.0, 4.0])))
    with fake.provider(now) as provider:
        bars = provider.get_historical_data("TCS.NS")
    assert bars["timestamp"].iloc[-1].tz_convert(IST).date() == last_day


def test_adjusts_prices_for_splits_and_dividends_but_not_volume() -> None:
    # Before a 2-for-1 split Yahoo's adjusted close is half the traded close.
    fake = FakeYahoo(
        ok(
            chart(
                "INFY.NS", DAYS[:2], [200.0, 100.0], adjcloses=[100.0, 100.0], volumes=[500, 1000]
            )
        )
    )
    with fake.provider() as provider:
        bars = provider.get_historical_data("INFY.NS")
    first = bars.iloc[0]
    assert (first["open"], first["high"], first["low"], first["close"]) == (
        99.5,
        101.0,
        99.0,
        100.0,
    )
    assert bars["volume"].tolist() == [500, 1000]


def test_skips_days_without_prices_keeps_the_latest_duplicate_and_zero_fills_volume() -> None:
    live = session_epoch(DAYS[2], 15, 29)
    payload = chart(
        "SBIN.NS",
        [],
        [10.0, None, 11.0, 12.0],
        volumes=[100, None, None, 300],
        timestamps=[session_epoch(DAYS[0]), session_epoch(DAYS[1]), session_epoch(DAYS[2]), live],
    )
    with FakeYahoo(ok(payload)).provider() as provider:
        bars = provider.get_historical_data("SBIN.NS")
    assert bars["close"].tolist() == [10.0, 12.0]
    assert bars["volume"].tolist() == [100, 300]


def test_asks_for_and_returns_only_the_requested_dates() -> None:
    fake = FakeYahoo(ok(chart("HDFCBANK.NS", DAYS, [1.0, 2.0, 3.0, 4.0])))
    start = datetime(2026, 12, 22, tzinfo=IST)
    end = datetime(2026, 12, 23, tzinfo=IST)
    with fake.provider() as provider:
        bars = provider.get_historical_data("HDFCBANK.NS", start=start, end=end)

    assert bars["close"].tolist() == [2.0, 3.0]
    params = fake.requests[0].url.params
    assert "range" not in params
    assert int(params["period1"]) == int(start.timestamp())
    assert int(params["period2"]) == int((end + timedelta(days=1)).timestamp())


def test_encodes_symbols_with_an_ampersand() -> None:
    fake = FakeYahoo(ok(chart("M&M.NS", DAYS[:1], [1.0])))
    with fake.provider() as provider:
        provider.get_historical_data("M&M.NS")
    assert fake.requests[0].url.raw_path.startswith(b"/v8/finance/chart/M%26M.NS?")


def test_unknown_symbols_raise_not_found() -> None:
    missing = httpx.Response(
        404,
        json={
            "chart": {
                "result": None,
                "error": {"code": "Not Found", "description": "No data found"},
            }
        },
    )
    with FakeYahoo(missing).provider() as provider, pytest.raises(MarketDataNotFoundError):
        provider.get_historical_data("NOPE.NS")
    empty = ok({"chart": {"result": [], "error": None}})
    with FakeYahoo(empty).provider() as provider, pytest.raises(MarketDataNotFoundError):
        provider.get_historical_data("NOPE.NS")


def test_retries_rate_limits_and_server_errors_then_succeeds() -> None:
    fake = FakeYahoo(
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.ConnectTimeout("slow"),
        ok(chart("ITC.NS", DAYS[:1], [5.0])),
    )
    with fake.provider() as provider:
        bars = provider.get_historical_data("ITC.NS")
    assert bars["close"].tolist() == [5.0]
    assert fake.sleeps == [7.0, 2.0]


def test_gives_up_after_the_last_attempt() -> None:
    fake = FakeYahoo(*[httpx.Response(503)] * 3)
    with fake.provider() as provider, pytest.raises(MarketDataUnavailableError, match="3 attempts"):
        provider.get_historical_data("ITC.NS")
    assert len(fake.requests) == 3
    assert fake.sleeps == [1.0, 2.0]


def test_does_not_retry_other_client_errors() -> None:
    fake = FakeYahoo(
        httpx.Response(
            400,
            json={
                "chart": {
                    "result": None,
                    "error": {"code": "Bad Request", "description": "Invalid input"},
                }
            },
        )
    )
    with fake.provider() as provider, pytest.raises(MarketDataError, match="Invalid input"):
        provider.get_historical_data("ITC.NS")
    assert len(fake.requests) == 1


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (chart("WIPRO.NS", DAYS[:1], [1.0]), "instead of"),
        (chart("TCS.NS", DAYS[:1], [1.0], currency="USD"), "not INR"),
    ],
)
def test_rejects_data_for_another_symbol_or_currency(payload: dict, message: str) -> None:
    with (
        FakeYahoo(ok(payload)).provider() as provider,
        pytest.raises(MarketDataError, match=message),
    ):
        provider.get_historical_data("TCS.NS")


def test_rejects_invalid_bars() -> None:
    payload = chart("TCS.NS", DAYS[:2], [10.0, 11.0])
    payload["chart"]["result"][0]["indicators"]["quote"][0]["high"] = [5.0, 12.0]
    with (
        FakeYahoo(ok(payload)).provider() as provider,
        pytest.raises(MarketDataError, match="invalid bars"),
    ):
        provider.get_historical_data("TCS.NS")


def test_needs_an_exchange_symbol() -> None:
    fake = FakeYahoo()
    with fake.provider() as provider, pytest.raises(ValueError, match="exchange symbol"):
        provider.get_historical_data("DEMO")
    assert fake.requests == []


def test_quote_and_latest_close() -> None:
    market_time = session_epoch(date(2026, 12, 24), 15, 0)
    fake = FakeYahoo(
        ok(
            chart(
                "TCS.NS",
                [],
                [],
                meta={"regularMarketPrice": 3456.5, "regularMarketTime": market_time},
            )
        ),
        ok(chart("TCS.NS", DAYS, [1.0, 2.0, 3.0, 4.0])),
    )
    with fake.provider() as provider:
        quote = provider.get_quote("TCS.NS")
        latest = provider.get_latest_price("TCS.NS")
    assert quote.last_price == 3456.5
    assert quote.timestamp == datetime.fromtimestamp(market_time, tz=UTC)
    assert latest == 4.0


def test_refuses_bars_that_are_not_daily() -> None:
    payload = chart("TCS.NS", DAYS[:1], [1.0], meta={"dataGranularity": "1mo"})
    with (
        FakeYahoo(ok(payload)).provider() as provider,
        pytest.raises(MarketDataError, match="1mo bars"),
    ):
        provider.get_historical_data("TCS.NS")


def test_keeps_unadjusted_prices_exactly_as_traded() -> None:
    # Yahoo sends 2474.9 as a 32-bit float; it must not become 2474.8999.
    noisy = 2474.89990234375
    payload = chart("TCS.NS", DAYS[:1], [noisy], adjcloses=[noisy])
    with FakeYahoo(ok(payload)).provider() as provider:
        bars = provider.get_historical_data("TCS.NS")
    assert bars["close"].tolist() == [2474.9]
