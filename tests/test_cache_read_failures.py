"""How the shared read of today's cache figures fails safely: an unreadable 200 answer, a
read that fails with something other than an InfluxDB error, midnight, and shutdown. Each case
has a control beside it."""

import asyncio
import socket
import time
from collections.abc import AsyncIterator, Iterator, Mapping
from datetime import timedelta

import pytest
from aiohttp import web

from app.clients.influx_client import InfluxAnswerError, InfluxReader, Row
from app.core.config import settings
from app.services.core import usage_core_service as core
from tests.canned_rows import seed
from tests.conftest import NOW, PROBE_FLUX, FakeReader
from tests.test_cache_and_context import ROW
from tests.test_shared_cache_read import (
    D1_NOW,
    D2_NOW,
    LATE,
    REPO,
    _reset,
    real_reader,
)

__all__ = ["real_reader"]


# --- a 200 answer of one or two CSV columns is an unreadable answer ---------------------


async def _stub(body: bytes) -> AsyncIterator[str]:
    async def handler(_: web.Request) -> web.Response:
        return web.Response(body=body, content_type="text/csv")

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


async def _query_stub(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    """Query the real InfluxDBClientAsync against a stub answering `body` with 200: it must
    raise InfluxAnswerError, never the parser's own error."""
    async for url in _stub(body):
        monkeypatch.setattr(settings.influx, "url", url)
        reader = InfluxReader()
        try:
            with pytest.raises(InfluxAnswerError):
                await reader.query(PROBE_FLUX, {"bucket": "system", "start": NOW})
        finally:
            await reader.close()


@pytest.mark.parametrize(
    "body",
    [b"upstream ok\n", b'{"status":"ok"}\n', b"a,b\n"],
    ids=["one-column", "json-object", "two-columns"],
)
async def test_a_short_200_body_is_one_unreadable_answer(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    """The real InfluxDBClientAsync and parser, against a stub answering 200 (a proxy or a
    captive page in front of InfluxDB): the parser indexes csv[1]/csv[2] before any check."""
    await _query_stub(monkeypatch, body)


async def test_control_a_three_column_body_is_one_unreadable_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _query_stub(monkeypatch, b"a,b,c\n")


# --- a cache read failing with any error is held and stays in the section ---------------


class CacheRaises(FakeReader):
    def __init__(self) -> None:
        super().__init__()
        self.cache_error: Exception | None = None
        self.starts: list[object] = []

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux == core.Q_CACHE and params is not None:
            self.starts.append(params["start"])
            if self.cache_error is not None:
                raise self.cache_error
        return await super().query(flux, params)

    def reads(self) -> int:
        """Whole-day reads: each one queries the day's first slice exactly once."""
        return self.starts.count(min(self.starts)) if self.starts else 0


@pytest.fixture
def raises(monkeypatch: pytest.MonkeyPatch) -> Iterator[CacheRaises]:
    fake = CacheRaises()
    _reset(monkeypatch, fake)
    seed(fake)
    fake.answer(core.Q_CACHE, [ROW])
    yield fake


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    "error",
    [
        IndexError("list index out of range"),
        InfluxAnswerError("FluxCsvParserException"),
    ],
    ids=["IndexError", "control-InfluxAnswerError"],
)
async def test_a_failing_read_is_retried_once_per_hold_not_on_every_refresh(
    raises: CacheRaises, error: Exception
) -> None:
    svc = core.usage_core_service
    await svc.snapshot(REPO, now=LATE)  # good figures held
    raises.cache_error = error
    raises.starts.clear()
    for minute in (
        6,
        7,
        8,
        9,
    ):  # four refreshes, all inside one hold after the first expiry
        await svc.snapshot(REPO, now=LATE + timedelta(minutes=minute))
        await _settle()
    assert raises.reads() == 1, f"{raises.reads()} whole-day cache reads for one hold"


@pytest.mark.parametrize(
    "error",
    [
        IndexError("list index out of range"),
        InfluxAnswerError("FluxCsvParserException"),
    ],
    ids=["IndexError", "control-InfluxAnswerError"],
)
async def test_a_failing_first_read_blanks_only_the_cache_section(
    raises: CacheRaises, error: Exception
) -> None:
    raises.cache_error = error
    snap, stale = await core.usage_core_service.snapshot(REPO, now=LATE)
    assert snap.cache is None and not stale


# --- today's first page never waits for yesterday's read ----------------------------------


class TimedReader(FakeReader):
    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux == core.Q_CACHE:
            await asyncio.sleep(0.05)
        return await super().query(flux, params)


@pytest.fixture
def timed(monkeypatch: pytest.MonkeyPatch) -> Iterator[TimedReader]:
    fake = TimedReader()
    _reset(monkeypatch, fake)
    fake.answer(core.Q_CACHE, [ROW])
    yield fake


async def test_the_first_page_after_midnight_does_not_wait_for_yesterdays_read(
    timed: TimedReader,
) -> None:
    svc = core.usage_core_service
    old = asyncio.create_task(
        svc.snapshot(REPO, now=D1_NOW)
    )  # 24 slices: 6 rounds x 50 ms
    await asyncio.sleep(0.01)
    try:
        t = time.monotonic()
        await svc.snapshot(REPO, now=D2_NOW)  # today: one slice, 50 ms
        waited = time.monotonic() - t
    finally:
        await old
    assert waited < 0.25, f"today's first page waited {waited:.2f}s (yesterday's read)"


async def test_control_the_first_page_after_midnight_alone(
    timed: TimedReader,
) -> None:
    t = time.monotonic()
    await core.usage_core_service.snapshot(REPO, now=D2_NOW)
    assert time.monotonic() - t < 0.25


# --- close() stops the read in flight, yesterday's included --------------


async def test_shutdown_stops_yesterdays_read_too(
    real_reader: InfluxReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = core.usage_core_service
    await real_reader.open()
    after_close: list[str] = []
    ready = real_reader._ready

    async def counting() -> object:
        if real_reader._closed:
            after_close.append("query")
        return await ready()

    monkeypatch.setattr(real_reader, "_ready", counting)
    p1 = asyncio.create_task(svc.snapshot(REPO, now=D1_NOW))
    await asyncio.sleep(0.005)
    assert svc._day_read is not None
    yesterday = svc._day_read[1]
    p2 = asyncio.create_task(svc.snapshot(REPO, now=D2_NOW))
    await asyncio.sleep(0.005)
    try:
        await svc.close()  # lifespan shutdown, step 1
        await real_reader.close()  # step 2
        running_after_close = not yesterday.done()
        await asyncio.wait([yesterday], timeout=1)
    finally:
        for t in (p1, p2, yesterday):
            t.cancel()
        await asyncio.gather(p1, p2, yesterday, return_exceptions=True)
    assert not running_after_close and not after_close, (
        f"yesterday's read still running after close; {len(after_close)} queries after close"
    )


async def test_control_shutdown_stops_todays_read(
    real_reader: InfluxReader,
) -> None:
    svc = core.usage_core_service
    await real_reader.open()
    p = asyncio.create_task(svc.snapshot(REPO, now=D1_NOW))
    await asyncio.sleep(0.005)
    assert svc._day_read is not None
    read = svc._day_read[1]
    await svc.close()
    await real_reader.close()
    await asyncio.gather(p, return_exceptions=True)
    assert read.done()


# --- close() while a page waits on the shared read ----------------------------------------


async def test_a_page_waiting_at_shutdown_is_not_cancelled_by_close(
    timed: TimedReader,
) -> None:
    svc = core.usage_core_service
    page = asyncio.create_task(svc.snapshot(REPO, now=D1_NOW))
    await asyncio.sleep(0.01)
    await svc.close()
    (result,) = await asyncio.gather(page, return_exceptions=True)
    assert not isinstance(result, BaseException), (
        f"the page got {type(result).__name__}"
    )
