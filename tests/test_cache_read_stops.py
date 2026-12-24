"""The shared cache read stops at its first failing hour, survives a cancelled client, and lets
the transport's own errors keep their names. Each case has a control."""

import asyncio
import socket
from collections.abc import AsyncIterator, Iterator, Mapping
from datetime import UTC, datetime

import aiohttp
import pytest
from aiohttp import web

from app.clients.influx_client import InfluxReader, Row
from app.core.config import settings
from app.services.core import usage_core_service as core
from tests.conftest import NOW, PROBE_FLUX, FakeReader
from tests.test_cache_and_context import ROW
from tests.test_shared_cache_read import D1_NOW, D2_NOW, LATE, REPO, _reset


class FailingSlices(FakeReader):
    """Each cache slice takes 50 ms; when `fail` is set it then raises TimeoutError (an
    overloaded InfluxDB answering nothing within the client timeout)."""

    def __init__(self) -> None:
        super().__init__()
        self.fail = False
        self.cache_queries = 0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux == core.Q_CACHE:
            self.cache_queries += 1
            await asyncio.sleep(0.05)
            if self.fail:
                raise TimeoutError
        return await super().query(flux, params)


@pytest.fixture
def failing(monkeypatch: pytest.MonkeyPatch) -> Iterator[FailingSlices]:
    fake = FailingSlices()
    _reset(monkeypatch, fake)
    fake.answer(core.Q_CACHE, [ROW])
    yield fake


async def test_a_failed_read_stops_at_its_first_failing_hour(
    failing: FailingSlices,
) -> None:
    """The first slice to fail already decides rows=None; the other 20 slices still run."""
    failing.fail = True
    snap, _ = await core.usage_core_service.snapshot(REPO, now=LATE)  # 24 slices
    assert snap.cache is None
    assert failing.cache_queries <= core.DAY_PARALLEL, (
        f"{failing.cache_queries} cache queries for a read that had failed after the"
        " first round"
    )


# The Chicago day LATE (23:50 on the 21st) falls in starts at 06:00Z.
LATE_DAY = datetime(2026, 11, 21, 6, 0, tzinfo=UTC)


class OneFastFailure(FakeReader):
    """The day's third hour fails fast (a dirty row: a quick 400); every other hour's query
    takes 30 s, so it ends inside a test only by being cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.cancelled = 0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux == core.Q_CACHE and params is not None:
            if params["start"] == LATE_DAY + 2 * core.DAY_SLICE:
                await asyncio.sleep(0.01)  # hours 1, 2 and 4 are mid-query by now
                raise TimeoutError
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        return await super().query(flux, params)


async def test_the_queries_still_running_when_an_hour_fails_are_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = OneFastFailure()
    _reset(monkeypatch, fake)
    fake.answer(core.Q_CACHE, [ROW])
    snap, _ = await core.usage_core_service.snapshot(REPO, now=LATE)
    assert snap.cache is None
    assert fake.cancelled == core.DAY_PARALLEL - 1, (
        f"{fake.cancelled} running queries cancelled"
    )


async def test_control_a_good_read_needs_every_slice(
    failing: FailingSlices,
) -> None:
    snap, _ = await core.usage_core_service.snapshot(REPO, now=LATE)
    assert snap.cache is not None and failing.cache_queries == 24


async def test_a_page_waiting_at_midnight_with_nothing_held_shows_unavailable(
    failing: FailingSlices,
) -> None:
    """Observed behaviour: the 23:59:59 page gets cache None (no error), today's page gets
    today's figures."""
    svc = core.usage_core_service
    old = asyncio.create_task(svc.snapshot(REPO, now=D1_NOW))
    await asyncio.sleep(0.01)
    new, _ = await svc.snapshot(REPO, now=D2_NOW)
    snap, _ = await old
    assert (snap.cache, new.cache is not None) == (None, True)


# --- the real client, cancelled mid-answer, then reused -----------------------------------------


async def _slow_stub() -> AsyncIterator[str]:
    calls = {"n": 0}

    async def handler(_: web.Request) -> web.StreamResponse:
        calls["n"] += 1
        resp = web.StreamResponse(headers={"Content-Type": "text/csv"})
        await resp.prepare(_)
        await resp.write(b"#datatype,string,long,double\n#group,false,false,false\n")
        await resp.write(b"#default,_result,,\n,result,table,_value\n")
        if calls["n"] == 1:
            await asyncio.sleep(0.5)  # the first answer stalls mid-body
        await resp.write(b",,0,1.5\n\n")
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_post("/api/v2/query", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    await web.SockSite(runner, sock).start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        await runner.cleanup()


async def test_a_query_cancelled_mid_body_leaves_the_client_usable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async for url in _slow_stub():
        monkeypatch.setattr(settings.influx, "url", url)
        reader = InfluxReader()
        try:
            first = asyncio.create_task(
                reader.query(PROBE_FLUX, {"bucket": "system", "start": NOW})
            )
            await asyncio.sleep(0.1)
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            rows = await reader.query(PROBE_FLUX, {"bucket": "system", "start": NOW})
        finally:
            await reader.close()
        assert first.cancelled() and [r.get("_value") for r in rows] == [1.5]


async def test_a_bad_port_in_the_url_keeps_its_own_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configuration error (port out of range) reaches the operator as itself, not as an
    unreadable answer (aiohttp's InvalidUrlClientError is also a ValueError)."""
    monkeypatch.setattr(settings.influx, "url", "http://127.0.0.1:99999")
    reader = InfluxReader()
    try:
        with pytest.raises(aiohttp.InvalidUrlClientError):
            await reader.query(PROBE_FLUX, {"bucket": "system", "start": NOW})
    finally:
        await reader.close()


async def test_control_a_closed_port_keeps_its_own_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    monkeypatch.setattr(settings.influx, "url", f"http://127.0.0.1:{port}")
    reader = InfluxReader()
    try:
        with pytest.raises(aiohttp.ClientConnectorError):
            await reader.query(PROBE_FLUX, {"bucket": "system", "start": NOW})
    finally:
        await reader.close()


async def test_the_page_names_a_bad_url_by_its_own_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(settings.influx, "url", "http://127.0.0.1:99999")
    reader = InfluxReader()
    _reset(monkeypatch, reader)
    try:
        with pytest.raises(core.UsageUnavailableError) as caught:
            await core.usage_core_service.snapshot(REPO, now=NOW)
        await core.usage_core_service.close()
    finally:
        await reader.close()
    assert str(caught.value) != "InfluxAnswerError", (
        f"page reason {caught.value!s}; log: {[r.getMessage() for r in caplog.records]}"
    )
