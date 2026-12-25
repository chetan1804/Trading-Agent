from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from app.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient
from trading.market.holidays import HOLIDAYS_KNOWN_FROM, HOLIDAYS_KNOWN_THROUGH, TRADING_HOLIDAYS
from trading.market.trading_calendar import (
    IST,
    is_trading_day,
    market_status,
    next_trading_day,
    previous_trading_day,
    session_bounds,
    trading_day,
    trading_days_between,
)


def ist(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=IST)


def test_holiday_list_is_weekdays_inside_the_known_range() -> None:
    for day in TRADING_HOLIDAYS:
        assert HOLIDAYS_KNOWN_FROM <= day <= HOLIDAYS_KNOWN_THROUGH
        assert day.weekday() < 5


def test_weekends_and_holidays_are_closed() -> None:
    assert trading_day(date(2026, 12, 26)).closed_reason == "weekend"
    christmas = trading_day(date(2026, 12, 25))
    assert christmas.closed_reason == "holiday"
    assert christmas.holiday_name == "Christmas"
    assert not is_trading_day(date(2027, 1, 26))
    assert is_trading_day(date(2027, 1, 27))


def test_days_outside_the_known_range_say_holidays_are_unknown() -> None:
    day = trading_day(date(2026, 6, 1))
    assert day.is_trading_day
    assert not day.holidays_known
    assert trading_day(date(2027, 6, 1)).holidays_known


def test_session_runs_0915_to_1530_ist() -> None:
    opens, closes = session_bounds(date(2026, 12, 24))
    assert opens == ist(2026, 12, 24, 9, 15)
    assert closes == ist(2026, 12, 24, 15, 30)
    with pytest.raises(ValueError, match="not a trading day"):
        session_bounds(date(2026, 12, 25))


def test_next_and_previous_trading_days_skip_holidays_and_weekends() -> None:
    assert next_trading_day(date(2026, 12, 24)) == date(2026, 12, 28)
    assert previous_trading_day(date(2026, 12, 28)) == date(2026, 12, 24)
    assert list(trading_days_between(date(2026, 12, 21), date(2027, 1, 1))) == [
        date(2026, 12, 21),
        date(2026, 12, 22),
        date(2026, 12, 23),
        date(2026, 12, 24),
        date(2026, 12, 28),
        date(2026, 12, 29),
        date(2026, 12, 30),
        date(2026, 12, 31),
        date(2027, 1, 1),
    ]


@pytest.mark.parametrize(
    ("at", "is_open", "last_completed", "next_open"),
    [
        (ist(2026, 12, 24, 8, 0), False, date(2026, 12, 23), ist(2026, 12, 24, 9, 15)),
        (ist(2026, 12, 24, 9, 15), True, date(2026, 12, 23), ist(2026, 12, 28, 9, 15)),
        (ist(2026, 12, 24, 15, 29), True, date(2026, 12, 23), ist(2026, 12, 28, 9, 15)),
        (ist(2026, 12, 24, 15, 30), False, date(2026, 12, 24), ist(2026, 12, 28, 9, 15)),
        (ist(2026, 12, 25, 11, 0), False, date(2026, 12, 24), ist(2026, 12, 28, 9, 15)),
        (ist(2026, 12, 27, 11, 0), False, date(2026, 12, 24), ist(2026, 12, 28, 9, 15)),
    ],
)
def test_market_status_around_the_session(
    at: datetime, is_open: bool, last_completed: date, next_open: datetime
) -> None:
    status = market_status(at)
    assert status.is_open is is_open
    assert status.last_completed_session == last_completed
    assert status.next_open == next_open


def test_market_status_converts_other_timezones_to_ist() -> None:
    # 04:00 UTC is 09:30 IST; 23:00 UTC on the 24th is already the 25th in IST.
    assert market_status(datetime(2026, 12, 24, 4, 0, tzinfo=UTC)).is_open
    late = market_status(datetime(2026, 12, 24, 23, 0, tzinfo=UTC))
    assert late.today.day == date(2026, 12, 25)
    assert late.today.closed_reason == "holiday"
    new_york = timezone(timedelta(hours=-5))
    assert market_status(datetime(2026, 12, 23, 23, 0, tzinfo=new_york)).is_open
    with pytest.raises(ValueError, match="timezone-aware"):
        market_status(datetime(2026, 12, 24, 10, 0))


def test_calendar_endpoint_reports_the_session() -> None:
    with TestClient(create_app(Settings(enable_trading=False))) as client:
        response = client.get(
            "/api/market-data/calendar", params={"at": "2026-12-25T11:00:00+05:30"}
        )
        naive = client.get("/api/market-data/calendar", params={"at": "2026-12-25T11:00:00"})
        now = client.get("/api/market-data/calendar")

    assert response.status_code == 200
    payload = response.json()
    assert payload["is_open"] is False
    assert payload["date"] == "2026-12-25"
    assert payload["closed_reason"] == "holiday"
    assert payload["holiday_name"] == "Christmas"
    assert payload["session_open"] is None
    assert payload["next_open"] == "2026-12-28T09:15:00+05:30"
    assert payload["last_completed_session"] == "2026-12-24"
    assert payload["holidays_known_through"] == "2027-12-31"
    assert naive.status_code == 422
    assert now.status_code == 200


def test_endpoints_normalize_and_check_symbols() -> None:
    with TestClient(create_app(Settings(enable_trading=False))) as client:
        quote = client.get(
            "/api/market-data/quote", params={"symbol": " tcs.ns ", "synthetic": "true"}
        )
        bad_query = client.get("/api/market-data/quote", params={"symbol": "TCS.XX"})
        bad_body = client.post("/api/ai/research", json={"symbol": "RELIANCE NS"})
        good_body = client.post("/api/ai/research", json={"symbol": "m&m.bo"})

    assert quote.status_code == 200
    assert quote.json()["symbol"] == "TCS.NS"
    assert bad_query.status_code == 422
    assert "unknown exchange suffix" in bad_query.text
    assert bad_body.status_code == 422
    assert "not a valid ticker" in bad_body.text
    assert good_body.status_code == 200
    assert good_body.json()["symbol"] == "M&M.BO"
