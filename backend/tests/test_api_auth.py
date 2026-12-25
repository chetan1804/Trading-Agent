"""With API auth enabled, every route except the health checks needs the key."""

import re

import pytest
from app.config import Settings
from app.main import create_app
from fastapi.routing import APIWebSocketRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

API_KEY = "k" * 40
PUBLIC_PATHS = {"/health", "/health/ready"}


def _app():
    return create_app(Settings(app_env="test", api_auth_enabled=True, api_key=API_KEY))


def _private_routes() -> list[tuple[str, str]]:
    """List every HTTP route from the OpenAPI schema, which covers all routers."""
    routes = [
        (method.upper(), re.sub(r"\{[^}]+\}", "test-id", path))
        for path, operations in _app().openapi()["paths"].items()
        if path not in PUBLIC_PATHS
        for method in operations
    ]
    assert len(routes) > 40
    return routes


def _websocket_paths() -> list[str]:
    routes = []
    for route in _app().routes:
        # Included routers are wrapped; their routes are on the original router.
        router = getattr(route, "original_router", None)
        routes.extend(router.routes if router is not None else [route])
    return [route.path for route in routes if isinstance(route, APIWebSocketRoute)]


@pytest.mark.parametrize(("method", "path"), _private_routes())
def test_private_routes_reject_requests_without_the_key(method: str, path: str) -> None:
    with TestClient(_app()) as client:
        missing = client.request(method, path)
        wrong = client.request(method, path, headers={"X-API-Key": "x" * 40})

    assert missing.status_code == 401, missing.text
    assert wrong.status_code == 401, wrong.text
    assert missing.headers["WWW-Authenticate"] == "ApiKey"


@pytest.mark.parametrize(
    "path", ["/api/dashboard/overview", "/api/portfolio/summary", "/api/monitoring/overview"]
)
def test_dashboard_routes_answer_with_the_key(path: str) -> None:
    with TestClient(_app()) as client:
        response = client.get(path, headers={"X-API-Key": API_KEY})

    assert response.status_code == 200, response.text


def test_health_checks_stay_public() -> None:
    with TestClient(_app()) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/health/ready").status_code != 401


def test_every_websocket_route_needs_the_key() -> None:
    paths = _websocket_paths()
    assert paths == ["/api/market-data/stream"]

    with TestClient(_app()) as client:
        with pytest.raises(WebSocketDisconnect) as refused:
            with client.websocket_connect(paths[0]) as websocket:
                websocket.receive_json()
        with client.websocket_connect(
            f"{paths[0]}?max_updates=1&interval_ms=100&synthetic=true",
            headers={"X-API-Key": API_KEY},
        ) as websocket:
            quote = websocket.receive_json()

    assert refused.value.code == 1008
    assert quote["last_price"] > 0


def test_write_requests_are_audited_with_the_key_holder() -> None:
    app = _app()
    with TestClient(app) as client:
        client.post("/api/risk/evaluate", json={}, headers={"X-API-Key": API_KEY})
        client.post("/api/risk/evaluate", json={})

    actors = [
        (event["path"], event["actor"], event["status_code"]) for event in app.state.audit_events
    ]
    assert actors == [
        ("/api/risk/evaluate", "api_key", 422),
        ("/api/risk/evaluate", "anonymous", 401),
    ]
