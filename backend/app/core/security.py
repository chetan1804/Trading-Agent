from __future__ import annotations

import secrets

from fastapi import Header, HTTPException, WebSocketException, status
from starlette.requests import HTTPConnection


async def require_api_key(
    connection: HTTPConnection,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> None:
    """Check the `X-API-Key` header on HTTP requests and WebSocket connections."""
    settings = connection.app.state.settings
    if not settings.api_auth_enabled:
        connection.state.audit_actor = "local"
        return
    expected = settings.api_key.get_secret_value() if settings.api_key is not None else ""
    if not x_api_key or not secrets.compare_digest(x_api_key, expected):
        if connection.scope["type"] == "websocket":
            raise WebSocketException(
                code=status.WS_1008_POLICY_VIOLATION, reason="valid API key required"
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="valid API key required",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    connection.state.audit_actor = "api_key"
