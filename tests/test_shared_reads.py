"""InfluxDB load stays bounded whatever the number of viewers or probes: one read per part of the
page shared by every viewer, one readiness check shared by every probe, and a read that fails
stops its other queries. Readiness reads the bucket with the token. Each case has a control."""

import asyncio
from collections.abc import AsyncIterator, Mapping

import httpx
import pytest
from influxdb_client.client.exceptions import InfluxDBError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension, HostSpan
from app.services.core import usage_core_service as core
from tests.conftest import (
    NOW,
    FakeReader,
    board_windows,
    serve_reads,
    signed_in_client,
    use_reader,
)

DAY_QUERIES = (core.Q_CACHE, core.Q_TOOLS, core.Q_HOOKS)
# One board cycle: the base's 12 queries, one breakdown per dimension, three host queries per span.
CYCLE = 12 + len(BreakdownDimension) + 3 * len(HostSpan)


class CountingReader(FakeReader):
    """Answers every query empty after a short wait, counting each query and the most running at
    once (the day read's queries apart)."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []
        self.versions = 0
        self.running = 0
        self.peak = 0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        self.calls.append(flux)
        fixed = flux not in DAY_QUERIES
        if fixed:
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            await asyncio.sleep(0.02)
            return await super().query(flux, params)
        finally:
            if fixed:
                self.running -= 1

    async def version(self) -> str:
        self.versions += 1
        await asyncio.sleep(0.02)
        return await super().version()


@pytest.fixture
def counting(reader: FakeReader, monkeypatch: pytest.MonkeyPatch) -> CountingReader:
    fake = CountingReader()
    serve_reads(monkeypatch, fake)
    # The production reuse windows.
    board_windows(monkeypatch, 15.0, 120.0)
    monkeypatch.setattr(
        core.usage_core_service, "_readiness", core.SharedRead(core.READY_TTL_S)
    )
    return fake


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


async def test_concurrent_viewers_share_one_snapshot_read(
    counting: CountingReader,
) -> None:
    """Thirty viewers at once, at the read each page view makes (the session check before it
    runs on the database, which the suite gives one connection)."""
    views = await asyncio.gather(
        *(core.usage_core_service.snapshot(BreakdownDimension.REPO) for _ in range(30))
    )
    assert all(not stale for _snap, stale in views)
    fixed = [f for f in counting.calls if f not in DAY_QUERIES]
    # One board cycle is CYCLE fixed queries (the base's 12 with Q_TOTAL four times, a breakdown
    # per dimension, three host queries per span): 30 viewers send them once.
    assert len(fixed) == CYCLE, len(fixed)
    assert counting.peak <= CYCLE, counting.peak
    await core.usage_core_service.close()


async def test_a_click_on_another_breakdown_reads_nothing(
    counting: CountingReader, client: httpx.AsyncClient
) -> None:
    for by in ("repo", "host"):
        assert (await client.get(f"/panel?by={by}")).status_code == 200
    fixed = [f for f in counting.calls if f not in DAY_QUERIES]
    # The first view's cycle read every breakdown: the second click is served from the board.
    assert len(fixed) == CYCLE, len(fixed)
    await core.usage_core_service.close()


async def test_a_shared_read_is_reused_in_its_window_then_read_anew() -> None:
    reads = 0

    async def read() -> int:
        nonlocal reads
        reads += 1
        return reads

    shared: core.SharedRead[str, int] = core.SharedRead(0.05)
    assert [await shared.get("k", read) for _ in range(3)] == [1, 1, 1]
    await asyncio.sleep(0.06)
    assert await shared.get("k", read) == 2


async def test_a_held_failure_is_reused_in_its_window() -> None:
    reads = 0

    async def read() -> int:
        nonlocal reads
        reads += 1
        raise InfluxDBError(message="down")

    shared: core.SharedRead[str, int] = core.SharedRead(5.0)
    for _ in range(3):
        with pytest.raises(InfluxDBError):
            await shared.get("k", read)
    assert reads == 1


async def test_close_stops_a_shared_read_and_its_callers_see_a_read_failure() -> None:
    started = asyncio.Event()

    async def read() -> int:
        started.set()
        await asyncio.Event().wait()
        return 1

    shared: core.SharedRead[str, int] = core.SharedRead(5.0)
    caller = asyncio.ensure_future(shared.get("k", read))
    await started.wait()
    await shared.close()
    with pytest.raises(ConnectionError):
        await caller


class StuckReader(FakeReader):
    """Q_SPARK fails at once; every other fixed query waits until it is cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.live = 0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux in DAY_QUERIES:
            return []
        if flux == core.Q_SPARK:
            raise InfluxDBError(message="down")
        self.live += 1
        try:
            await asyncio.Event().wait()
        finally:
            self.live -= 1
        return []


async def test_a_failed_read_stops_its_other_queries(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    stuck = StuckReader()
    serve_reads(monkeypatch, stuck)
    with pytest.raises(core.UsageUnavailableError):
        await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    await asyncio.sleep(0)
    assert stuck.live == 0, f"{stuck.live} queries still running after the read failed"
    await core.usage_core_service.close()


async def test_control_a_good_read_leaves_nothing_running(
    counting: CountingReader,
) -> None:
    snap, stale = await core.usage_core_service.snapshot(
        BreakdownDimension.REPO, now=NOW
    )
    assert not stale and snap.read_at == NOW
    assert counting.running == 0
    await core.usage_core_service.close()


class RefusingReader(CountingReader):
    """An InfluxDB that answers /ping but refuses every read (a revoked token: 401)."""

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        self.calls.append(flux)
        raise InfluxDBError(message="unauthorized")


async def test_ready_is_503_when_the_token_cannot_read(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    serve_reads(monkeypatch, RefusingReader())
    r = await client.get("/health/ready")
    assert r.status_code == 503, r.text


async def test_control_ready_is_200_when_the_page_reads(
    counting: CountingReader, client: httpx.AsyncClient
) -> None:
    r = await client.get("/health/ready")
    assert r.status_code == 200, r.text
    await core.usage_core_service.close()


class SystemRefused(CountingReader):
    """A token that reads bucket `claude` but not `system` (the host CPU/memory queries)."""

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux in (core.Q_HOST_CPU, core.Q_HOST_MEM, core.Q_HOST_NOW):
            raise InfluxDBError(message='could not find bucket "system"')
        return await super().query(flux, params)


async def test_ready_is_503_when_any_bucket_the_page_reads_is_refused(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    serve_reads(monkeypatch, SystemRefused())
    assert (await client.get("/health/ready")).status_code == 503
    # The host charts are their own part: the spend figures still show, marked stale.
    page = await client.get("/panel")
    assert (
        page.status_code == 200
        and 'live-word">stale<' in page.text
        and "$" in page.text
    )
    await core.usage_core_service.close()


class DayQueriesTimeOut(CountingReader):
    """Every fixed query reads; every one of today's event queries times out."""

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux in DAY_QUERIES:
            raise TimeoutError
        return await super().query(flux, params)


async def test_ready_stays_200_when_only_the_day_figures_fail(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    """The documented contract: the day figures degrade on their own, the page still serves."""
    serve_reads(monkeypatch, DayQueriesTimeOut())
    assert (await client.get("/health/ready")).status_code == 200
    page = await client.get("/panel")
    assert page.status_code == 200 and 'live-word">live<' in page.text
    assert "unavailable" in page.text  # the day sections say so themselves
    await core.usage_core_service.close()


async def test_a_revoked_token_is_not_ready_after_the_loop_s_next_cycle(
    monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    """A probe is answered from the board (inside the healthcheck's 2 s); once the loop's next
    cycle fails, the next probe (past READY_TTL_S) is 503."""
    fake = PingStillAnswers()
    use_reader(monkeypatch, fake)
    ready_ttl = 0.1
    monkeypatch.setattr(
        core.usage_core_service, "_readiness", core.SharedRead(ready_ttl)
    )
    assert (await client.get("/health/ready")).status_code == 200
    fake.error = InfluxDBError(message="unauthorized")  # the token is revoked now
    await core.usage_core_service.read_now()
    await asyncio.sleep(ready_ttl + 0.05)
    assert (await client.get("/health/ready")).status_code == 503
    page = await client.get("/panel")
    assert page.status_code == 200 and 'live-word">stale<' in page.text
    await core.usage_core_service.close()


class SlowDay(CountingReader):
    """Fixed queries answer at once; each of today's event queries takes `day_s`."""

    def __init__(self, day_s: float) -> None:
        super().__init__()
        self.day_s = day_s

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux in DAY_QUERIES:
            await asyncio.sleep(self.day_s)
            return []
        self.calls.append(flux)
        return []


class HeldDay(CountingReader):
    """Fixed queries answer at once; today's event queries answer only once `release` is set,
    so a caller that waits for them waits until the test lets them go."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()
        self.day_started = asyncio.Event()

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux in DAY_QUERIES:
            self.day_started.set()
            await self.release.wait()
            return []
        self.calls.append(flux)
        return []


# A readiness that waited on the day read would wait until the test released it: this bound is
# only how long the test lets that hang before it fails, far past DAY_WAIT_S and any load.
NEVER_ANSWERED_S = 30.0


async def test_a_cold_start_snapshot_never_waits_on_the_day_read(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    monkeypatch.setattr(core, "DAY_WAIT_S", 0.2, raising=False)
    # The day read never answers while readiness is asked: readiness waits DAY_WAIT_S for it at
    # most, so it answers with the day read still running.
    held = HeldDay()
    serve_reads(monkeypatch, held)
    try:
        async with asyncio.timeout(NEVER_ANSWERED_S):
            ready = await client.get("/health/ready")
        assert ready.status_code == 200
        assert held.day_started.is_set() and not held.release.is_set()
        page = await client.get("/panel")
        assert page.status_code == 200 and 'live-word">live<' in page.text
    finally:
        held.release.set()
        await core.usage_core_service.close()


async def test_control_a_quick_day_read_is_waited_for(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "DAY_WAIT_S", 1.0, raising=False)
    serve_reads(monkeypatch, SlowDay(day_s=0.01))
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    assert snap.cache is not None and snap.tools is not None and snap.hooks is not None
    await core.usage_core_service.close()


class PingStillAnswers(FakeReader):
    """/ping keeps naming its version while the reads fail (`error` set): the page goes stale."""

    async def version(self) -> str:
        return "v2.7.12"


async def test_ready_is_503_while_the_page_shows_a_stale_snapshot(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    fake = PingStillAnswers()
    use_reader(monkeypatch, fake)
    assert (
        await client.get("/health/ready")
    ).status_code == 200  # a good snapshot is held
    fake.error = InfluxDBError(message="down")
    await core.usage_core_service.read_now()  # the loop's next cycle fails
    assert (await client.get("/health/ready")).status_code == 503
    page = await client.get("/panel")
    assert page.status_code == 200 and 'live-word">stale<' in page.text


async def test_concurrent_probes_share_one_readiness_check(
    counting: CountingReader,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # How many reads 200 probes cost, not how fast a busy machine answers them.
    monkeypatch.setattr(core, "PROBE_S", 30.0)
    probes = await asyncio.gather(*(client.get("/health/ready") for _ in range(200)))
    assert {p.status_code for p in probes} == {200}
    fixed = [f for f in counting.calls if f not in DAY_QUERIES]
    # One readiness answer: one version check and one board cycle's fixed queries.
    assert counting.versions == 1 and len(fixed) == CYCLE, (
        counting.versions,
        len(fixed),
    )
    await core.usage_core_service.close()


async def test_probes_and_viewers_share_the_same_snapshot_read(
    counting: CountingReader, client: httpx.AsyncClient
) -> None:
    await asyncio.gather(
        *(client.get("/health/ready") for _ in range(20)),
        *(core.usage_core_service.snapshot(BreakdownDimension.REPO) for _ in range(20)),
    )
    fixed = [f for f in counting.calls if f not in DAY_QUERIES]
    assert len(fixed) == CYCLE, len(fixed)
    await core.usage_core_service.close()
