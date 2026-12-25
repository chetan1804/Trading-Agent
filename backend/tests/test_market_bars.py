from datetime import UTC, datetime

import pandas as pd
import pytest
from app.config import Settings
from app.main import create_app
from app.services.market_bars import MarketBars, freshness
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

# 2026-12-24 (Thu) is the last session before Christmas; 25 is a holiday and
# 26-27 a weekend, so the next session is Monday 2026-12-28.
AFTER_CHRISTMAS = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _ist(day: str, hh_mm: str) -> datetime:
    return datetime.fromisoformat(f"{day}T{hh_mm}:00+05:30")


def _records(*days: str, source: str = "yahoo") -> list[dict[str, object]]:
    return [
        {
            "timestamp": f"{day}T03:45:00+00:00",
            "open": 100.0 + index,
            "high": 101.0 + index,
            "low": 99.0 + index,
            "close": 100.0 + index,
            "volume": 1000,
            "source": source,
        }
        for index, day in enumerate(days)
    ]


# 60 consecutive weekday sessions ending 2026-12-24, enough for 50-bar indicators.
SESSIONS = [day.date().isoformat() for day in pd.bdate_range(end="2026-12-24", periods=60)]


@pytest.fixture
def client():
    app = create_app(Settings(app_env="test", enable_trading=False))
    app.state.clock = lambda: AFTER_CHRISTMAS
    with TestClient(app) as test_client:
        app.state.market_data_store = {"TCS.NS": _records(*SESSIONS)}
        yield test_client


@pytest.mark.parametrize(
    "path",
    [
        "/api/market-data/quote",
        "/api/market-data/history",
        "/api/market-data/validate",
        "/api/features/engineer",
        "/api/strategies/generate",
        "/api/backtests/run",
        "/api/backtests/walk-forward",
    ],
)
def test_reads_without_stored_bars_say_how_to_get_data(client: TestClient, path: str) -> None:
    response = client.get(path, params={"symbol": "INFY.NS"})

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert "no stored market data for INFY.NS" in detail
    assert "POST /api/market-data/sync" in detail
    assert "synthetic=true" in detail


def test_stream_without_stored_bars_closes_with_a_reason(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/api/market-data/stream?symbol=INFY.NS") as websocket:
            websocket.receive_json()

    assert closed.value.code == 4404
    assert "INFY.NS" in closed.value.reason


def test_stored_bars_are_labelled_with_source_delay_and_freshness(client: TestClient) -> None:
    quote = client.get("/api/market-data/quote", params={"symbol": "TCS.NS"}).json()
    history = client.get("/api/market-data/history", params={"symbol": "TCS.NS", "limit": 2})

    assert quote["data_source"] == "yahoo"
    assert quote["delayed"] is True
    assert quote["last_price"] == 159.0
    assert quote["freshness"] == {
        "last_bar_at": "2026-12-24T03:45:00+00:00",
        "last_bar_date": "2026-12-24",
        "last_completed_session": "2026-12-24",
        "sessions_behind": 0,
        "stale": False,
    }
    assert history.json()["data"][-1]["source"] == "yahoo"


@pytest.mark.parametrize(
    "path",
    [
        "/api/market-data/validate",
        "/api/features/engineer",
        "/api/strategies/generate",
        "/api/backtests/run",
    ],
)
def test_every_read_uses_and_labels_stored_bars(client: TestClient, path: str) -> None:
    response = client.get(path, params={"symbol": "TCS.NS"})

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["data_source"] == "yahoo"
    assert payload["delayed"] is True
    assert payload["freshness"]["last_bar_date"] == "2026-12-24"


def test_features_leave_the_source_column_out(client: TestClient) -> None:
    payload = client.get("/api/features/engineer", params={"symbol": "TCS.NS"}).json()

    assert "source" not in payload["feature_columns"]


def test_synthetic_is_used_only_when_asked_even_with_stored_bars(client: TestClient) -> None:
    quote = client.get("/api/market-data/quote", params={"symbol": "TCS.NS", "synthetic": True})

    assert quote.status_code == 200
    assert quote.json()["data_source"] == "synthetic"
    assert quote.json()["delayed"] is False
    assert quote.json()["freshness"] is None


def test_mixed_sources_are_all_named(client: TestClient) -> None:
    client.app.state.market_data_store["TCS.NS"] = _records(
        "2026-12-23", source="ingest"
    ) + _records("2026-12-24")

    payload = client.get("/api/market-data/history", params={"symbol": "TCS.NS"}).json()

    assert payload["data_source"] == "ingest+yahoo"


def test_status_reports_stored_data_and_its_absence(client: TestClient) -> None:
    stored = client.get("/api/market-data/status", params={"symbol": "TCS.NS"}).json()
    missing = client.get("/api/market-data/status", params={"symbol": "INFY.NS"}).json()

    assert stored["stored"] is True
    assert stored["bar_count"] == 60
    assert stored["first_bar_at"] == f"{SESSIONS[0]}T03:45:00+00:00"
    assert stored["data_source"] == "yahoo"
    assert stored["freshness"]["stale"] is False
    assert missing == {
        "symbol": "INFY.NS",
        "stored": False,
        "bar_count": 0,
        "first_bar_at": None,
        "data_source": None,
        "delayed": None,
        "freshness": None,
    }


def test_agent_reports_the_stored_bars_it_used(client: TestClient) -> None:
    response = client.post(
        "/api/agents/run",
        json={
            "symbol": "TCS.NS",
            "objective": "context",
            # Passing news keeps the agent from reading stored news from PostgreSQL.
            "news": ["TCS reports steady demand"],
        },
    )

    assert response.status_code == 200, response.text
    used = response.json()["data_used"]
    assert used["market_data_source"] == "stored_bars"
    assert used["stored_bars"]["data_source"] == "yahoo"
    assert used["stored_bars"]["freshness"]["sessions_behind"] == 0


@pytest.mark.parametrize(
    ("now", "expected_session", "behind"),
    [
        # Before the 15:30 close plus the hour Yahoo needs to settle a session.
        (_ist("2026-12-22", "16:29"), "2026-12-21", 0),
        (_ist("2026-12-22", "16:30"), "2026-12-22", 1),
        # Christmas and the weekend are not missed sessions.
        (_ist("2026-12-27", "10:00"), "2026-12-24", 3),
        (_ist("2026-12-28", "17:00"), "2026-12-28", 4),
    ],
)
def test_freshness_counts_completed_sessions_behind(
    now: datetime, expected_session: str, behind: int
) -> None:
    result = freshness(_records("2026-12-18", "2026-12-21"), now)

    assert result["last_bar_date"] == "2026-12-21"
    assert result["last_completed_session"] == expected_session
    assert result["sessions_behind"] == behind
    assert result["stale"] is (behind > 0)


def test_frame_adds_symbol_and_drops_source() -> None:
    frame = MarketBars("TCS.NS", "yahoo", _records("2026-12-21")).frame()

    assert "source" not in frame.columns
    assert frame["symbol"].tolist() == ["TCS.NS"]
