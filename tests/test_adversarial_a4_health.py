"""The health probes: whether /health/ready answers what the page shows, how long it can take, what
one stranger can make it cost, and what it says. Each has a control beside it."""

import asyncio
import re
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Self

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.clients.influx_client import Row
from app.core.config import settings
from app.db import db_wait
from app.db.database import async_session_maker
from app.main import app
from app.services.core import usage_core_service as core
from app.services.core.usage_store_core_service import StoreRead
from app.web.routers import health_router
from tests.conftest import FakeReader, board_windows, serve_reads, signed_in_client

svc = core.usage_core_service
HEALTHCHECK_S = 2.0  # scripts/healthcheck.py: the whole exchange
HOST_QUERIES = (core.Q_HOST_CPU, core.Q_HOST_MEM, core.Q_HOST_NOW)
STALE = 'live-word">stale<'
LIVE = 'live-word">live<'


class Paced(FakeReader):
    """Every store read takes `store_s`, every InfluxDB query `host_s` (then times out when
    `host_dead`), and /ping `ping_s`; each answer is correct."""

    store_s = 0.0
    host_s = 0.0
    host_dead = False
    ping_s = 0.0
    pings = 0

    async def query(
        self, query: str | StoreRead, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        host = query in HOST_QUERIES
        await asyncio.sleep(self.host_s if host else self.store_s)
        if host and self.host_dead:
            raise TimeoutError("InfluxDB did not finish answering in time")
        return await super().query(query, params)

    async def version(self) -> str:
        self.pings += 1
        await asyncio.sleep(self.ping_s)
        return await super().version()


@pytest.fixture
def paced(reader: FakeReader, monkeypatch: pytest.MonkeyPatch) -> Paced:
    fake = Paced()
    serve_reads(monkeypatch, fake)
    return fake


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


@pytest.fixture
async def stranger() -> AsyncIterator[httpx.AsyncClient]:
    """No cookie, from another machine on the network."""
    transport = httpx.ASGITransport(
        app=app, client=("10.0.0.66", 41000), raise_app_exceptions=False
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


async def _first_cycle() -> None:
    svc.start_keeping_warm()
    first = svc._first_done
    assert first is not None
    await first.wait()


# --- 1: the store so slow that every board is stale when it arrives ---------------------------


@pytest.mark.parametrize("cycle_s", [0.02, 0.6], ids=["control-quick", "slow-store"])
async def test_ready_says_live_only_while_the_viewed_page_is_not_stale(
    paced: Paced,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    cycle_s: float,
) -> None:
    """Time scaled 1:400 (BOARD_MAX_S 0.3 s for 120 s): a read cycle that takes twice BOARD_MAX_S
    succeeds every time, and the page is stale on every view."""
    board_windows(monkeypatch, 0.02, 0.3)
    paced.store_s = cycle_s
    seen = []
    assert (await client.get("/panel")).status_code == 200
    for _ in range(8):
        await asyncio.sleep(0.2)
        page = await client.get("/panel")
        ready = await client.get("/health/ready")
        seen.append((STALE in page.text, ready.status_code))
    await svc.close()
    assert (True, 200) not in seen, f"(page stale, ready status): {seen}"


# --- 2: an InfluxDB whose /ping takes over 0.5 s while everything it is asked is answered ------


@pytest.mark.parametrize("ping_s", [0.2, 0.8], ids=["control", "far-influx"])
async def test_a_far_influxdb_that_answers_every_read_leaves_the_app_ready(
    paced: Paced, client: httpx.AsyncClient, ping_s: float
) -> None:
    paced.ping_s = paced.host_s = ping_s
    page = await client.get("/panel")
    assert page.status_code == 200 and LIVE in page.text
    answers = [(await client.get("/health/ready")).status_code for _ in range(3)]
    after = await client.get("/panel")
    await svc.close()
    assert LIVE in after.text
    assert answers == [200, 200, 200], f"3 probes (retries: 3): {answers}"


# --- 3: an InfluxDB that answers /ping and no query, on an idle server ------------------------


@pytest.mark.parametrize("late", [False, True], ids=["control-in-time", "late"])
async def test_an_idle_server_learns_that_influxdb_answers_no_query(
    paced: Paced, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    """Time scaled: the first board waits 0.2 s for the hosts (2 s), InfluxDB's own timeout is
    0.4 s (10 s), a failing cycle is retried after 0.05 s (15 s). Nobody views the page."""
    board_windows(monkeypatch, 0.05, 3600.0)
    monkeypatch.setattr(core, "HOSTS_WAIT_S", 0.2)
    paced.host_dead = True
    paced.host_s = 0.4 if late else 0.01
    await _first_cycle()
    await asyncio.sleep(1.5)
    cycles = svc._begun
    ready = (await client.get("/health/ready")).status_code
    await svc.close()
    assert ready == 503, (
        f"no host query was ever answered; /health/ready is {ready} after {cycles} cycle(s)"
    )


def _ping_through(monkeypatch: pytest.MonkeyPatch, session: type[AsyncSession]) -> None:
    """The probes ping the test's database through sessions of this class."""
    monkeypatch.setattr(
        health_router,
        "async_session_maker",
        async_sessionmaker(class_=session, **async_session_maker.kw),
    )


# --- 4: how long one probe can take ----------------------------------------------------------


@pytest.mark.parametrize("db_s", [0.0, 1.3], ids=["control", "slow-database"])
async def test_a_probe_at_startup_answers_inside_the_healthchecks_2_s(
    paced: Paced,
    stranger: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    db_s: float,
) -> None:
    class Slow(AsyncSession):
        async def __aenter__(self) -> Self:
            await asyncio.sleep(db_s)
            return await super().__aenter__()

    _ping_through(monkeypatch, Slow)
    paced.store_s = 5.0
    loop = asyncio.get_running_loop()
    began = loop.time()
    answer = await stranger.get("/health/ready")
    took = loop.time() - began
    await svc.close()
    assert took < HEALTHCHECK_S, f"{answer.status_code} {answer.text} after {took:.2f}s"


# --- 5: the start's wait for the database against the healthcheck's patience -------------------


def test_the_start_waits_no_longer_than_the_healthcheck_forgives() -> None:
    """app/db/db_wait.py's own rule for the settings this app chooses: the deadline stays inside
    the healthcheck's start_period plus its retries."""
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    found = re.search(
        r"HEALTHCHECK --interval=(\d+)s --timeout=\d+s --start-period=(\d+)s --retries=(\d+)",
        dockerfile,
    )
    assert found is not None
    interval, start, retries = (int(g) for g in found.groups())
    patience = start + interval * retries
    assert patience >= db_wait.DEADLINE_SECONDS, (
        f"{db_wait.DEADLINE_SECONDS:.0f}s > {start} + {retries} x {interval}s"
    )


# --- 6: what one stranger can make the probes cost ---------------------------------------------


async def test_a_strangers_flood_holds_one_connection_and_one_influx_ping(
    paced: Paced, stranger: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(svc, "_readiness", core.SharedRead(core.READY_TTL_S))
    count = {"now": 0, "most": 0}

    class Counted(AsyncSession):
        async def __aenter__(self) -> Self:
            count["now"] += 1
            count["most"] = max(count["most"], count["now"])
            return await super().__aenter__()

        async def __aexit__(self, *raised: object) -> None:
            count["now"] -= 1
            await super().__aexit__(*raised)

    _ping_through(monkeypatch, Counted)
    await _first_cycle()
    begun = svc._begun
    for _ in range(5):
        answers = await asyncio.gather(
            *(stranger.get("/health/ready") for _ in range(100))
        )
        assert {a.status_code for a in answers} == {200}
    cycles = svc._begun - begun
    await svc.close()
    assert count["most"] == 1 and paced.pings == 1 and cycles == 0


# --- 7: a store that changed under an idle server -----------------


async def test_a_store_on_another_schema_is_not_ready_once_it_is_read(
    hosts: FakeReader, stranger: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _first_cycle()
    good = (await stranger.get("/health/ready")).status_code
    await db.execute(text("ALTER TABLE claude_metric RENAME COLUMN name TO other"))
    await db.flush()
    idle = (await stranger.get("/health/ready")).status_code
    await svc.read_now()
    # The board's half of the answer: the failed read aborts the one transaction every session of
    # a test shares, so the database ping cannot answer here as it would on a server.
    live = await svc.reachable()
    await svc.close()
    assert (good, idle) == (200, 200)
    assert not live


# --- 8: what they say, and to which request ----------------------------------------------------


@pytest.mark.parametrize("path", ["/health/live", "/health/ready"])
async def test_a_stranger_learns_the_build_and_nothing_else(
    paced: Paced, stranger: httpx.AsyncClient, path: str
) -> None:
    answer = await stranger.get(path, headers={"Cookie": "__Host-session=forged"})
    others = {
        m: (await stranger.request(m, path)).status_code
        for m in ("HEAD", "OPTIONS", "POST", "PUT", "DELETE", "TRACE")
    }
    await svc.close()
    assert answer.status_code == 200
    assert answer.json() == {
        "status": "ok",
        "version": settings.build_version,
        "commit": settings.build_commit,
    }
    assert answer.headers["cache-control"] == "no-store"
    assert "set-cookie" not in answer.headers
    # A monitor's HEAD is refused in place, never sent to a page.
    assert set(others.values()) <= {403, 405}, others


async def test_live_asks_neither_the_store_nor_influxdb(
    paced: Paced, stranger: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Never(AsyncSession):
        async def __aenter__(self) -> Self:
            raise AssertionError("/health/live asked the database")

    _ping_through(monkeypatch, Never)
    paced.ping_s = paced.store_s = 60.0
    async with asyncio.timeout(1.0):
        assert (await stranger.get("/health/live")).status_code == 200
    assert paced.pings == 0
