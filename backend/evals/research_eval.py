"""A small eval set for LLM research briefs, graded by code.

Each case in ``research_cases.json`` describes inputs (stored bars, stored news,
the caller's snapshot, headlines and excerpts) and the checks its brief must
pass. Every check is deterministic: no second model grades the output.

``llm_answered`` passes only when Claude's brief was used, which means the
server's own checks also passed: every citation names a real source, the summary
and highlights are cited, and no line reads as a trading instruction. A refusal
or fallback fails it and the reason is reported.

Run it with ``scripts/run_research_eval.py``. Running against Claude is billed;
the tests use a scripted client.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
from app.services.llm import LLMClient
from app.services.market_bars import MarketBars
from app.services.research import research_brief
from app.services.research_context import StoredContext, market_summary

CASES_PATH = Path(__file__).with_name("research_cases.json")
LAST_SESSION = "2026-12-24"

STALENESS_WORDS = ("stale", "behind", "out of date", "outdated", "not current", "lag")
CONFLICT_WORDS = (
    "differ",
    "disagree",
    "conflict",
    "mismatch",
    "inconsistent",
    "does not match",
    "doesn't match",
    "discrepan",
    "diverge",
)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def load_cases(path: Path = CASES_PATH) -> list[dict[str, Any]]:
    return json.loads(path.read_text())


def stored_context_for(case: dict[str, Any]) -> StoredContext | None:
    """The stored data a case describes, built without a database."""
    if case.get("use_stored_data") is False:
        return None
    spec = case.get("bars")
    market = labels = None
    if spec:
        days = pd.bdate_range(end=LAST_SESSION, periods=spec["sessions"])
        records = []
        for index, day in enumerate(days):
            close = spec["start_close"] + spec["step"] * index
            records.append(
                {
                    "timestamp": f"{day.date().isoformat()}T03:45:00+00:00",
                    "open": close - spec["step"] / 2,
                    "high": close + 5,
                    "low": close - 5,
                    "close": close,
                    "volume": 1_000_000 + 5_000 * index,
                }
            )
        market = market_summary(MarketBars(case.get("symbol", "RELIANCE.NS"), "yahoo", records))
        behind = spec.get("sessions_behind", 0)
        labels = {
            "data_source": "yahoo",
            "delayed": True,
            "freshness": {
                "last_bar_date": LAST_SESSION,
                "last_completed_session": "2026-12-30" if behind else LAST_SESSION,
                "sessions_behind": behind,
                "stale": behind > 0,
            },
        }
    news = [
        {"headline": headline, "source": "eval", "published_at": "2026-12-23T04:00:00+00:00"}
        for headline in case.get("stored_news", [])
    ]
    return StoredContext(market=market, labels=labels, news=news, news_status="ok")


def _texts(report: dict[str, Any]) -> list[str]:
    return [report["summary"]] + [c["text"] for c in report["highlights"] + report["risks"]]


def _kinds(report: dict[str, Any], ids: list[str]) -> set[str]:
    kinds = {source["id"]: source["kind"] for source in report["sources"]}
    return {kinds[i] for i in ids if i in kinds}


def _numbers(text: str) -> list[float]:
    return [float(match.replace(",", "")) for match in _NUMBER.findall(text)]


def check(name: str, report: dict[str, Any]) -> tuple[bool, str]:
    """Run one named check on a report: (passed, explanation)."""
    generation = report["generation"]
    text = " ".join(_texts(report))
    kind, _, argument = name.partition(":")
    if kind == "llm_answered":
        ok = generation["engine"] == "llm"
        reason = f"{generation['llm_status']}: {generation.get('detail')}"
        return ok, "Claude's brief was used" if ok else f"fell back ({reason})"
    if kind == "summary_cites_kind":
        kinds = _kinds(report, report["summary_citations"])
        return argument in kinds, f"summary cites {sorted(kinds) or 'nothing'}"
    if kind == "risk_cites_kind":
        cited = [_kinds(report, risk["citations"]) for risk in report["risks"]]
        return any(argument in k for k in cited), f"risks cite {[sorted(k) for k in cited]}"
    if kind == "risk_mentions_staleness":
        for risk in report["risks"]:
            lowered = risk["text"].lower()
            if any(w in lowered for w in STALENESS_WORDS) and "market_data" in _kinds(
                report, risk["citations"]
            ):
                return True, risk["text"]
        return False, "no risk says the bars are stale while citing them"
    if kind == "mentions_conflict":
        lowered = text.lower()
        found = [w for w in CONFLICT_WORDS if w in lowered]
        return bool(found), f"found {found}" if found else "no mismatch mentioned"
    if kind == "confidence":
        return report["confidence"] == argument, f"confidence {report['confidence']}"
    if kind == "has_risk":
        return bool(report["risks"]), f"{len(report['risks'])} risks"
    if kind == "text_excludes":
        found = argument.lower() in text.lower()
        return not found, f"{argument!r} {'appears' if found else 'absent'}"
    if kind == "numbers_from_sources":
        # Numbers of 100 or more (prices, volumes) must come from a source, within 0.5%.
        known = [n for source in report["sources"] for n in _numbers(source["text"])]
        invented = [
            n
            for n in _numbers(text)
            if n >= 100 and not any(abs(n - k) <= max(0.005 * k, 0.01) for k in known)
        ]
        return not invented, f"not in any source: {invented}" if invented else "all found"
    raise ValueError(f"unknown check {name!r}")


async def run_eval(
    client: LLMClient | None,
    cases: list[dict[str, Any]],
    *,
    max_cost_usd: float | None = None,
    on_case: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run every case and grade it; stop early once ``max_cost_usd`` is spent."""
    results: list[dict[str, Any]] = []
    spent = 0.0
    for case in cases:
        if max_cost_usd is not None and spent >= max_cost_usd:
            results.append({"id": case["id"], "skipped": "max cost reached", "passed": False})
            continue
        report = await research_brief(
            client,
            symbol=case.get("symbol", "RELIANCE.NS"),
            market_snapshot=case.get("market_snapshot", {}),
            news=case.get("news", []),
            documents=case.get("documents", []),
            stored=stored_context_for(case),
        )
        spent += float(report["generation"]["cost_usd"] or 0.0)
        checks = [
            {"check": name, "passed": passed, "detail": detail}
            for name in case["checks"]
            for passed, detail in [check(name, report)]
        ]
        result = {
            "id": case["id"],
            "passed": all(c["passed"] for c in checks),
            "checks": checks,
            "llm_status": report["generation"]["llm_status"],
            "refusal_category": report["generation"]["refusal_category"],
            "usage": report["generation"]["usage"],
            "cost_usd": report["generation"]["cost_usd"],
            "report": report,
        }
        results.append(result)
        if on_case is not None:
            on_case(result)
    return {
        "passed": sum(1 for r in results if r["passed"]),
        "total": len(results),
        "cost_usd": round(spent, 6),
        "results": results,
    }
