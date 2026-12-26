"""Exchange-aware stock symbols.

Listed Indian shares use the Yahoo Finance style suffix: ``RELIANCE.NS`` trades on
the NSE and ``RELIANCE.BO`` on the BSE. A symbol without a suffix (``DEMO``) names
synthetic or user-supplied data that is not tied to an exchange.
"""

import re
from dataclasses import dataclass
from typing import Literal

Exchange = Literal["NSE", "BSE"]

EXCHANGE_SUFFIXES: dict[str, Exchange] = {"NS": "NSE", "BO": "BSE"}
MAX_TICKER_LENGTH = 20
# NSE tickers use letters, digits, "&" and "-", for example M&M and BAJAJ-AUTO.
_TICKER = re.compile(rf"[A-Z0-9][A-Z0-9&-]{{0,{MAX_TICKER_LENGTH - 1}}}")


class InvalidSymbolError(ValueError):
    """Raised for a symbol that is not a valid ticker or names an unknown exchange."""


@dataclass(frozen=True)
class Symbol:
    ticker: str
    exchange: Exchange | None

    @property
    def is_listed(self) -> bool:
        return self.exchange is not None

    def __str__(self) -> str:
        if self.exchange is None:
            return self.ticker
        suffix = next(key for key, value in EXCHANGE_SUFFIXES.items() if value == self.exchange)
        return f"{self.ticker}.{suffix}"


def parse_symbol(value: str) -> Symbol:
    text = value.strip().upper()
    if not text:
        raise InvalidSymbolError("symbol must not be empty")
    ticker, separator, suffix = text.rpartition(".")
    if not separator:
        ticker, suffix = text, ""
    elif suffix not in EXCHANGE_SUFFIXES:
        raise InvalidSymbolError(
            f"symbol {text!r} has an unknown exchange suffix: use .NS for NSE or .BO for BSE"
        )
    if not _TICKER.fullmatch(ticker):
        raise InvalidSymbolError(
            f"symbol {text!r} is not a valid ticker: use up to {MAX_TICKER_LENGTH} letters, "
            "digits, '&' or '-', optionally followed by .NS or .BO"
        )
    return Symbol(ticker=ticker, exchange=EXCHANGE_SUFFIXES.get(suffix))


def normalize_symbol(value: str) -> str:
    """Return the canonical form of a symbol, for example ``reliance.ns`` -> ``RELIANCE.NS``."""
    return str(parse_symbol(value))


WATCHLIST_LIMIT = 100


def parse_watchlist(text: str) -> list[str]:
    """Comma-separated NSE/BSE symbols, normalized and de-duplicated in order.

    Every entry needs an exchange suffix (``.NS`` or ``.BO``): the watchlist is
    refreshed from Yahoo Finance, which has no data for bare tickers.
    """
    symbols: list[str] = []
    for item in text.split(","):
        if not item.strip():
            continue
        symbol = parse_symbol(item)
        if not symbol.is_listed:
            raise InvalidSymbolError(
                f"watchlist symbol {symbol} needs an exchange suffix such as .NS or .BO"
            )
        symbols.append(str(symbol))
    unique = list(dict.fromkeys(symbols))
    if len(unique) > WATCHLIST_LIMIT:
        raise InvalidSymbolError(f"the watchlist holds at most {WATCHLIST_LIMIT} symbols")
    return unique
