"""Research grounded in stored bars, indicators computed from them, and stored news."""

from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import pytest
from app.config import Settings
from app.main import create_app
from app.services.llm import LLMResult, ScriptedLLMClient
from app.services.market_bars import MarketBars
from app.services.research import build_sources
from app.services.research_context import StoredContext, load_stored_context, market_summary
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

# 60 weekday sessions ending Thursday 2026-12-24 (25th is a holiday, 26-27 a weekend).
SESSIONS = [day.date().isoformat() for day in pd.bdate_range(end="2026-12-24", periods=60)]
UP_TO_DATE = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
# Tuesday after the 28th and 29th sessions have settled: two sessions behind.
TWO_BEHIND = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)


def bars(count: int = 60) -> list[dict[str, object]]:
    return [
        {
            "timestamp": f"{day}T03:45:00+00:00",
            "open": 100.0 + index,
            "high": 101.0 + index,
            "low": 99.0 + index,
            "close": 100.0 + index,
            "volume": 1000 + index,
            "source": "yahoo",
        }
        for index, day in enumerate(SESSIONS[-count:])
    ]


def make_client(now: datetime = UP_TO_DATE, llm: ScriptedLLMClient | None = None):
    app = create_app(Settings(app_env="test", enable_trading=False))
    app.state.clock = lambda: now
    client = TestClient(app)
    client.__enter__()
    app.state.market_data_store = {"TCS.NS": bars()}
    app.state.llm_client = llm
    return client


@pytest.fixture
def client():
    test_client = make_client()
    yield test_client
    test_client.app.state.llm_client = None
    test_client.__exit__(None, None, None)


def test_market_summary_reads_the_last_stored_bar() -> None:
    summary = market_summary(MarketBars("TCS.NS", "yahoo", bars()))

    assert summary["last_close"] == 159.0
    assert summary["last_bar_date"] == "2026-12-24"
    assert summary["first_bar_date"] == SESSIONS[0]
    assert summary["bar_count"] == 60
    assert summary["change_1d_pct"] == pytest.approx((159 / 158 - 1) * 100)
    assert summary["return_5d_pct"] == pytest.approx((159 / 154 - 1) * 100)
    assert summary["return_20d_pct"] == pytest.approx((159 / 139 - 1) * 100)
    assert (summary["range_high"], summary["range_low"]) == (160.0, 99.0)
    assert summary["sma_20"] == pytest.approx(sum(range(140, 160)) / 20)
    assert summary["volume"] == 1059.0
    assert summary["avg_volume_20"] == pytest.approx(sum(range(1040, 1060)) / 20)
    assert {"rsi_14", "sma_50", "ema_20", "macd_line", "atr_14", "volatility_20_pct"} <= set(
        summary
    )


def test_long_history_uses_the_most_recent_300_bars() -> None:
    days = pd.bdate_range(end="2026-12-24", periods=320)
    records = [
        {
            "timestamp": f"{day.date().isoformat()}T03:45:00+00:00",
            "open": 100.0 + index,
            "high": 101.0 + index,
            "low": 99.0 + index,
            "close": 100.0 + index,
            "volume": 1000,
        }
        for index, day in enumerate(days)
    ]
    summary = market_summary(MarketBars("TCS.NS", "yahoo", records))

    assert summary["bar_count"] == 300
    assert summary["first_bar_date"] == days[20].date().isoformat()
    assert summary["last_close"] == 419.0
    # The range covers the last 250 sessions only.
    assert summary["range_sessions"] == 250
    assert summary["range_low"] == 99.0 + 70


def test_short_history_leaves_out_what_it_cannot_compute() -> None:
    summary = market_summary(MarketBars("TCS.NS", "yahoo", bars(3)))

    assert summary["bar_count"] == 3
    assert summary["change_1d_pct"] == pytest.approx((102 / 101 - 1) * 100)
    for key in ("return_5d_pct", "return_20d_pct", "avg_volume_20", "sma_20", "sma_50"):
        assert key not in summary


def stored_context(**overrides: object) -> StoredContext:
    values: dict[str, object] = {
        "market": market_summary(MarketBars("TCS.NS", "yahoo", bars())),
        "labels": {
            "data_source": "yahoo",
            "delayed": True,
            "freshness": {
                "last_bar_date": "2026-12-24",
                "last_completed_session": "2026-12-24",
                "sessions_behind": 0,
                "stale": False,
            },
        },
        "news": [
            {
                "headline": "TCS signs a cloud deal.",
                "source": "wire",
                "published_at": "2026-12-23T04:00:00+00:00",
            },
            {"headline": "tcs wins an order ", "source": "wire", "published_at": None},
        ],
        "news_status": "ok",
    }
    values.update(overrides)
    return StoredContext(**values)  # type: ignore[arg-type]


def test_stored_sources_come_first_and_stored_news_skips_caller_duplicates() -> None:
    sources = build_sources(
        {"price": 160}, ["TCS wins an order"], ["Guidance unchanged."], stored_context()
    )

    assert [(s.id, s.kind, s.meta["origin"]) for s in sources] == [
        ("S1", "market_data", "stored_bars"),
        ("S2", "indicators", "stored_bars"),
        ("S3", "market_snapshot", "caller"),
        ("S4", "news", "caller"),
        ("S5", "news", "stored_news"),
        ("S6", "document", "caller"),
    ]
    market, indicators, news = sources[0], sources[1], sources[4]
    assert "Last close INR 159.00 on 2026-12-24." in market.text
    assert "delayed end-of-day data; 60 bars" in market.text
    assert "the bars are up to date" in market.text
    assert market.meta["data_source"] == "yahoo"
    assert indicators.text.startswith("Indicators computed from the stored bars as of 2026-12-24")
    assert "SMA(20) INR 149.50 (close above it)" in indicators.text
    assert news.text == "TCS signs a cloud deal."
    assert news.meta == {
        "origin": "stored_news",
        "source": "wire",
        "published_at": "2026-12-23T04:00:00+00:00",
    }


def test_stale_bars_are_marked_in_the_source_text() -> None:
    labels = {
        "data_source": "yahoo",
        "freshness": {
            "last_bar_date": "2026-12-24",
            "last_completed_session": "2026-12-29",
            "sessions_behind": 2,
            "stale": True,
        },
    }
    [market, *_] = build_sources({}, [], [], stored_context(labels=labels, news=[]))
    assert "the bars are STALE, 2 session(s) behind." in market.text


def test_endpoint_grounds_the_rule_based_brief_in_stored_bars(client: TestClient) -> None:
    response = client.post("/api/ai/research", json={"symbol": "TCS.NS"})

    assert response.status_code == 200
    body = response.json()
    assert [s["kind"] for s in body["sources"]] == ["market_data", "indicators"]
    assert body["data_used"] == {
        "stored_data": True,
        "market_data": {
            "data_source": "yahoo",
            "delayed": True,
            "freshness": {
                "last_bar_at": "2026-12-24T03:45:00+00:00",
                "last_bar_date": "2026-12-24",
                "last_completed_session": "2026-12-24",
                "sessions_behind": 0,
                "stale": False,
            },
        },
        "stored_bars": 60,
        # The test app has no database.
        "stored_news": 0,
        "news_status": "unavailable",
    }
    highlights = {item["text"]: item["citations"] for item in body["highlights"]}
    assert highlights["Price: INR 159.00"] == ["S1"]
    assert highlights["Volume: 1,059"] == ["S1"]
    assert body["summary_citations"] == ["S1"]


def test_caller_numbers_win_and_are_cited_as_the_callers(client: TestClient) -> None:
    body = client.post(
        "/api/ai/research",
        json={"symbol": "TCS.NS", "market_snapshot": {"price": 170}},
    ).json()

    highlights = {item["text"]: item["citations"] for item in body["highlights"]}
    assert highlights["Price: INR 170.00"] == ["S3"]
    assert next(text for text in highlights if text.startswith("Change:"))
    assert highlights["Volume: 1,059"] == ["S1"]
    assert body["summary_citations"] == ["S3", "S1"]


def test_stale_bars_add_a_cited_risk() -> None:
    client = make_client(now=TWO_BEHIND)
    try:
        body = client.post("/api/ai/research", json={"symbol": "TCS.NS"}).json()
    finally:
        client.__exit__(None, None, None)

    assert body["data_used"]["market_data"]["freshness"]["sessions_behind"] == 2
    assert body["risks"][0] == {
        "text": (
            "Stored bars end on 2026-12-24, 2 session(s) behind; sync them before relying "
            "on these numbers."
        ),
        "citations": ["S1"],
    }


def test_stored_data_can_be_left_out(client: TestClient) -> None:
    body = client.post(
        "/api/ai/research", json={"symbol": "TCS.NS", "use_stored_data": False}
    ).json()

    assert body["sources"] == []
    assert body["data_used"] == {"stored_data": False}


def test_claude_is_asked_with_stored_data_and_may_cite_it() -> None:
    answer = {
        "summary": {"text": "Close rose to 159 above its 20-session average.", "citations": ["S1"]},
        "highlights": [{"text": "RSI is elevated.", "citations": ["S2"]}],
        "risks": [],
        "confidence": "low",
    }
    llm = ScriptedLLMClient([LLMResult(status="ok", model="claude-test", data=answer)])
    client = make_client(llm=llm)
    try:
        body = client.post("/api/ai/research", json={"symbol": "TCS.NS"}).json()
    finally:
        client.app.state.llm_client = None
        client.__exit__(None, None, None)

    assert body["provider"] == "anthropic"
    assert body["summary_citations"] == ["S1"]
    [request] = llm.requests
    assert '<source id="S1" kind="market_data">' in request.prompt
    assert '<source id="S2" kind="indicators">' in request.prompt
    assert "Last close INR 159.00" in request.prompt
    assert "market_data and indicators are computed from this platform's" in request.system


async def test_news_storage_errors_leave_the_rest_of_the_context() -> None:
    class BrokenSession:
        async def __aenter__(self):
            raise OperationalError("SELECT", {}, ConnectionRefusedError())

        async def __aexit__(self, *args: object) -> None:
            return None

    app = create_app(Settings(app_env="test", enable_trading=False))
    app.state.clock = lambda: UP_TO_DATE
    app.state.market_data_store = {"TCS.NS": bars()}
    app.state.database_session_factory = BrokenSession

    context = await load_stored_context(app.state, "TCS.NS")

    assert context.news == []
    assert context.news_status == "unavailable"
    assert context.market is not None and context.market["last_close"] == 159.0


@pytest.mark.db
def test_stored_news_becomes_dated_sources() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        ingest = client.post(
            "/api/news/ingest",
            json={
                "articles": [
                    {
                        "symbol": "TCS.NS",
                        "source": "wire",
                        "headline": "TCS signs a cloud deal.",
                        "published_at": "2026-12-23T04:00:00Z",
                    },
                    {
                        "symbol": "TCS.NS",
                        "source": "wire",
                        "headline": "TCS wins an order.",
                        "published_at": "2026-12-22T04:00:00Z",
                    },
                    {
                        "symbol": "INFY.NS",
                        "source": "wire",
                        "headline": "Infosys news.",
                        "published_at": "2026-12-23T04:00:00Z",
                    },
                ]
            },
        )
        assert ingest.status_code == 200
        body = client.post(
            "/api/ai/research",
            json={"symbol": "TCS.NS", "news": ["TCS wins an order."]},
        ).json()

    news = [s for s in body["sources"] if s["kind"] == "news"]
    assert [(s["text"], s["meta"]["origin"]) for s in news] == [
        ("TCS wins an order.", "caller"),
        ("TCS signs a cloud deal.", "stored_news"),
    ]
    assert news[1]["meta"]["source"] == "wire"
    assert news[1]["meta"]["published_at"].startswith("2026-12-23T04:00:00")
    assert body["data_used"]["stored_news"] == 2
    assert body["data_used"]["news_status"] == "ok"
