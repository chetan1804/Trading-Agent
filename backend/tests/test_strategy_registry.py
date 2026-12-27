import pytest
from app.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient
from trading.strategies.buy_hold import BuyAndHoldStrategy
from trading.strategies.moving_average import MovingAverageCrossoverStrategy
from trading.strategies.registry import (
    BENCHMARK_STRATEGY_IDS,
    STRATEGIES,
    UnknownStrategyError,
    get_strategy,
    strategies_for,
)


def test_every_rule_strategy_builds_from_its_defaults() -> None:
    for spec in STRATEGIES.values():
        if spec.kind == "rule":
            strategy = spec.build()
            assert strategy.strategy_id
        else:
            assert spec.builder is None
            with pytest.raises(ValueError, match="built from a model"):
                spec.build()


def test_benchmarks_are_rule_strategies_usable_in_single_backtests() -> None:
    for strategy_id in BENCHMARK_STRATEGY_IDS:
        spec = get_strategy(strategy_id, "single")
        assert spec.kind == "rule"


def test_moving_average_parameters_build_and_name_their_inputs() -> None:
    spec = get_strategy("moving_average")

    assert spec.build() == MovingAverageCrossoverStrategy(20, 50)
    assert spec.build({"fast_window": "10", "slow_window": 30.0}) == (
        MovingAverageCrossoverStrategy(10, 30)
    )
    assert spec.required_columns() == {"sma_20", "sma_50"}
    assert spec.required_columns({"fast_window": 10}) == {"sma_10", "sma_50"}
    assert get_strategy("buy_and_hold").build() == BuyAndHoldStrategy()


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ({"window": 5}, "has no parameter window"),
        ({"fast_window": "ten"}, "fast_window must be a number"),
        ({"fast_window": True}, "fast_window must be a number"),
        ({"fast_window": 10.5}, "fast_window must be a whole number"),
        ({"fast_window": float("nan")}, "fast_window must be a finite number"),
        ({"fast_window": 1}, "fast_window must be between 2 and 200"),
        ({"slow_window": 401}, "slow_window must be between 3 and 400"),
        # Each value is in range, but the strategy itself needs fast < slow.
        ({"fast_window": 60, "slow_window": 50}, "fast moving-average window must be smaller"),
    ],
)
def test_bad_parameters_are_refused(given: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        get_strategy("moving_average").build(given)


def test_strategies_are_offered_only_where_they_work() -> None:
    assert [spec.id for spec in strategies_for("single")] == [
        "moving_average",
        "rsi_reversion",
        "momentum",
        "buy_and_hold",
        "registered_model",
    ]
    assert [spec.id for spec in strategies_for("walk_forward")] == [
        "moving_average",
        "rsi_reversion",
        "momentum",
        "ml_probability",
    ]
    assert [spec.id for spec in strategies_for("signals")] == [
        "moving_average",
        "rsi_reversion",
        "momentum",
    ]
    with pytest.raises(
        UnknownStrategyError,
        match="choose one of: moving_average, rsi_reversion, momentum, ml_probability",
    ):
        get_strategy("buy_and_hold", "walk_forward")
    with pytest.raises(UnknownStrategyError, match="unknown strategy 'nope'"):
        get_strategy("nope")


@pytest.fixture
def client():
    with TestClient(create_app(Settings(app_env="test", enable_trading=False))) as test_client:
        yield test_client


def test_strategies_endpoint_lists_the_registry(client: TestClient) -> None:
    payload = client.get("/api/strategies").json()

    by_id = {item["id"]: item for item in payload["strategies"]}
    assert list(by_id) == list(STRATEGIES)
    assert by_id["moving_average"]["modes"] == ["signals", "single", "walk_forward"]
    assert by_id["moving_average"]["parameters"][0] == {
        "name": "fast_window",
        "label": "Fast window (bars)",
        "kind": "int",
        "default": 20,
        "minimum": 2,
        "maximum": 200,
        "description": "Bars in the fast average.",
    }
    assert by_id["registered_model"]["kind"] == "model"
    assert by_id["buy_and_hold"]["parameters"] == []


SINGLE_CHOICES = "moving_average, rsi_reversion, momentum, buy_and_hold, registered_model"


@pytest.mark.parametrize(
    ("path", "strategy_id", "choices"),
    [
        ("/api/backtests/run", "nope", SINGLE_CHOICES),
        ("/api/backtests/run", "ml_probability", SINGLE_CHOICES),
        (
            "/api/backtests/walk-forward",
            "buy_and_hold",
            "moving_average, rsi_reversion, momentum, ml_probability",
        ),
        ("/api/strategies/generate", "buy_and_hold", "moving_average, rsi_reversion, momentum"),
    ],
)
def test_routes_refuse_strategies_they_cannot_run(
    client: TestClient, path: str, strategy_id: str, choices: str
) -> None:
    response = client.get(path, params={"strategy_id": strategy_id, "synthetic": True})

    assert response.status_code == 422
    assert response.json()["detail"].endswith(f"choose one of: {choices}")


def test_strategy_run_checks_the_strategy_before_the_data(client: TestClient) -> None:
    response = client.post("/api/strategies/run", json={"symbol": "TCS.NS", "strategy_id": "nope"})

    assert response.status_code == 422
    assert "unknown strategy 'nope'" in response.json()["detail"]


def test_backtests_compare_against_the_registry_benchmarks(client: TestClient) -> None:
    single = client.get(
        "/api/backtests/run",
        params={"symbol": "DEMO", "strategy_id": "buy_and_hold", "synthetic": True},
    ).json()
    walk_forward = client.get(
        "/api/backtests/walk-forward",
        params={
            "symbol": "DEMO",
            "limit": 120,
            "training_window": 60,
            "validation_window": 20,
            "test_window": 20,
            "step_size": 20,
            "synthetic": True,
        },
    ).json()

    assert single["strategy_id"] == "buy_and_hold"
    assert list(single["comparison"]) == list(BENCHMARK_STRATEGY_IDS)
    assert set(walk_forward["summary"]) == set(BENCHMARK_STRATEGY_IDS)
    assert all(set(fold["comparison"]) == {"buy_and_hold"} for fold in walk_forward["folds"])
