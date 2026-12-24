"""The shared reads at their edges: a snapshot never outlives the Chicago day it was read in, held
reads past their window are let go, readiness needs a server that names itself InfluxDB, and an
unhandled error's 500 carries the security headers. Each case has a control."""

import asyncio
import socket
import time
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from aiohttp import web
from influxdb_client.client.exceptions import InfluxDBError
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import InfluxReader, Row
from app.core.config import settings
from app.core.security_headers import CSP
from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from app.services.core.otlp_ingest_core_service import OtlpIngestCoreService
from tests.conftest import NOW as NOW_UTC
from tests.conftest import (
    PROBE_FLUX,
    FakeReader,
    board_windows,
    serve_reads,
    signed_in_client,
)


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    # An unhandled error is answered (500), not raised into the test.
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


def _live_parts(
    monkeypatch: pytest.MonkeyPatch, interval: float = 3600.0, max_age: float = 3600.0
) -> None:
    """The board's timing for one test: the loop waits `interval` between cycles."""
    board_windows(monkeypatch, interval, max_age)


def _shared_snapshots(
    monkeypatch: pytest.MonkeyPatch, start: datetime
) -> list[datetime]:
    _live_parts(monkeypatch)
    clock = [start]
    monkeypatch.setattr(core, "utc_now", lambda: clock[0], raising=False)
    return clock


async def test_a_snapshot_from_before_chicago_midnight_is_not_today_after_it(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    def total(params: Mapping[str, object]) -> list[Row]:
        start = params["start"]
        assert isinstance(start, datetime)
        # The 22nd's Chicago day answers 7; the 23rd's answers 1.
        return [{"_value": 7.0 if start.day == 22 else 1.0}]

    reader.answer(core.Q_TOTAL, total)
    clock = _shared_snapshots(
        monkeypatch, datetime(2026, 11, 23, 5, 59, 58, tzinfo=UTC)
    )
    svc = core.usage_core_service
    before, _ = await svc.snapshot(BreakdownDimension.REPO)
    clock[0] += timedelta(seconds=3)  # 00:00:01 CST on the 23rd
    held, stale = await svc.snapshot(BreakdownDimension.REPO)
    # Yesterday's board is never today's: it is served stale, and the loop is woken.
    assert held.spend.today == 7.0 and stale
    await svc.read_now()
    after, stale = await svc.snapshot(BreakdownDimension.REPO)
    assert before.spend.today == 7.0
    assert after.spend.today == 1.0 and not stale
    assert after.read_at == clock[0]
    await svc.close()


async def test_control_a_snapshot_within_the_day_is_shared(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _shared_snapshots(
        monkeypatch, datetime(2026, 11, 23, 5, 59, 50, tzinfo=UTC)
    )
    first, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO)
    sent = len(reader.sent)
    clock[0] += timedelta(seconds=3)
    second, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO)
    assert second == first and len(reader.sent) == sent  # served from memory: no query
    await core.usage_core_service.close()


async def test_requests_during_a_slow_cycle_never_start_another(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop is the only reader: viewers arriving while its cycle runs wait for it (the first
    board) and start nothing, so two cycles never overlap, at midnight or any other time."""
    gate = asyncio.Event()
    real_query = reader.query
    cycles = 0

    async def query(flux: str, params: Mapping[str, object] | None = None) -> list[Row]:
        nonlocal cycles
        if flux == core.Q_SPARK:
            cycles += 1
            await gate.wait()
        return await real_query(flux, params)

    monkeypatch.setattr(reader, "query", query)
    _live_parts(monkeypatch)
    svc = core.usage_core_service
    pages = [
        asyncio.ensure_future(svc.snapshot(BreakdownDimension.REPO)) for _ in range(5)
    ]
    await asyncio.sleep(0.05)
    gate.set()
    got = await asyncio.gather(*pages)
    assert cycles == 1 and len({snap.read_at for snap, _ in got}) == 1
    await svc.close()


async def test_control_a_later_read_replaces_the_last_good(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _shared_snapshots(monkeypatch, datetime(2026, 11, 23, 18, 0, tzinfo=UTC))
    svc = core.usage_core_service
    await svc.snapshot(BreakdownDimension.REPO)
    clock[0] += timedelta(seconds=30)
    await svc.read_now()
    second, _ = await svc.snapshot(BreakdownDimension.REPO)
    reader.error = InfluxDBError(message="down")
    clock[0] += timedelta(seconds=30)
    await svc.read_now()
    fallback, stale = await svc.snapshot(BreakdownDimension.REPO)
    assert stale and fallback.read_at == second.read_at
    await svc.close()


async def test_the_last_good_snapshot_follows_reads_after_the_clock_steps_back(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clock 20 minutes fast, then stepped back by NTP: the cycle after the step is newer,
    whatever its read_at says, and the fallback is it."""
    value = [1.0]
    reader.answer(core.Q_TOTAL, lambda _params: [{"_value": value[0]}])
    fast = datetime(2026, 11, 23, 18, 20, tzinfo=UTC)
    clock = _shared_snapshots(monkeypatch, fast)
    svc = core.usage_core_service
    await svc.snapshot(BreakdownDimension.REPO)
    clock[0] = fast - timedelta(minutes=20)  # NTP steps the clock back
    value[0] = 3.0
    await svc.read_now()
    reader.error = InfluxDBError(message="down")
    await svc.read_now()
    fallback, stale = await svc.snapshot(BreakdownDimension.REPO)
    assert stale and fallback.spend.today == 3.0
    await svc.close()


async def _dribbling_query_stub() -> AsyncIterator[str]:
    """/api/v2/query answers 200 and its headers at once, then stalls mid-body."""

    async def query(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(headers={"Content-Type": "text/csv"})
        await resp.prepare(request)
        await resp.write(b"#datatype,string,long,double\n")
        await asyncio.sleep(30)
        return resp

    async def ping(_: web.Request) -> web.Response:
        return web.Response(status=204, headers={"X-Influxdb-Version": "v2.7.12"})

    stub = web.Application()
    stub.router.add_post("/api/v2/query", query)
    stub.router.add_get("/ping", ping)
    runner = web.AppRunner(stub, shutdown_timeout=0.1)
    await runner.setup()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    await web.SockSite(runner, sock).start()
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        await runner.cleanup()


async def test_an_answer_that_stalls_mid_body_is_a_timeout_not_a_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async for url in _dribbling_query_stub():
        monkeypatch.setattr(core.settings.influx, "url", url)
        monkeypatch.setattr(core.settings.influx, "timeout_ms", 1000)
        real = InfluxReader()
        try:
            with pytest.raises(TimeoutError):
                await real.query(PROBE_FLUX, {"bucket": "system", "start": NOW_UTC})
        finally:
            await real.close()


async def test_control_the_callers_own_cancel_stays_a_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async for url in _dribbling_query_stub():
        monkeypatch.setattr(core.settings.influx, "url", url)
        real = InfluxReader()
        try:
            task = asyncio.ensure_future(
                real.query(PROBE_FLUX, {"bucket": "system", "start": NOW_UTC})
            )
            await asyncio.sleep(0.2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            await real.close()


async def test_a_busy_loop_at_the_deadline_still_ends_in_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One callback blocking the loop across the deadline (a GC pass, another page's render):
    the answer is still a TimeoutError, because only the reader's deadline is timing it."""
    async for url in _dribbling_query_stub():
        monkeypatch.setattr(core.settings.influx, "url", url)
        monkeypatch.setattr(core.settings.influx, "timeout_ms", 1000)
        real = InfluxReader()
        loop = asyncio.get_running_loop()
        loop.call_later(0.9, time.sleep, 0.25)  # blocks the loop from 0.9 s to 1.15 s
        try:
            with pytest.raises(TimeoutError):
                await real.query(PROBE_FLUX, {"bucket": "system", "start": NOW_UTC})
        finally:
            await real.close()


class VersionWaits(FakeReader):
    """/ping answers only when `answer_ping` is set; every query stalls until it is stopped, and
    each one sent is counted."""

    def __init__(self) -> None:
        super().__init__()
        self.answer_ping = asyncio.Event()
        self.in_ping = asyncio.Event()
        self.queries = 0

    async def version(self) -> str:
        self.in_ping.set()
        await self.answer_ping.wait()
        return "v2.7.12"

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        self.queries += 1
        await asyncio.Event().wait()
        return []


async def test_a_probe_past_its_version_check_at_shutdown_starts_no_read(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shutdown begins with a viewer's snapshot read in flight and a probe waiting on /ping;
    the ping answers while shutdown stops that read. The probe starts no snapshot of its own."""
    fake = VersionWaits()
    serve_reads(monkeypatch, fake)
    monkeypatch.setattr(core, "DAY_WAIT_S", 0.01)
    viewer = asyncio.ensure_future(
        core.usage_core_service.snapshot(BreakdownDimension.HOST)
    )
    probe = asyncio.ensure_future(core.usage_core_service.reachable())
    await fake.in_ping.wait()
    await asyncio.sleep(0.05)  # the viewer's queries are all in flight
    sent = fake.queries
    closing = asyncio.ensure_future(core.usage_core_service.close())
    await asyncio.sleep(0)
    fake.answer_ping.set()  # the ping answers while shutdown is under way
    await closing
    assert await probe is False
    assert fake.queries == sent, (
        f"{fake.queries - sent} queries sent after shutdown began"
    )
    with pytest.raises(core.UsageUnavailableError):
        await viewer


async def test_control_a_reopened_service_reads_again(
    reader: FakeReader,
) -> None:
    await core.usage_core_service.close()
    core.usage_core_service.open()
    snap, stale = await core.usage_core_service.snapshot(BreakdownDimension.REPO)
    assert not stale and snap is not None
    await core.usage_core_service.close()


@pytest.mark.parametrize(
    ("token", "ready"),
    [("not-a-real-token\r", False), ("not-a-real-token", True)],
    ids=["header-refused", "control-sendable"],
)
async def test_a_request_aiohttp_refuses_to_send_is_not_ready_not_a_500(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, token: str, ready: bool
) -> None:
    """A token aiohttp will not write into a header (one Settings would refuse at startup):
    readiness answers False, never raises."""
    async for url in _dribbling_query_stub():
        monkeypatch.setattr(core.settings.influx, "url", url)
        monkeypatch.setattr(core.settings.influx, "token", SecretStr(token))
        real = InfluxReader()
        monkeypatch.setattr(core, "influx", real)
        try:
            if ready:
                assert await real.version() == "v2.7.12"
            else:
                assert await core.usage_core_service.reachable() is False
        finally:
            await real.close()


async def test_finished_reads_past_their_window_are_let_go() -> None:
    async def read() -> int:
        return 1

    shared: core.SharedRead[int, int] = core.SharedRead(0.01)
    for key in range(50):
        await shared.get(key, read)
        await asyncio.sleep(0.011)
    await shared.get(99, read)
    assert len(shared) == 1  # only the read just made is held


async def test_control_reads_in_their_window_are_kept() -> None:
    async def read() -> int:
        return 1

    shared: core.SharedRead[int, int] = core.SharedRead(5.0)
    for key in range(3):
        await shared.get(key, read)
    assert len(shared) == 3


class NotInflux(FakeReader):
    """A server at INFLUX__URL that is not InfluxDB: every answer an empty 200, no version."""

    async def version(self) -> str:
        return "unknown"


async def test_ready_is_503_when_what_answers_is_not_influx(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    serve_reads(monkeypatch, NotInflux())
    assert (await client.get("/health/ready")).status_code == 503


async def test_control_ready_is_200_from_influx(
    reader: FakeReader, client: httpx.AsyncClient
) -> None:
    assert (await client.get("/health/ready")).status_code == 200


@pytest.mark.parametrize(
    ("headers", "expected"),
    [({"X-Influxdb-Version": "v2.7.12"}, "v2.7.12"), ({}, "unknown")],
    ids=["influx", "not-influx"],
)
async def test_the_client_reads_the_server_version_from_ping(
    monkeypatch: pytest.MonkeyPatch, headers: dict[str, str], expected: str
) -> None:
    async def ping(_: web.Request) -> web.Response:
        return web.Response(status=204, headers=headers)

    stub = web.Application()
    stub.router.add_get("/ping", ping)
    runner = web.AppRunner(stub)
    await runner.setup()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    await web.SockSite(runner, sock).start()
    monkeypatch.setattr(
        core.settings.influx, "url", f"http://127.0.0.1:{sock.getsockname()[1]}"
    )
    real = InfluxReader()
    try:
        assert await real.version() == expected
    finally:
        await real.close()
        await runner.cleanup()


class Broken(FakeReader):
    """A bug, not an InfluxDB error: it escapes as a 500."""

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        raise RuntimeError("a bug")


async def test_an_unhandled_error_500_carries_the_security_headers(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    serve_reads(monkeypatch, Broken())
    r = await client.get("/panel")
    assert r.status_code == 500
    assert r.headers["content-type"].startswith("text/html")
    assert "Something went wrong" in r.text
    # The app's own headers, as every other answer carries (app/core/security_headers.py).
    assert r.headers.get("content-security-policy") == CSP
    assert r.headers.get("cache-control") == "no-store"
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("referrer-policy") == "strict-origin-when-cross-origin"


async def test_an_unhandled_error_on_the_api_is_the_one_error_model(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    async def broken_metrics(*_: object) -> None:
        raise RuntimeError("a bug")

    monkeypatch.setattr(OtlpIngestCoreService, "export_metrics", broken_metrics)
    r = await client.post(
        "/api/v1/otlp/v1/metrics",
        content=b"",
        headers={
            "Authorization": f"Bearer {settings.otlp.token.get_secret_value()}",
            "Content-Type": "application/x-protobuf",
        },
    )
    assert r.status_code == 500
    assert r.json() == {
        "error": "INTERNAL_ERROR",
        "message": "An unexpected error occurred",
        "errors": [],
        "request_id": None,
    }
    assert r.headers.get("x-content-type-options") == "nosniff"


async def test_control_a_good_page_carries_them_too(
    reader: FakeReader, client: httpx.AsyncClient
) -> None:
    r = await client.get("/panel")
    assert r.status_code == 200 and r.headers.get("content-security-policy") == CSP
