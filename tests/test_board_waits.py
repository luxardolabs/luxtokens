"""When a request or a probe waits, read_now(), a defect raised to requests, until_midnight, and
close() as a cycle starts. Each case has a control."""

import asyncio
import gc
import warnings
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime

import httpx
import pytest
from influxdb_client.client.exceptions import InfluxDBError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, serve_reads, signed_in_client

svc = core.usage_core_service
DAY_QUERIES = (core.Q_CACHE, core.Q_TOOLS, core.Q_HOOKS)


class Slow(FakeReader):
    """Answers what it holds when the query is SENT, then takes `delay` to deliver it (a slow
    InfluxDB: the answer reflects the instant the query reached it). Optionally a slow /ping."""

    def __init__(self) -> None:
        super().__init__()
        self.delay = 0.0
        self.ping_delay = 0.0
        self.fixed = 0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux in DAY_QUERIES:
            return await super().query(flux, params)
        self.fixed += 1
        try:
            rows = await super().query(flux, params)
        except Exception as e:
            if self.delay:
                await asyncio.sleep(self.delay)
            if isinstance(e, ZeroDivisionError):
                # A fresh defect per failed query, as real code raises.
                raise ZeroDivisionError(*e.args) from None
            raise
        if self.delay:
            await asyncio.sleep(self.delay)
        return rows

    async def version(self) -> str:
        if self.ping_delay:
            await asyncio.sleep(self.ping_delay)
        return await super().version()


@pytest.fixture
def slow(reader: FakeReader, monkeypatch: pytest.MonkeyPatch) -> Slow:
    fake = Slow()
    serve_reads(monkeypatch, fake)
    return fake


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


# --- A: with no board held, a request waits only for the first cycle, never a later one -------


async def test_with_no_board_a_request_never_waits_on_a_later_cycle(slow: Slow) -> None:
    slow.error = InfluxDBError(message="down")
    with pytest.raises(core.UsageUnavailableError):
        await svc.snapshot(BreakdownDimension.REPO)  # the first cycle ended: no board
    slow.delay = 5.0  # InfluxDB now hangs before failing
    svc._wake_loop()  # the loop's next cycle (a viewer back, the idle timer)
    await asyncio.sleep(0.05)  # it is mid-read
    loop = asyncio.get_running_loop()
    began = loop.time()
    with pytest.raises(core.UsageUnavailableError):
        await svc.snapshot(BreakdownDimension.REPO, viewer=False)
    waited = loop.time() - began
    await svc.close()
    assert waited < 1.0, (
        f"the request waited {waited:.2f}s on a cycle that was not the first"
    )


async def test_control_with_a_board_a_request_mid_cycle_answers_at_once(
    slow: Slow,
) -> None:
    await svc.snapshot(BreakdownDimension.REPO)
    slow.error = InfluxDBError(message="down")
    slow.delay = 5.0
    svc._wake_loop()
    await asyncio.sleep(0.05)
    loop = asyncio.get_running_loop()
    began = loop.time()
    await svc.snapshot(BreakdownDimension.REPO, viewer=False)
    waited = loop.time() - began
    await svc.close()
    assert waited < 1.0


# --- B: readiness inside the healthcheck's 2 s ----------------------------------------------


async def test_a_probe_at_startup_answers_inside_2_s_while_the_first_cycle_hangs(
    slow: Slow, client: httpx.AsyncClient
) -> None:
    slow.delay = 2.5  # InfluxDB slow at startup (INFLUX__TIMEOUT_MS is 10 s)
    loop = asyncio.get_running_loop()
    began = loop.time()
    await client.get("/health/ready")
    took = loop.time() - began
    await svc.close()
    assert took < 2.0, f"the probe took {took:.2f}s"


async def test_a_probe_answers_inside_2_s_while_ping_hangs(
    slow: Slow, client: httpx.AsyncClient
) -> None:
    assert (await client.get("/panel")).status_code == 200  # a viewer: the first board
    assert (await client.get("/health/ready")).status_code == 200  # a fresh board held
    slow.ping_delay = 2.5  # InfluxDB stops answering; /ping waits out its deadline
    loop = asyncio.get_running_loop()
    began = loop.time()
    await client.get("/health/ready")
    took = loop.time() - began
    await svc.close()
    assert took < 2.0, f"the probe took {took:.2f}s"


async def test_control_a_probe_with_a_board_and_a_quick_ping_is_quick(
    slow: Slow, client: httpx.AsyncClient
) -> None:
    assert (await client.get("/panel")).status_code == 200  # a viewer: the first board
    assert (await client.get("/health/ready")).status_code == 200
    slow.delay = 2.5
    svc._wake_loop()
    loop = asyncio.get_running_loop()
    began = loop.time()
    assert (await client.get("/health/ready")).status_code == 200
    took = loop.time() - began
    await svc.close()
    assert took < 0.5


# --- C: read_now() ---------------------------------------------------------------------------


async def test_read_now_mid_cycle_waits_for_a_cycle_begun_after_it(slow: Slow) -> None:
    spend = [1.0]
    slow.answer(core.Q_TOTAL, lambda _p: [{"_value": spend[0]}])
    await svc.snapshot(BreakdownDimension.REPO)
    slow.delay = 0.2
    svc._wake_loop()
    await asyncio.sleep(0.05)  # a cycle is mid-read, its queries already sent
    spend[0] = 2.0  # what InfluxDB answers changes
    await svc.read_now()
    snap, _ = await svc.snapshot(BreakdownDimension.REPO)
    await svc.close()
    assert snap.spend.today == 2.0, "read_now returned the cycle begun before it"


async def test_control_read_now_from_idle_sees_the_change(slow: Slow) -> None:
    spend = [1.0]
    slow.answer(core.Q_TOTAL, lambda _p: [{"_value": spend[0]}])
    await svc.snapshot(BreakdownDimension.REPO)
    spend[0] = 2.0
    await svc.read_now()
    snap, _ = await svc.snapshot(BreakdownDimension.REPO)
    await svc.close()
    assert snap.spend.today == 2.0


async def test_read_now_after_close_reads_nothing(slow: Slow) -> None:
    await svc.snapshot(BreakdownDimension.REPO)
    await svc.close()
    slow.fixed = 0
    with pytest.raises(core.UsageUnavailableError):
        await asyncio.wait_for(svc.read_now(), timeout=0.5)  # refused: closed
    reads = slow.fixed
    leftover = svc._loop
    await svc.close()
    assert reads == 0 and leftover is None, f"{reads} queries after close()"


# --- D: a defect is raised to each request as a fresh error, chained from it -------------------


def _depth(e: BaseException) -> int:
    n, tb = 0, e.__traceback__
    while tb is not None:
        n, tb = n + 1, tb.tb_next
    return n


async def test_a_defect_raised_to_many_requests_keeps_one_traceback(slow: Slow) -> None:
    slow.error = ZeroDivisionError("a bug")
    depths = []
    for _ in range(20):
        with pytest.raises(core.ReadCycleError) as caught:
            await svc.snapshot(BreakdownDimension.REPO)
        assert isinstance(caught.value.__cause__, ZeroDivisionError)
        depths.append(_depth(caught.value.__cause__))
    await svc.close()
    assert depths[-1] == depths[1], f"traceback depth grew {depths[1]} -> {depths[-1]}"


async def test_control_each_failed_cycle_is_a_fresh_defect(slow: Slow) -> None:
    slow.error = ZeroDivisionError("a bug")
    with pytest.raises(core.ReadCycleError) as first:
        await svc.snapshot(BreakdownDimension.REPO)
    await svc.read_now()
    with pytest.raises(core.ReadCycleError) as second:
        await svc.snapshot(BreakdownDimension.REPO)
    await svc.close()
    assert first.value.__cause__ is not second.value.__cause__


# --- until_midnight (controls: DST both ways, midnight exactly, the minute before) ----------


@pytest.mark.parametrize(
    ("now", "seconds"),
    [
        (datetime(2026, 11, 27, 6, 0, tzinfo=UTC), 86400.0),  # midnight CST exactly
        (datetime(2026, 11, 28, 5, 59, tzinfo=UTC), 60.0),  # 23:59 CST
        (
            datetime(2027, 11, 7, 4, 0, tzinfo=UTC),
            3600.0,
        ),  # 23:00 CDT, before fall-back
        (datetime(2027, 11, 7, 5, 0, tzinfo=UTC), 90000.0),  # fall-back day: 25 h
        (datetime(2027, 3, 14, 6, 0, tzinfo=UTC), 82800.0),  # spring-forward day: 23 h
        (datetime(2027, 3, 15, 4, 59, 59, 500000, tzinfo=UTC), 1.0),  # floor of 1 s
    ],
)
def test_control_until_midnight(now: datetime, seconds: float) -> None:
    assert core.until_midnight(now) == seconds


# --- E: close() as a cycle starts ----------------------------------------------------------


async def _close_as_a_cycle_starts(steps: int) -> list[str]:
    """close() `steps` loop ticks after a wake-up; the RuntimeWarnings left behind."""
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        svc.open()
        await svc.snapshot(BreakdownDimension.REPO)
        svc._wake_loop()
        for _ in range(steps):
            await asyncio.sleep(0)
        await svc.close()
        gc.collect()
    return [str(w.message) for w in seen if issubclass(w.category, RuntimeWarning)]


async def test_close_as_a_cycle_starts_leaves_no_query_unawaited(slow: Slow) -> None:
    left = {k: await _close_as_a_cycle_starts(k) for k in range(8)}
    hit = {k: len(v) for k, v in left.items() if v}
    assert not hit, (
        f"never-awaited coroutines by tick: {hit}; {next(iter(left.values()), [])[:1]}"
    )


async def test_control_close_while_idle_leaves_nothing(slow: Slow) -> None:
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        await svc.snapshot(BreakdownDimension.REPO)
        await asyncio.sleep(0.01)
        await svc.close()
        gc.collect()
    assert [w for w in seen if issubclass(w.category, RuntimeWarning)] == []
