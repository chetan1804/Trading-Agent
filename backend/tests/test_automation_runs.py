"""Run history: each scheduled strategy run and automatic fill pass is recorded."""

from __future__ import annotations

import pytest
from app import main as app_main
from app.services import automation_runs
from fastapi.testclient import TestClient
from test_paper_fills import FILL, RUN, add_bars, later_bar
from test_scheduled_runs import bars, make_client, postgres_client, schedule

RUNS = "/api/automation-runs"


@pytest.fixture
def client():
    test_client = make_client()
    yield test_client
    test_client.__exit__(None, None, None)


def history(client: TestClient, **params: object) -> list[dict]:
    response = client.get(RUNS, params=params)
    assert response.status_code == 200, response.text
    return response.json()["runs"]


def test_a_scheduled_run_is_recorded_with_what_it_did(client: TestClient) -> None:
    schedule(client)
    result = client.post(RUN).json()

    [run] = history(client)

    assert run["id"] == result["id"]
    assert (run["kind"], run["trigger"], run["status"], run["reason"]) == (
        "schedules",
        "manual",
        "ran",
        None,
    )
    assert run["started_at"] == result["started_at"] <= run["finished_at"]
    assert run["symbols"] == ["TCS.NS"]
    assert run["summary"] == {
        "schedules": 1,
        "new_decisions": 1,
        "orders_staged": 1,
        "errors": 0,
    }
    # The list leaves the per-schedule results out unless asked.
    assert "details" not in run
    [listed] = history(client, details=True)
    assert listed["details"] == result["runs"]
    assert client.get(f"{RUNS}/{run['id']}").json() == listed


def test_running_again_on_the_same_bar_is_recorded_as_nothing_new(client: TestClient) -> None:
    schedule(client)
    client.post(RUN)
    client.post(RUN)

    latest, first = history(client)

    assert first["summary"]["orders_staged"] == 1
    assert latest["summary"] == {
        "schedules": 1,
        "new_decisions": 0,
        "orders_staged": 0,
        "errors": 0,
    }


def test_a_fill_pass_is_recorded_with_its_counts(client: TestClient) -> None:
    schedule(client)
    client.post(RUN)
    add_bars(
        client,
        later_bar(1, open_=110, high=112, low=109.5, close=111),
        later_bar(2, open_=109, high=109.5, low=105, close=106),
    )
    result = client.post(FILL).json()

    [run] = history(client, kind="fills", details=True)

    assert run["id"] == result["id"]
    assert run["symbols"] == ["INFY.NS", "TCS.NS"]
    # INFY: its latest bar; TCS: the entry at the open, then its stop-loss.
    assert run["summary"] == {"symbols": 2, "bars": 3, "fills": 2, "cancelled": 0, "errors": 0}
    assert run["details"] == result["symbols"]


def test_errors_are_counted(client: TestClient) -> None:
    schedule(client, "WIPRO.NS")  # no stored bars

    client.post(RUN)

    [run] = history(client)

    assert (run["status"], run["summary"]["errors"]) == ("partial", 1)


def test_skipped_passes_are_recorded_with_the_reason() -> None:
    client = make_client(enable_trading=False)
    try:
        client.post(RUN)
        client.post(FILL)
        runs = history(client)
    finally:
        client.__exit__(None, None, None)

    assert [(r["kind"], r["status"]) for r in runs] == [
        ("fills", "skipped"),
        ("schedules", "skipped"),
    ]
    assert {r["reason"] for r in runs} == {"trading is disabled (ENABLE_TRADING=false)"}


def test_history_is_newest_first_filtered_and_limited(client: TestClient) -> None:
    schedule(client)
    first = client.post(RUN).json()["id"]
    fills = client.post(FILL).json()["id"]
    second = client.post(RUN).json()["id"]

    assert [r["id"] for r in history(client)] == [second, fills, first]
    assert [r["id"] for r in history(client, kind="schedules")] == [second, first]
    assert [r["id"] for r in history(client, limit=1)] == [second]
    assert client.get(RUNS, params={"kind": "orders"}).status_code == 422
    assert client.get(RUNS, params={"limit": 0}).status_code == 422


async def test_passes_after_a_refresh_are_recorded_as_refresh(client: TestClient) -> None:
    schedule(client)

    await app_main._fill_orders_after_refresh(client.app, ["TCS.NS"])
    await app_main._run_schedules_after_refresh(client.app, ["TCS.NS"])

    assert [(r["kind"], r["trigger"]) for r in history(client)] == [
        ("schedules", "refresh"),
        ("fills", "refresh"),
    ]


def test_a_failed_record_does_not_fail_the_run(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(state):
        raise RuntimeError("history store down")

    schedule(client)
    monkeypatch.setattr(automation_runs, "_memory", broken)

    result = client.post(RUN).json()

    assert result["id"] is None
    assert result["runs"][0]["order_id"] is not None


def test_test_mode_keeps_only_the_latest_records(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(automation_runs, "MEMORY_LIMIT", 2)
    ids = [client.post(RUN).json()["id"] for _ in range(3)]

    assert [r["id"] for r in history(client)] == [ids[2], ids[1]]


def test_an_unknown_run_is_404(client: TestClient) -> None:
    assert client.get(f"{RUNS}/nope").status_code == 404


def test_run_history_needs_the_api_key_when_auth_is_on() -> None:
    client = make_client(api_auth_enabled=True, api_key="k" * 32)
    try:
        assert client.get(RUNS).status_code == 401
        assert client.get(RUNS, headers={"X-API-Key": "k" * 32}).status_code == 200
    finally:
        client.__exit__(None, None, None)


@pytest.mark.db
def test_run_history_is_saved_in_postgres() -> None:
    with postgres_client() as client:
        ingest = client.post(
            "/api/market-data/ingest",
            json={
                "symbol": "TCS.NS",
                "bars": [{k: v for k, v in b.items() if k != "source"} for b in bars()],
            },
        )
        assert ingest.status_code == 200, ingest.text
        schedule(client)
        scheduled = client.post(RUN).json()
        filled = client.post(FILL).json()

    # A restarted API reads the history back, newest first.
    with postgres_client() as client:
        runs = history(client, details=True)
        one = client.get(f"{RUNS}/{scheduled['id']}").json()

    assert [r["id"] for r in runs] == [filled["id"], scheduled["id"]]
    assert runs[1]["summary"]["orders_staged"] == 1
    assert runs[1]["details"] == scheduled["runs"]
    assert one["symbols"] == ["TCS.NS"]
