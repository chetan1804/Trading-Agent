from __future__ import annotations

import math
from typing import Any


class MarketResearchAssistant:
    def __init__(self, provider: str = "local") -> None:
        self.provider = provider

    @classmethod
    def default(cls) -> MarketResearchAssistant:
        return cls(provider="local")

    def generate_report(
        self,
        *,
        symbol: str,
        market_snapshot: dict[str, Any] | None = None,
        news: list[str] | None = None,
        documents: list[str] | None = None,
    ) -> dict[str, Any]:
        snapshot = market_snapshot or {}
        price = self._finite_float(snapshot.get("price"))
        change_pct = self._finite_float(snapshot.get("change_pct"))
        volume = self._finite_float(snapshot.get("volume"))

        news_items = [item.strip() for item in (news or []) if item and item.strip()]
        doc_items = [item.strip() for item in (documents or []) if item and item.strip()]
        normalized_symbol = symbol.strip().upper()

        if change_pct is not None and change_pct > 0:
            momentum = "bullish"
            direction = "uptrend"
        elif change_pct is not None and change_pct < 0:
            momentum = "bearish"
            direction = "downtrend"
        else:
            momentum = "neutral"
            direction = "sideways"

        summary_parts = [
            f"{normalized_symbol or 'The symbol'} is showing {momentum} momentum "
            f"with a {direction} bias.",
        ]
        if price is not None:
            if volume is not None:
                summary_parts.append(
                    f"The latest price is INR {price:,.2f} on volume of {volume:,.0f}."
                )
            else:
                summary_parts.append(f"The latest price is INR {price:,.2f}.")
        elif volume is not None:
            summary_parts.append(f"The supplied volume is {volume:,.0f}.")
        if change_pct is not None:
            summary_parts.append(f"Recent change is {change_pct:+.2f}%.")
        if news_items:
            summary_parts.append(f"News flow supports: {news_items[0]}")
        if doc_items:
            summary_parts.append(f"Research context: {doc_items[0]}")

        summary = " ".join(summary_parts)

        risks = []
        if change_pct is not None and change_pct > 3.0:
            risks.append("Extended momentum can reverse quickly if volume fades.")
        elif change_pct is not None and change_pct < -3.0:
            risks.append("Downside pressure may accelerate without support from volume.")
        elif change_pct is None:
            risks.append("Recent change is unavailable; momentum cannot be confirmed.")
        else:
            risks.append("Price action remains mixed; watch confirmation before adding exposure.")

        if not news_items:
            risks.append(
                "No fresh headline catalysts are available, so sentiment remains less certain."
            )

        highlights = []
        if price is not None:
            highlights.append(f"Price: INR {price:,.2f}")
        if change_pct is not None:
            highlights.append(f"Change: {change_pct:+.2f}%")
        if volume is not None:
            highlights.append(f"Volume: {volume:,.0f}")
        if news_items:
            highlights.append(f"Headline: {news_items[0]}")
        if doc_items:
            highlights.append(f"Context: {doc_items[0]}")

        return {
            "symbol": normalized_symbol,
            "provider": self.provider,
            "summary": summary,
            "risks": risks,
            "highlights": highlights[:5],
            "confidence": "medium" if summary else "low",
            "market_snapshot": snapshot,
        }

    @staticmethod
    def _finite_float(value: Any) -> float | None:
        if value is None:
            return None
        try:
            parsed = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return parsed if math.isfinite(parsed) else None
