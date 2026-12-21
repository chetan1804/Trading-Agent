"""Rate limits count each client separately, also behind the nginx proxy."""

import hashlib

import httpx
import pytest
from app.config import Settings
from app.main import create_app
from pydantic import ValidationError

NGINX = "172.30.0.10"
GATEWAY = "172.30.0.1"


class CountingRedis:
    """Stand-in for the Redis rate-limit script: counts requests per key."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def eval(self, script: str, key_count: int, *args: object) -> tuple[int, int]:
        keys = [str(key) for key in args[:key_count]]
        for key in keys:
            self.counts[key] = self.counts.get(key, 0) + 1
        return max(self.counts[key] for key in keys), 60


def _key(address: str) -> str:
    identity = hashlib.sha256(f"ip:{address}".encode()).hexdigest()
    return f"rate-limit:v1:{identity}"


async def _counts_by_client(
    peer: str, forwarded_for: list[str | None], *, trusted_proxy_ips: str = "", limit: int = 120
) -> tuple[dict[str, int], list[int]]:
    app = create_app(
        Settings(
            app_env="development",
            trusted_proxy_ips=trusted_proxy_ips,
            rate_limit_requests=limit,
        )
    )
    redis = CountingRedis()
    app.state.redis_client = redis
    transport = httpx.ASGITransport(app=app, client=(peer, 40000))
    statuses = []
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for value in forwarded_for:
            headers = {"X-Forwarded-For": value} if value is not None else {}
            response = await client.get("/api/broker/status", headers=headers)
            statuses.append(response.status_code)
    return redis.counts, statuses


async def test_clients_behind_a_trusted_proxy_are_counted_separately() -> None:
    counts, statuses = await _counts_by_client(
        NGINX, ["203.0.113.5", "203.0.113.5", "198.51.100.7"], trusted_proxy_ips=NGINX
    )

    assert statuses == [200, 200, 200]
    assert counts == {_key("203.0.113.5"): 2, _key("198.51.100.7"): 1}


async def test_a_client_cannot_choose_its_address_through_the_proxy() -> None:
    # nginx appends the real address after anything the client sent.
    counts, _ = await _counts_by_client(
        NGINX, ["1.2.3.4, 203.0.113.5", "5.6.7.8, 203.0.113.5"], trusted_proxy_ips=NGINX
    )

    assert counts == {_key("203.0.113.5"): 2}


async def test_forwarded_addresses_from_other_peers_are_ignored() -> None:
    # Direct calls to the published API port come through the network gateway.
    counts, _ = await _counts_by_client(
        GATEWAY, ["203.0.113.5", "198.51.100.7"], trusted_proxy_ips=NGINX
    )

    assert counts == {_key(GATEWAY): 2}


async def test_without_trusted_proxies_the_connecting_address_is_used() -> None:
    counts, _ = await _counts_by_client(NGINX, ["203.0.113.5", None])

    assert counts == {_key(NGINX): 2}


async def test_one_client_reaching_the_limit_does_not_block_others() -> None:
    _, statuses = await _counts_by_client(
        NGINX,
        ["203.0.113.5", "203.0.113.5", "203.0.113.5", "198.51.100.7"],
        trusted_proxy_ips=NGINX,
        limit=2,
    )

    assert statuses == [200, 200, 429, 200]


def test_trusted_proxy_networks_are_accepted() -> None:
    settings = Settings(trusted_proxy_ips=" 172.30.0.10 , 10.0.0.0/8,::1 ")

    assert settings.trusted_proxies == ["172.30.0.10", "10.0.0.0/8", "::1"]


@pytest.mark.parametrize(("value", "message"), [("*", "not \\*"), ("nginx", "not an IP")])
def test_unsafe_or_invalid_trusted_proxies_are_refused(value: str, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(trusted_proxy_ips=value)
