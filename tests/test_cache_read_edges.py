"""Edges of the shared cache read: a 200 answer with a field past csv's limit, and close()
while a failed read is still unwinding its other hours. Each case has a control."""

import asyncio
import socket
from collections.abc import AsyncIterator, Mapping

import pytest
from aiohttp import web

from app.clients.influx_client import InfluxAnswerError, InfluxReader, Row
from app.core.config import settings
from app.models.enum_model import HostSpan
from app.services.core import usage_core_service as core
from tests.conftest import NOW, PROBE_FLUX, FakeReader, serve_reads
from tests.test_cache_and_context import ROW
from tests.test_shared_cache_read import REPO, _reset

# --- the real reader on a 200 answer whose one field is longer than csv's field limit ----------


async def _stub(body: bytes) -> AsyncIterator[str]:
    async def handler(_: web.Request) -> web.Response:
        return web.Response(body=body, headers={"Content-Type": "text/csv"})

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


# A 200 body that is not Flux CSV and opens a quote it never closes within csv's field limit
# (131072): a proxy's page, or any non-CSV body with a stray quote early on.
LONG_FIELD = b'"' + b"x" * 140_000 + b"\n"
HTML = b"<html><body>502 Bad Gateway</body></html>\n"


async def _query(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    """The real reader against a stub answering `body` with 200 raises InfluxAnswerError."""
    async for url in _stub(body):
        monkeypatch.setattr(settings.influx, "url", url)
        reader = InfluxReader()
        try:
            with pytest.raises(InfluxAnswerError):
                await reader.query(PROBE_FLUX, {"bucket": "system", "start": NOW})
        finally:
            await reader.close()


async def test_an_over_long_field_is_an_unreadable_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """aiocsv raises csv.Error ("field larger than field limit"), which is not a ValueError."""
    await _query(monkeypatch, LONG_FIELD)


async def test_control_an_html_body_is_an_unreadable_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _query(monkeypatch, HTML)


async def _page(monkeypatch: pytest.MonkeyPatch, body: bytes) -> bool:
    """Whether the page is the last snapshot, marked stale, when a good one is held and
    InfluxDB answers `body` (any other exception fails the test: it would be a 500)."""
    async for url in _stub(body):
        monkeypatch.setattr(settings.influx, "url", url)
        reader = InfluxReader()
        _reset(monkeypatch, reader)
        svc = core.usage_core_service
        held = await _good_snapshot(monkeypatch)
        svc._last[REPO, HostSpan.H6] = held
        try:
            _, stale = await svc.snapshot(REPO, now=NOW)
        finally:
            await svc.close()
            await reader.close()
        return stale
    return False


async def _good_snapshot(monkeypatch: pytest.MonkeyPatch) -> core.UsageSnapshot:
    fake = FakeReader()
    fake.answer(core.Q_CACHE, [ROW])
    with monkeypatch.context() as m:
        serve_reads(m, fake)
        snap, _ = await core.usage_core_service.snapshot(REPO, now=NOW)
    await core.usage_core_service.close()
    core.usage_core_service._day = None
    core.usage_core_service._day_read = None
    return snap


async def test_an_over_long_field_shows_the_last_snapshot_not_a_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert await _page(monkeypatch, LONG_FIELD)


async def test_control_an_html_body_shows_the_last_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert await _page(monkeypatch, HTML)


# --- close() arriving while a failed read is still unwinding its other hours ------------------


class SlowUnwind(FakeReader):
    """The first cache hour fails after 10 ms; every other hour takes 50 ms to unwind when it is
    cancelled (a client closing its connection)."""

    def __init__(self) -> None:
        super().__init__()
        self.n = 0
        self.unwound = 0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux == core.Q_CACHE:
            self.n += 1
            if self.n == 1:
                await asyncio.sleep(0.01)
                raise TimeoutError
            try:
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                try:
                    await asyncio.sleep(0.05)
                finally:
                    self.unwound += 1
                raise
        return await super().query(flux, params)


async def test_close_during_the_unwind_leaves_nothing_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = SlowUnwind()
    _reset(monkeypatch, fake)
    errors: list[dict[str, object]] = []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _l, ctx: errors.append(ctx))
    svc = core.usage_core_service
    page = asyncio.create_task(svc.snapshot(REPO, now=NOW))
    await asyncio.sleep(0.03)  # the first hour has failed; the others are unwinding
    await svc.close()
    others = [
        t
        for t in asyncio.all_tasks()
        if t is not asyncio.current_task() and t is not page
    ]
    snap, _ = await page
    loop.set_exception_handler(None)
    assert (others, errors, fake.unwound) == ([], [], fake.n - 1), (
        f"{len(others)} tasks still running after close(), {errors}, {fake.unwound} unwound"
    )
    assert snap.cache is None
