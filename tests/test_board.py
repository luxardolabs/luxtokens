"""The page renders from one board, read by one loop: every view comes from one cycle with one
read_at; a request never reads (it waits only for the first board); one cycle runs at a time; a
failed base keeps the whole board, stale; a failed part shows empty in its views, stale; the loop
reads every KEEP_WARM_S while viewed, nothing while nobody views, and at once at a wake-up. Each
case has a control."""

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from influxdb_client.client.exceptions import InfluxDBError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension, HostSpan
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, board_windows, serve_reads, signed_in_client

DAY_QUERIES = (core.Q_CACHE, core.Q_TOOLS, core.Q_HOOKS)
# One cycle: the base's 12 queries, one breakdown per dimension, three host queries per span.
CYCLE = 12 + len(BreakdownDimension) + 3 * len(HostSpan)
H24_EVERY = HostSpan.H24.every


class Recorder(FakeReader):
    """Records each fixed query (the day read's apart); optionally slow, and optionally refusing
    only the 24h host CPU query or answering it with a row that has no _time."""

    def __init__(self) -> None:
        super().__init__()
        self.fixed: list[str] = []
        self.delay = 0.0
        self.refuse_h24 = False
        self.dirty_h24 = False

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux not in DAY_QUERIES:
            self.fixed.append(flux)
            if self.delay:
                await asyncio.sleep(self.delay)
        h24 = flux == core.Q_HOST_CPU and (params or {}).get("every") == H24_EVERY
        if h24 and self.refuse_h24:
            raise InfluxDBError(message="query exceeded memory limit")
        if h24 and self.dirty_h24:
            host = "host10.example.net"
            return [
                {
                    "host": host,
                    "_measurement": "cpu",
                    "_field": "usage_user",
                    "_value": 1.0,
                }
            ]
        return await super().query(flux, params)


@pytest.fixture
def recorder(reader: FakeReader, monkeypatch: pytest.MonkeyPatch) -> Recorder:
    fake = Recorder()
    serve_reads(monkeypatch, fake)
    return fake


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


svc = core.usage_core_service


async def test_concurrent_first_viewers_share_one_cycle(recorder: Recorder) -> None:
    """Thirty viewers at once, at the read each page view makes (the session check before it
    runs on the database, which the suite gives one connection)."""
    views = await asyncio.gather(
        *(svc.snapshot(BreakdownDimension.REPO) for _ in range(30))
    )
    assert all(not stale for _snap, stale in views)
    assert len(recorder.fixed) == CYCLE
    await svc.close()


async def test_every_click_renders_from_the_board(
    recorder: Recorder, client: httpx.AsyncClient
) -> None:
    assert (await client.get("/panel")).status_code == 200
    recorder.fixed.clear()
    for by in BreakdownDimension:
        for span in HostSpan:
            for sort in ("name", "cpu", "mem"):
                page = await client.get(
                    f"/panel?by={by.value}&span={span.value}&sort={sort}"
                )
                assert page.status_code == 200
    for detail in ("cache", "latency", "tools", "code"):
        assert (await client.get(f"/panel?detail={detail}")).status_code == 200
    assert recorder.fixed == []
    await svc.close()


async def test_every_view_on_a_board_is_from_one_read(
    recorder: Recorder, client: httpx.AsyncClient
) -> None:
    await client.get("/panel")
    board = svc._board
    assert board is not None
    assert len(board.views) == len(BreakdownDimension) * len(HostSpan)
    assert len({snap.read_at for snap in board.views.values()}) == 1
    await svc.close()


async def test_the_loop_reads_on_its_own_and_requests_never_do(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    board_windows(monkeypatch, 0.05, 60.0)
    first, _ = await svc.snapshot(BreakdownDimension.REPO)
    async with asyncio.timeout(30):
        while len(recorder.fixed) < 3 * CYCLE:
            await asyncio.sleep(0.01)
    later, _ = await svc.snapshot(BreakdownDimension.REPO)
    assert later.read_at > first.read_at  # the loop read again, twice or more
    assert len(recorder.fixed) >= 3 * CYCLE
    await svc.close()


async def test_control_with_a_long_interval_nothing_reads_again(
    recorder: Recorder,
) -> None:
    await svc.snapshot(BreakdownDimension.REPO)
    recorder.fixed.clear()
    for _ in range(20):
        await svc.snapshot(BreakdownDimension.SKILL, span=HostSpan.H24)
    await asyncio.sleep(0.05)
    assert recorder.fixed == []
    await svc.close()


async def test_a_failed_cycle_keeps_the_whole_board_and_answers_at_once(
    recorder: Recorder,
) -> None:
    good, _ = await svc.snapshot(BreakdownDimension.SKILL, span=HostSpan.H24)
    recorder.error = InfluxDBError(message="down")
    await svc.read_now()
    recorder.delay = 0.3  # a slow, failing InfluxDB behind the page
    svc._wake_loop()
    loop = asyncio.get_running_loop()
    began = loop.time()
    for by in BreakdownDimension:
        for span in HostSpan:
            snap, stale = await svc.snapshot(by, span=span)
            assert stale, (by, span)
            if (by, span) == (BreakdownDimension.SKILL, HostSpan.H24):
                assert snap == good
    assert loop.time() - began < 0.1  # no request waited on InfluxDB
    await svc.close()


async def test_control_a_board_past_max_age_is_stale(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    board_windows(monkeypatch, 3600.0, 60.0)
    _, stale = await svc.snapshot(BreakdownDimension.REPO)
    assert not stale
    board_windows(monkeypatch, 3600.0, 0.0)  # any age is past the bound
    await asyncio.sleep(0.01)
    _, stale = await svc.snapshot(BreakdownDimension.REPO)
    assert stale
    await svc.close()


async def test_with_no_board_an_influx_failure_is_unavailable(
    recorder: Recorder,
) -> None:
    recorder.error = InfluxDBError(message="down")
    with pytest.raises(core.UsageUnavailableError):
        await svc.snapshot(BreakdownDimension.REPO)
    await svc.close()


async def test_with_no_board_a_defect_is_raised_not_called_influx(
    recorder: Recorder,
) -> None:
    recorder.error = ZeroDivisionError("a bug")
    with pytest.raises(core.ReadCycleError) as raised:
        await svc.snapshot(BreakdownDimension.REPO)
    assert isinstance(raised.value.__cause__, ZeroDivisionError)
    await svc.close()


@pytest.mark.parametrize("dirty", [False, True])
async def test_a_failing_part_shows_empty_in_its_views_only(
    recorder: Recorder, dirty: bool
) -> None:
    recorder.refuse_h24, recorder.dirty_h24 = not dirty, dirty
    ok, ok_stale = await svc.snapshot(BreakdownDimension.REPO, span=HostSpan.H6)
    assert not ok_stale and ok.hosts  # the 6h view is whole and fresh
    for by in BreakdownDimension:
        snap, stale = await svc.snapshot(by, span=HostSpan.H24)
        assert stale and snap.hosts == [] and snap.read_at == ok.read_at
    await svc.close()


async def test_a_part_that_keeps_failing_never_holds_older_figures(
    recorder: Recorder,
) -> None:
    recorder.refuse_h24 = True
    spend = [1.0]
    recorder.answer(core.Q_TOTAL, lambda _params: [{"_value": spend[0]}])
    await svc.snapshot(BreakdownDimension.REPO)
    for value in (2.0, 3.0):
        spend[0] = value
        await svc.read_now()
    h24, stale = await svc.snapshot(BreakdownDimension.REPO, span=HostSpan.H24)
    h6, _ = await svc.snapshot(BreakdownDimension.REPO, span=HostSpan.H6)
    assert stale and h24.spend.today == h6.spend.today == 3.0
    await svc.close()


async def test_a_board_from_before_chicago_midnight_is_stale_and_wakes_the_loop(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [datetime(2026, 11, 23, 5, 59, 58, tzinfo=UTC)]  # 23:59:58 CST, the 22nd
    monkeypatch.setattr(core, "utc_now", lambda: clock[0], raising=False)
    before, _ = await svc.snapshot(BreakdownDimension.REPO)
    clock[0] += timedelta(seconds=3)  # 00:00:01 on the 23rd
    held, stale = await svc.snapshot(BreakdownDimension.REPO)
    assert held.read_at == before.read_at and stale
    async with asyncio.timeout(10):  # the woken loop reads today's board
        while stale:
            await asyncio.sleep(0.01)
            after, stale = await svc.snapshot(BreakdownDimension.REPO)
    assert after.read_at == clock[0]
    await svc.close()


async def test_a_wake_during_a_cycle_starts_the_next_at_once(
    recorder: Recorder,
) -> None:
    await svc.snapshot(BreakdownDimension.REPO)
    recorder.delay = 0.05
    cycled = svc._cycled
    assert cycled is not None
    cycled.clear()
    svc._wake_loop()  # a cycle starts now
    await asyncio.sleep(0.02)
    svc._wake_loop()  # another wake-up while it runs
    await cycled.wait()
    cycled.clear()
    # Inside KEEP_WARM_S (15 s), so the wake-up started this cycle and not the loop's timer.
    await asyncio.wait_for(cycled.wait(), timeout=core.KEEP_WARM_S - 5)
    await svc.close()


async def test_a_failed_cycle_is_logged_by_the_loop(
    recorder: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    await svc.snapshot(BreakdownDimension.REPO)
    caplog.set_level(logging.WARNING)
    recorder.error = InfluxDBError(message="down")
    await svc.read_now()
    assert any("read failed" in r.getMessage() for r in caplog.records)
    await svc.close()


async def test_a_probe_is_answered_from_the_board_inside_the_healthcheck_s_2_s(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    monkeypatch.setattr(svc, "_readiness", core.SharedRead(0.0))
    assert (await client.get("/health/ready")).status_code == 200
    recorder.delay = 3.0
    svc._wake_loop()  # a slow cycle runs behind the probes
    loop = asyncio.get_running_loop()
    began = loop.time()
    assert (await client.get("/health/ready")).status_code == 200
    assert loop.time() - began < 2.0
    await svc.close()


async def test_close_stops_the_loop_and_its_parts_and_nothing_reads_after(
    recorder: Recorder,
) -> None:
    await svc.snapshot(BreakdownDimension.REPO)
    recorder.delay = 0.2
    svc._wake_loop()
    await asyncio.sleep(0.05)  # a cycle is mid-read
    await svc.close()
    leftover = [
        t
        for t in asyncio.all_tasks()
        if t is not asyncio.current_task() and not t.done()
    ]
    recorder.fixed.clear()
    await asyncio.sleep(0.3)
    assert leftover == [] and recorder.fixed == []
    with pytest.raises(core.UsageUnavailableError):
        await svc.snapshot(BreakdownDimension.REPO)
    svc.open()
    recorder.delay = 0.0
    _, stale = await svc.snapshot(BreakdownDimension.REPO)
    assert not stale
    await svc.close()


async def test_the_loop_reads_every_keep_warm_s_while_viewed_else_nothing(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "KEEP_WARM_S", 0.04, raising=False)
    await svc.snapshot(BreakdownDimension.REPO, viewer=False)  # a probe: no viewer
    recorder.fixed.clear()
    await asyncio.sleep(0.15)
    assert recorder.fixed == []  # nobody viewing: the loop waits for a viewer
    await svc.snapshot(BreakdownDimension.REPO)  # a viewer after a quiet spell wakes it
    await asyncio.sleep(0.15)
    assert len(recorder.fixed) >= 2 * CYCLE  # viewed: every KEEP_WARM_S
    await svc.close()
