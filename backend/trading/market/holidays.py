"""NSE/BSE equity trading holidays that fall on weekdays.

Source: Zerodha's "NSE and BSE holidays 2027" page
(https://zerodha.com/marketintel/holiday-calendar/), read on 2026-12-24. It is a
broker page, not the exchange circular, and it lists holidays from that day on, so
the list is known only between HOLIDAYS_KNOWN_FROM and HOLIDAYS_KNOWN_THROUGH.
Check it against the NSE circular ("Trading holidays for the calendar year") and
extend both dates when adding a year. Settlement-only holidays are not listed:
the market trades on those days.
"""

from datetime import date

HOLIDAYS_KNOWN_FROM = date(2026, 12, 24)
HOLIDAYS_KNOWN_THROUGH = date(2027, 12, 31)

TRADING_HOLIDAYS: dict[date, str] = {
    date(2026, 12, 25): "Christmas",
    date(2027, 1, 26): "Republic Day",
    date(2027, 3, 10): "Eid-Ul-Fitr (Ramzan Eid)",
    date(2027, 3, 22): "Holi",
    date(2027, 3, 26): "Good Friday",
    date(2027, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
    date(2027, 4, 15): "Shri Ram Navami",
    date(2027, 4, 19): "Shri Mahavir Jayanti",
    date(2027, 5, 17): "Bakri Eid",
    date(2027, 6, 16): "Moharram",
    # The regular session is closed; the exchanges hold a short Muhurat trading
    # session in the evening, at a time they announce nearer the day.
    date(2027, 10, 29): "Diwali-Laxmi Pujan (Muhurat trading session only)",
}
