"""The health probes, served from app/web/routers outside any versioned JSON API. Through the prod
edge (a forwarded request from the edge's address, Host = the prod name) /health/live answers the
JSON prod-deploy greps for "version"; readiness is a 503 with the fixed detail and the security
headers when InfluxDB is unreachable; the Host gate refuses a foreign Host on both probes, passes the
loopback probe on the two probe paths and anything below them, and refuses it beside them."""

import re
from collections.abc import AsyncIterator

import httpx
import pytest

from app.core.config import settings
from app.db.db_wait import Readiness
from app.main import app
from app.services.core import usage_core_service as core
from app.web.routers import health_router
from tests.conftest import FakeReader

EDGE = ("172.30.1.2", 51000)
LOOPBACK = ("127.0.0.1", 40000)


@pytest.fixture
async def edge() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, client=EDGE)
    async with httpx.AsyncClient(transport=transport, base_url="http://x") as c:
        yield c


@pytest.fixture
async def loopback() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, client=LOOPBACK)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c


def _served_host() -> str:
    return next(h for h in settings.allowed_hosts if not h.startswith("*."))


def _forwarded(host: str) -> dict[str, str]:
    return {
        "Host": host,
        "X-Forwarded-For": "203.0.113.9",
        "X-Forwarded-Proto": "https",
    }


async def test_green_edge_live_answers_the_version_prod_deploy_greps(
    reader: FakeReader, edge: httpx.AsyncClient
) -> None:
    r = await edge.get("/health/live", headers=_forwarded(_served_host()))
    await core.usage_core_service.close()
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    # prod-deploy: grep -qE '"version"[[:space:]]*:[[:space:]]*"<VERSION>"'
    pat = r'"version"\s*:\s*"' + re.escape(settings.build_version) + '"'
    assert re.search(pat, r.text), r.text
    assert r.json() == {
        "status": "ok",
        "version": settings.build_version,
        "commit": settings.build_commit,
    }
    assert r.headers.get("x-frame-options") == "DENY"
    assert "default-src" in r.headers.get("content-security-policy", "")


@pytest.mark.parametrize("path", ["/health/live", "/health/ready"])
async def test_red_a_foreign_host_through_the_edge_is_refused_on_both_probes(
    reader: FakeReader, edge: httpx.AsyncClient, path: str
) -> None:
    r = await edge.get(path, headers=_forwarded("luxtokens.attacker.example"))
    await core.usage_core_service.close()
    assert r.status_code == 400, (path, r.status_code, r.text[:80])


async def test_ready_is_503_with_the_fixed_detail_and_headers_when_figures_are_down(
    reader: FakeReader, edge: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreachable() -> bool:
        return False

    monkeypatch.setattr(core.usage_core_service, "reachable", unreachable)
    r = await edge.get("/health/ready", headers=_forwarded(_served_host()))
    assert r.status_code == 503, r.text
    assert r.json() == {"detail": "Live figures unavailable"}
    assert r.headers.get("x-frame-options") == "DENY"
    assert "no-store" in r.headers.get("cache-control", "")


async def test_ready_is_503_with_db_waits_detail_when_the_database_does_not_answer(
    reader: FakeReader, edge: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def silent(_factory: object) -> Readiness:
        return Readiness(
            ok=False,
            state="no_answer",
            detail="Database did not answer",
            reason="SELECT 1 heard nothing in 1.5 s",
            seconds=1.5,
        )

    monkeypatch.setattr(health_router, "database_ready", silent)
    r = await edge.get("/health/ready", headers=_forwarded(_served_host()))
    assert r.status_code == 503, r.text
    assert r.json() == {"detail": "Database did not answer"}
    # Liveness does not ask the database: the process is still up.
    assert (
        await edge.get("/health/live", headers=_forwarded(_served_host()))
    ).status_code == 200


async def test_green_loopback_probe_passes_the_gate_on_both_probes(
    reader: FakeReader, loopback: httpx.AsyncClient
) -> None:
    for path in ("/health/live", "/health/ready"):
        assert (await loopback.get(path)).status_code == 200, path
    await core.usage_core_service.close()


@pytest.mark.parametrize(
    "path", ["/health/livex", "/health/readyx", "/health", "/healthz"]
)
async def test_red_the_gate_refuses_a_loopback_path_beside_the_probes(
    reader: FakeReader, loopback: httpx.AsyncClient, path: str
) -> None:
    # The gate's own refusal: a gate widened to the "/health" prefix would let these through.
    r = await loopback.get(path)
    await core.usage_core_service.close()
    assert r.status_code == 400, (path, r.status_code, r.text[:80])


@pytest.mark.parametrize("path", ["/health/live/", "/health/live/x", "/health/ready/x"])
async def test_a_loopback_path_below_a_probe_passes_the_gate_and_serves_no_probe_body(
    reader: FakeReader, loopback: httpx.AsyncClient, path: str
) -> None:
    # The Host gate passes each probe path and anything below it; no route lives there, and the
    # session gate, which lists only the probes' own paths, sends it to sign in.
    r = await loopback.get(path)
    await core.usage_core_service.close()
    assert r.status_code in (303, 307, 404), (path, r.status_code)
    assert '"version"' not in r.text, (path, r.text[:80])


def test_the_probes_are_named_web_routes_outside_the_versioned_api() -> None:
    names = {getattr(r, "name", None) for r in health_router.router.routes}
    assert {"health.live", "health.ready"} <= names, names
    assert str(app.url_path_for("health.live")) == "/health/live"
    assert str(app.url_path_for("health.ready")) == "/health/ready"
    assert str(app.url_path_for("api.otlp.metrics")) == "/api/v1/otlp/v1/metrics"
    assert str(app.url_path_for("api.otlp.logs")) == "/api/v1/otlp/v1/logs"
    api_paths = [path for path in app.openapi()["paths"] if path.startswith("/api")]
    assert api_paths, "the OTLP intake is served under /api/v1/"
    assert all(path.startswith("/api/v1/") for path in api_paths), api_paths
