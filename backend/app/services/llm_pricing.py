"""Estimated cost of an LLM call from its token counts.

Prices are Anthropic's first-party API rates in US dollars per million tokens,
from https://platform.claude.com/docs/en/about-claude/pricing (checked
2026-12-30). Cache writes are priced at the 5-minute rate, 1.25x input; this
platform does not use prompt caching today, so those counts are normally zero.

The estimate is what the daily cap counts. It is not an invoice: check the
Claude Console for billed amounts. A model missing from the table (for example
one the server-side refusal fallback chose) is priced at the highest listed
rates, so the cap never under-counts it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

PRICING_URL = "https://platform.claude.com/docs/en/about-claude/pricing"


@dataclass(frozen=True)
class TokenPrices:
    """US dollars per million tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float


PRICES: dict[str, TokenPrices] = {
    "claude-opus-5-6": TokenPrices(4.00, 20.00, 0.20, 5.00),
    "claude-opus-5-5": TokenPrices(4.00, 20.00, 0.20, 5.00),
    "claude-opus-5": TokenPrices(5.00, 25.00, 0.50, 6.25),
    "claude-opus-4-8": TokenPrices(5.00, 25.00, 0.50, 6.25),
    "claude-opus-4-7": TokenPrices(5.00, 25.00, 0.50, 6.25),
    "claude-sonnet-5-6": TokenPrices(2.00, 10.00, 0.10, 2.50),
    "claude-sonnet-5-5": TokenPrices(2.00, 10.00, 0.10, 2.50),
    "claude-sonnet-5": TokenPrices(2.00, 10.00, 0.20, 2.50),
    "claude-haiku-5-5": TokenPrices(0.10, 0.50, 0.01, 0.125),
    "claude-fable-5-2": TokenPrices(8.00, 40.00, 0.20, 10.00),
}

# The highest rates above, for models the table does not list.
UNKNOWN_MODEL_PRICES = TokenPrices(
    input=max(p.input for p in PRICES.values()),
    output=max(p.output for p in PRICES.values()),
    cache_read=max(p.cache_read for p in PRICES.values()),
    cache_write=max(p.cache_write for p in PRICES.values()),
)


class TokenCounts(Protocol):
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int
    cache_creation_input_tokens: int


def estimate_cost_usd(model: str | None, usage: TokenCounts) -> tuple[float, bool]:
    """The estimated cost and whether the model's price is known."""
    prices = PRICES.get(model or "")
    known = prices is not None
    prices = prices or UNKNOWN_MODEL_PRICES
    cost = (
        usage.input_tokens * prices.input
        + usage.output_tokens * prices.output
        + usage.cache_read_input_tokens * prices.cache_read
        + usage.cache_creation_input_tokens * prices.cache_write
    ) / 1_000_000
    return round(cost, 6), known
