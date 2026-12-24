"""NSE/BSE equity trading calendar in India Standard Time.

The regular session runs 09:15-15:30 IST, Monday to Friday, except on trading
holidays. Holidays are known only for the range in ``trading.market.holidays``;
outside it, only weekends are treated as closed, and results say so.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Literal

from trading.market.holidays import HOLIDAYS_KNOWN_FROM, HOLIDAYS_KNOWN_THROUGH, TRADING_HOLIDAYS

# India has no daylight-saving changes, so a fixed offset is exact.
IST = timezone(timedelta(hours=5, minutes=30), "IST")
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)
_MAX_SEARCH_DAYS = 31

ClosedReason = Literal["weekend", "holiday"]


@dataclass(frozen=True)
class TradingDay:
    day: date
    is_trading_day: bool
    closed_reason: ClosedReason | None
    holiday_name: str | None
    # False when the day is outside the range whose holidays are known.
    holidays_known: bool


@dataclass(frozen=True)
class MarketStatus:
    at: datetime
    is_open: bool
    today: TradingDay
    session_open: datetime | None
    session_close: datetime | None
    next_open: datetime
    # The latest trading day whose session has closed: its daily bar should exist.
    last_completed_session: date


def holidays_known(day: date) -> bool:
    return HOLIDAYS_KNOWN_FROM <= day <= HOLIDAYS_KNOWN_THROUGH


def trading_day(day: date) -> TradingDay:
    known = holidays_known(day)
    if day.weekday() >= 5:
        return TradingDay(day, False, "weekend", None, known)
    holiday = TRADING_HOLIDAYS.get(day)
    if holiday is not None:
        return TradingDay(day, False, "holiday", holiday, known)
    return TradingDay(day, True, None, None, known)


def is_trading_day(day: date) -> bool:
    return trading_day(day).is_trading_day


def session_bounds(day: date) -> tuple[datetime, datetime]:
    if not is_trading_day(day):
        raise ValueError(f"{day.isoformat()} is not a trading day")
    return (
        datetime.combine(day, SESSION_OPEN, tzinfo=IST),
        datetime.combine(day, SESSION_CLOSE, tzinfo=IST),
    )


def next_trading_day(day: date) -> date:
    """The first trading day strictly after ``day``."""
    return _search(day, step=1)


def previous_trading_day(day: date) -> date:
    """The last trading day strictly before ``day``."""
    return _search(day, step=-1)


def trading_days_between(start: date, end: date) -> Iterator[date]:
    """Trading days from ``start`` to ``end``, both included."""
    day = start
    while day <= end:
        if is_trading_day(day):
            yield day
        day += timedelta(days=1)


def market_status(at: datetime) -> MarketStatus:
    if at.tzinfo is None:
        raise ValueError("market_status needs a timezone-aware datetime")
    local = at.astimezone(IST)
    today = trading_day(local.date())
    if today.is_trading_day:
        opens, closes = session_bounds(local.date())
        is_open = opens <= local < closes
        next_open = opens if local < opens else session_bounds(next_trading_day(local.date()))[0]
        last_completed = local.date() if local >= closes else previous_trading_day(local.date())
    else:
        opens = closes = None
        is_open = False
        next_open = session_bounds(next_trading_day(local.date()))[0]
        last_completed = previous_trading_day(local.date())
    return MarketStatus(
        at=at.astimezone(UTC),
        is_open=is_open,
        today=today,
        session_open=opens,
        session_close=closes,
        next_open=next_open,
        last_completed_session=last_completed,
    )


def _search(day: date, *, step: int) -> date:
    candidate = day
    for _ in range(_MAX_SEARCH_DAYS):
        candidate += timedelta(days=step)
        if is_trading_day(candidate):
            return candidate
    raise ValueError(f"no trading day within {_MAX_SEARCH_DAYS} days of {day.isoformat()}")
