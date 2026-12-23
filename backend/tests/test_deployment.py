from app.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient

EXPECTED_SERVICES = {"backend", "postgres", "redis", "market_data", "broker", "model_service"}


class FakeConnection:
    async def __aenter__(self) -> "FakeConnection":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def execute(self, query: object) -> None:
        return None


class FakeDatabase:
    def connect(self) -> FakeConnection:
        return FakeConnection()

    async def dispose(self) -> None:
        return None


class FakeRedis:
    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


def test_deployment_status_endpoint_returns_runtime_summary() -> None:
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        app.state.database_engine = FakeDatabase()
        app.state.redis_client = FakeRedis()
        response = client.get("/api/deployment/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["environment"] in {"development", "production", "staging", "test"}
    assert "broker_mode" in payload
    assert set(payload["services"]) >= EXPECTED_SERVICES
    assert set(payload["services"].values()) == {"ready", "ok"}
    assert "docker_ready" in payload


def test_deployment_status_is_degraded_when_postgres_and_redis_are_unreachable() -> None:
    # The test settings point PostgreSQL and Redis at a closed local port.
    app = create_app(Settings(enable_trading=False))
    with TestClient(app) as client:
        response = client.get("/api/deployment/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["services"]["postgres"] == "unavailable"
    assert payload["services"]["redis"] == "unavailable"
    assert payload["services"]["backend"] == "ready"
