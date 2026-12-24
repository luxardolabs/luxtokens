"""The OTLP token check's rate limit counts the real client: behind uvicorn's proxy-header handling,
a client the server does not trust cannot pick a fresh bucket with its own X-Forwarded-For, and the
trusted edge's forwarded address is the one counted."""

import httpx
import pytest
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app

METRICS = "/api/v1/otlp/v1/metrics"
EDGE = "172.30.1.2"


@pytest.fixture(autouse=True)
def three_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    limiter.reset()
    monkeypatch.setattr(settings.otlp, "rate_limit", "3/minute")


def served_through(peer: str) -> httpx.AsyncClient:
    """The app as uvicorn serves it in prod (proxy_headers, FORWARDED_ALLOW_IPS = the edge),
    reached from `peer`."""
    proxied = ProxyHeadersMiddleware(app, trusted_hosts=EDGE)
    transport = httpx.ASGITransport(app=proxied, client=(peer, 40000))
    return httpx.AsyncClient(transport=transport, base_url="http://localhost")


async def guess(client: httpx.AsyncClient, forwarded_for: str) -> int:
    r = await client.post(
        METRICS,
        content=b"",
        headers={
            "Authorization": "Bearer " + "x" * 40,
            "Content-Type": "application/x-protobuf",
            "X-Forwarded-For": forwarded_for,
        },
    )
    return r.status_code


async def test_an_untrusted_client_rotating_x_forwarded_for_is_still_limited() -> None:
    async with served_through("10.0.0.77") as client:
        codes = [await guess(client, f"203.0.113.{n}") for n in range(1, 5)]
    assert codes == [401, 401, 401, 429]


async def test_control_the_edge_forwarding_two_clients_counts_each_on_its_own() -> None:
    async with served_through(EDGE) as client:
        first = [await guess(client, "10.0.0.77") for _ in range(3)]
        other = await guess(client, "10.0.0.78")
        fourth = await guess(client, "10.0.0.77")
    assert (first, other, fourth) == ([401, 401, 401], 401, 429)
