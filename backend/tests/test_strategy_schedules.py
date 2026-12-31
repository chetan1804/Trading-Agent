"""Strategy schedules: which strategy runs on which symbol after each daily refresh."""

from __future__ import annotations

import pytest
from app.api.routes.schedules import MAX_SCHEDULES
from app.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient

PATH = "/api/strategy-schedules"


def make_client(**settings: object) -> TestClient:
    values: dict[str, object] = {"app_env": "test", "enable_trading": False}
    values.update(settings)
    return TestClient(create_app(Settings(**values)))


@pytest.fixture
def client():
    with make_client(market_data_watchlist="TCS.NS") as test_client:
        yield test_client


def test_a_schedule_stores_the_full_parameter_set(client: TestClient) -> None:
    response = client.post(
        PATH,
        json={
            "symbol": "tcs.ns",
            "strategy_id": "moving_average",
            "parameters": {"fast_window": 10},
        },
    )

    assert response.status_code == 201
    schedule = response.json()
    assert schedule["symbol"] == "TCS.NS"
    assert schedule["strategy_id"] == "moving_average"
    assert schedule["parameters"] == {"fast_window": 10, "slow_window": 50}
    assert schedule["stop_loss_fraction"] == 0.02
    assert schedule["enabled"] is True
    assert schedule["in_watchlist"] is True
    assert schedule["note"] is None
    assert schedule["created_at"] == schedule["updated_at"]


def test_symbols_outside_the_watchlist_get_a_note(client: TestClient) -> None:
    schedule = client.post(PATH, json={"symbol": "INFY.NS", "strategy_id": "momentum"}).json()

    assert schedule["in_watchlist"] is False
    assert "not in MARKET_DATA_WATCHLIST" in schedule["note"]


def test_schedules_are_listed_by_symbol_then_strategy(client: TestClient) -> None:
    for symbol, strategy in [
        ("TCS.NS", "rsi_reversion"),
        ("INFY.NS", "momentum"),
        ("TCS.NS", "moving_average"),
    ]:
        assert (
            client.post(PATH, json={"symbol": symbol, "strategy_id": strategy}).status_code == 201
        )

    body = client.get(PATH).json()

    assert body["count"] == 3
    assert [(s["symbol"], s["strategy_id"]) for s in body["schedules"]] == [
        ("INFY.NS", "momentum"),
        ("TCS.NS", "moving_average"),
        ("TCS.NS", "rsi_reversion"),
    ]
    assert body["trading_enabled"] is False


def test_one_schedule_per_symbol_and_strategy(client: TestClient) -> None:
    client.post(PATH, json={"symbol": "TCS.NS", "strategy_id": "momentum"})
    again = client.post(
        PATH, json={"symbol": "TCS.NS", "strategy_id": "momentum", "parameters": {"lookback": 5}}
    )

    assert again.status_code == 409
    assert again.json()["detail"] == "TCS.NS already has a momentum schedule; change that one"
    assert client.get(PATH).json()["count"] == 1


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"symbol": "TCS.NS", "strategy_id": "no_such"}, "no_such"),
        (
            {
                "symbol": "TCS.NS",
                "strategy_id": "moving_average",
                "parameters": {"fast_window": 60, "slow_window": 50},
            },
            "moving_average:",
        ),
        (
            {"symbol": "TCS.NS", "strategy_id": "momentum", "parameters": {"unknown": 1}},
            "momentum:",
        ),
    ],
)
def test_invalid_schedules_are_rejected(client: TestClient, body: dict, detail: str) -> None:
    response = client.post(PATH, json=body)

    assert response.status_code == 422
    assert detail in response.json()["detail"]
    assert client.get(PATH).json()["count"] == 0


def test_bad_fields_are_rejected(client: TestClient) -> None:
    for body in (
        {"symbol": "TCS NS", "strategy_id": "momentum"},
        {"symbol": "TCS.NS", "strategy_id": "momentum", "stop_loss_fraction": 0},
        {"symbol": "TCS.NS", "strategy_id": "momentum", "stop_loss_fraction": 1},
    ):
        assert client.post(PATH, json=body).status_code == 422


def test_a_schedule_can_be_paused_and_changed(client: TestClient) -> None:
    created = client.post(PATH, json={"symbol": "TCS.NS", "strategy_id": "moving_average"}).json()
    url = f"{PATH}/{created['id']}"

    paused = client.patch(url, json={"enabled": False}).json()
    assert paused["enabled"] is False
    assert paused["parameters"] == {"fast_window": 20, "slow_window": 50}

    changed = client.patch(
        url, json={"parameters": {"slow_window": 100}, "stop_loss_fraction": 0.05}
    )
    assert changed.status_code == 200
    assert changed.json()["parameters"] == {"fast_window": 20, "slow_window": 100}
    assert changed.json()["stop_loss_fraction"] == 0.05
    assert changed.json()["enabled"] is False


def test_invalid_changes_leave_the_schedule_as_it_was(client: TestClient) -> None:
    created = client.post(PATH, json={"symbol": "TCS.NS", "strategy_id": "moving_average"}).json()
    url = f"{PATH}/{created['id']}"

    response = client.patch(url, json={"parameters": {"fast_window": 80}, "enabled": False})

    assert response.status_code == 422
    [schedule] = client.get(PATH).json()["schedules"]
    assert schedule["parameters"] == {"fast_window": 20, "slow_window": 50}
    assert schedule["enabled"] is True


def test_a_schedule_can_be_removed(client: TestClient) -> None:
    created = client.post(PATH, json={"symbol": "TCS.NS", "strategy_id": "momentum"}).json()
    url = f"{PATH}/{created['id']}"

    assert client.delete(url).status_code == 204
    assert client.get(PATH).json()["count"] == 0
    assert client.delete(url).status_code == 404
    assert client.patch(url, json={"enabled": True}).status_code == 404


def test_the_number_of_schedules_is_capped(client: TestClient) -> None:
    client.app.state.strategy_schedules = {
        str(index): {"id": str(index), "symbol": f"S{index}.NS", "strategy_id": "momentum"}
        for index in range(MAX_SCHEDULES)
    }
    response = client.post(PATH, json={"symbol": "TCS.NS", "strategy_id": "momentum"})

    assert response.status_code == 422
    assert response.json()["detail"] == f"at most {MAX_SCHEDULES} schedules"


def test_saving_a_schedule_places_no_orders(client: TestClient) -> None:
    client.post(PATH, json={"symbol": "TCS.NS", "strategy_id": "momentum"})

    assert client.get("/api/paper-trading/orders").json()["orders"] == []
    assert client.get("/api/strategies/decisions").json()["count"] == 0


def test_schedules_need_the_api_key_when_auth_is_on() -> None:
    with make_client(api_auth_enabled=True, api_key="k" * 32) as client:
        assert client.get(PATH).status_code == 401
        assert (
            client.post(PATH, json={"symbol": "TCS.NS", "strategy_id": "momentum"}).status_code
            == 401
        )
        assert client.get(PATH, headers={"X-API-Key": "k" * 32}).status_code == 200


@pytest.mark.db
def test_schedules_are_kept_in_postgres() -> None:
    with TestClient(create_app(Settings(enable_trading=False))) as client:
        created = client.post(
            PATH, json={"symbol": "TCS.NS", "strategy_id": "rsi_reversion", "enabled": False}
        )
        assert created.status_code == 201
        schedule_id = created.json()["id"]
        duplicate = client.post(PATH, json={"symbol": "TCS.NS", "strategy_id": "rsi_reversion"})
        changed = client.patch(
            f"{PATH}/{schedule_id}", json={"enabled": True, "parameters": {"oversold": 25}}
        )
        listed = client.get(PATH).json()
        removed = client.delete(f"{PATH}/{schedule_id}")
        after = client.get(PATH).json()

    assert duplicate.status_code == 409
    assert changed.json()["enabled"] is True
    assert changed.json()["parameters"]["oversold"] == 25
    assert changed.json()["updated_at"] >= changed.json()["created_at"]
    assert listed["count"] == 1
    assert listed["schedules"][0]["parameters"] == {
        "rsi_window": 14,
        "oversold": 25,
        "overbought": 70,
    }
    assert removed.status_code == 204
    assert after["count"] == 0
