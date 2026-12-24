"""The symbol type used by every endpoint that takes a stock symbol."""

from typing import Annotated

from pydantic import AfterValidator, BeforeValidator
from trading.market.symbols import normalize_symbol


def _as_text(value: object) -> object:
    return value.strip() if isinstance(value, str) else value


# Accepts RELIANCE.NS (NSE), RELIANCE.BO (BSE) or a bare ticker for synthetic or
# uploaded data, in any case, and passes the canonical upper-case form on.
SymbolParam = Annotated[str, BeforeValidator(_as_text), AfterValidator(normalize_symbol)]
