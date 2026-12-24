"""The shared, single-flight read of today's cache figures: midnight overlap, a clock stepped back, shutdown, a second event loop,
and refreshes that never wait on a re-read when figures are held. Each case has a control."""

import asyncio
import time
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta

import pytest

from app.clients import influx_client
from app.clients.influx_client import InfluxReader, Row
from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, use_reader
from tests.test_cache_and_context import ROW, SlowReader, _settled

REPO = BreakdownDimension.REPO
# 23:59:59 Chicago on Nov 21 (24 hour slices) and 00:00:30 Chicago on Nov 22 (one slice).
D1_NOW = datetime(2026, 11, 22, 5, 59, 59, tzinfo=UTC)
D2_NOW = datetime(2026, 11, 22, 6, 0, 30, tzinfo=UTC)
D2_START = datetime(2026, 11, 22, 6, 0, tzinfo=UTC)
LATE = datetime(2026, 11, 22, 5, 50, tzinfo=UTC)  # 23:50 Chicago: 24 slices


def _reads(r: FakeReader) -> int:
    return len(r.params_of(core.Q_CACHE))


def _reset(monkeypatch: pytest.MonkeyPatch, fake: object) -> None:
    """`fake` answers every read; a real InfluxReader answers the host reads, and the store's
    are answered empty (each cache slice after 10 ms, so a day read is in flight a while)."""
    real = isinstance(fake, InfluxReader)
    use_reader(monkeypatch, fake, store=not real)
    if real:
        monkeypatch.setattr(core, "store", SlowReader())


@pytest.fixture
def slow(monkeypatch: pytest.MonkeyPatch) -> Iterator[SlowReader]:
    fake = SlowReader()
    _reset(monkeypatch, fake)
    yield fake


@pytest.fixture
def plain(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeReader]:
    fake = FakeReader()
    _reset(monkeypatch, fake)
    yield fake


# --- a read started for yesterday just before midnight, and today's read beside it ---------


async def test_at_midnight_one_read_runs_at_a_time(
    slow: SlowReader,
) -> None:
    slow.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    old = asyncio.create_task(svc.snapshot(REPO, now=D1_NOW))
    await asyncio.sleep(0.005)
    await svc.snapshot(REPO, now=D2_NOW)
    await old
    assert slow.peak <= core.DAY_PARALLEL, f"peak {slow.peak} cache queries at once"


async def test_control_one_day_alone_stays_inside_the_bound(
    slow: SlowReader,
) -> None:
    slow.answer(core.Q_CACHE, [ROW])
    await core.usage_core_service.snapshot(REPO, now=D1_NOW)
    assert slow.peak <= core.DAY_PARALLEL


async def test_yesterdays_late_read_never_overwrites_todays_figures(
    slow: SlowReader,
) -> None:
    slow.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    old = asyncio.create_task(svc.snapshot(REPO, now=D1_NOW))
    await asyncio.sleep(0.005)
    await svc.snapshot(REPO, now=D2_NOW)  # today's one-slice read finishes first
    await old  # yesterday's 24-slice read lands after it
    held = svc._day
    assert held is not None
    reads = _reads(slow)
    await svc.snapshot(REPO, now=D2_NOW + timedelta(minutes=1))  # inside the hold
    assert (held.day_start, _reads(slow) - reads) == (D2_START, 0)


async def test_an_older_days_read_never_replaces_newer_figures(
    plain: FakeReader,
) -> None:
    """However the two reads are ordered, yesterday's result never lands over today's."""
    plain.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    svc._day = core.DayFigures(day_start=D2_START, read_at=D2_NOW, rows=core.UNREAD)
    yesterday = D2_START - timedelta(days=1)
    await svc._read_day(yesterday, D1_NOW)
    assert svc._day.day_start == D2_START and svc._day.rows == core.UNREAD


async def test_control_in_order_reads_keep_todays_figures(slow: SlowReader) -> None:
    slow.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    await svc.snapshot(REPO, now=D1_NOW)
    await svc.snapshot(REPO, now=D2_NOW)
    held = svc._day
    assert held is not None
    reads = _reads(slow)
    await svc.snapshot(REPO, now=D2_NOW + timedelta(minutes=1))
    assert (held.day_start, _reads(slow) - reads) == (D2_START, 0)


# --- the hold on a clock stepped back ---------------------------------------------------


def _at(hh: int, mm: int) -> datetime:
    return datetime(2026, 11, 20, hh, mm, tzinfo=UTC)


async def test_a_clock_stepped_back_does_not_freeze_the_cache_section(
    plain: FakeReader,
) -> None:
    plain.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    await svc.snapshot(
        REPO, now=_at(23, 0)
    )  # host clock an hour fast; NTP then steps it back
    reads = _reads(plain)
    await svc.snapshot(REPO, now=_at(22, 10))
    await svc.snapshot(REPO, now=_at(22, 40))  # 30 real minutes after the read
    await _settled(svc)
    assert _reads(plain) > reads, "held figures still served 30 minutes on"


async def test_control_the_clock_moving_on_rereads_after_the_hold(
    plain: FakeReader,
) -> None:
    plain.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    await svc.snapshot(REPO, now=_at(23, 0))
    reads = _reads(plain)
    await svc.snapshot(REPO, now=_at(23, 30))
    await _settled(svc)
    assert _reads(plain) > reads


# --- the shared read, the request and the lifespan's close -------------------------


class _Api:
    def __init__(self, owner: _Client) -> None:
        self.owner = owner

    async def query(self, query: str, org: str) -> list[object]:
        await asyncio.sleep(0.01)
        return []


class _Client:
    made: list[_Client] = []

    def __init__(self, **_: object) -> None:
        self.closed = False
        _Client.made.append(self)

    def query_api(self) -> _Api:
        return _Api(self)

    async def close(self) -> None:
        self.closed = True

    async def ping(self) -> bool:
        return True


@pytest.fixture
def real_reader(monkeypatch: pytest.MonkeyPatch) -> Iterator[InfluxReader]:
    """The real InfluxReader, over a client class that records every client opened."""
    _Client.made = []
    monkeypatch.setattr(influx_client, "InfluxDBClientAsync", _Client)
    r = InfluxReader()
    _reset(monkeypatch, r)
    yield r


async def test_the_shared_read_never_reopens_a_closed_client(
    real_reader: InfluxReader,
) -> None:
    svc = core.usage_core_service
    await real_reader.open()  # lifespan start
    page = asyncio.create_task(svc.snapshot(REPO, now=D1_NOW))  # 24 slices, 4 at a time
    await asyncio.sleep(0.015)
    page.cancel()  # uvicorn's graceful-shutdown timeout cancels the request
    await asyncio.gather(page, return_exceptions=True)
    await real_reader.close()  # lifespan end
    assert svc._day_read is not None
    await asyncio.wait([svc._day_read[1]])
    assert (len(_Client.made), real_reader._client) == (1, None)


async def test_shutdown_stops_the_read_in_flight_before_the_client_closes(
    real_reader: InfluxReader,
) -> None:
    svc = core.usage_core_service
    await real_reader.open()
    page = asyncio.create_task(svc.snapshot(REPO, now=D1_NOW))
    await asyncio.sleep(0.015)
    assert svc._day_read is not None
    read = svc._day_read[1]
    await svc.close()  # the lifespan's first step at shutdown
    await real_reader.close()
    await asyncio.gather(page, return_exceptions=True)
    assert read.cancelled() and svc._day_read is None
    assert (len(_Client.made), real_reader._client) == (1, None)


async def test_control_no_read_in_flight_leaves_the_client_closed(
    real_reader: InfluxReader,
) -> None:
    svc = core.usage_core_service
    await real_reader.open()
    await svc.snapshot(REPO, now=D1_NOW)
    await real_reader.close()
    assert (len(_Client.made), real_reader._client) == (1, None)


# --- a read in flight on one event loop, awaited from another --------------------------------


def test_a_read_left_on_another_loop_is_replaced_not_joined(
    slow: SlowReader,
) -> None:
    slow.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    first = asyncio.new_event_loop()
    try:
        page = first.create_task(svc.snapshot(REPO, now=D1_NOW))
        first.run_until_complete(asyncio.sleep(0.015))
        page.cancel()
        first.run_until_complete(asyncio.gather(page, return_exceptions=True))
        # The shared read is left pending on the first loop, which does not run again.
        snap, _ = asyncio.run(svc.snapshot(REPO, now=D1_NOW))
        assert snap.cache is not None
    finally:
        left = asyncio.all_tasks(first)
        for t in left:
            t.cancel()
        first.run_until_complete(asyncio.gather(*left, return_exceptions=True))
        first.close()


def test_control_a_finished_read_on_a_closed_loop_is_served(
    slow: SlowReader,
) -> None:
    slow.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    first = asyncio.new_event_loop()
    first.run_until_complete(svc.snapshot(REPO, now=D1_NOW))
    first.close()
    snap, _ = asyncio.run(svc.snapshot(REPO, now=D1_NOW))
    assert snap.cache is not None


# --- a refresh past the hold is served the held figures at once -------------


class TimedReader(FakeReader):
    """Each cache query takes 50 ms (a real hour slice takes 0.8-2.5 s on the production InfluxDB)."""

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux == core.Q_CACHE:
            await asyncio.sleep(0.05)
        return await super().query(flux, params)


async def test_a_refresh_after_the_hold_is_served_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = TimedReader()
    _reset(monkeypatch, fake)
    fake.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    await svc.snapshot(REPO, now=LATE)  # held figures exist
    t = time.monotonic()
    snap, _ = await svc.snapshot(REPO, now=LATE + timedelta(minutes=5))
    waited = time.monotonic() - t
    # Held figures were there to show; the page waited 6 rounds x 50 ms for the re-read instead.
    assert snap.cache is not None
    assert waited < 0.25, f"the refresh waited {waited:.2f}s for the re-read"


async def test_control_inside_the_hold_the_refresh_does_not_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = TimedReader()
    _reset(monkeypatch, fake)
    fake.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    await svc.snapshot(REPO, now=D1_NOW)
    t = time.monotonic()
    await svc.snapshot(REPO, now=LATE + timedelta(minutes=4))
    assert time.monotonic() - t < 0.25
