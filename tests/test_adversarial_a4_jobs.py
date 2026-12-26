"""The shared reads and the loops, after an outage, while the store hangs and across
a repeated midnight. Each has a control."""

import asyncio
import re
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.crud.usage_crud import Row
from app.models.enum_model import BreakdownDimension, RangePreset
from app.schemas.history_schema import HistoryChoice, HourGrid, Period
from app.services.core import breakdowns_core_service as bd
from app.services.core import history_core_service as h
from app.services.core import usage_core_service as core
from app.services.core import usage_trends_core_service as api_trends
from app.services.core.usage_store_core_service import StoreRead
from app.services.views import breakdowns_view_service as bd_view
from app.services.views import report_view_service as report_view
from app.services.views import trends_view_service as trends_view
from tests.conftest import FakeReader, signed_in_client, store_down
from tests.test_history_core import HistoryReader, cost

NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)  # 14:00 in Chicago
TODAY = date(2026, 12, 3)
DISPLAYS = 10
CHICAGO = ZoneInfo("America/Chicago")


class Clock:
    def __init__(self) -> None:
        self.now = NOW


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    held = Clock()
    for module in (h, bd, bd_view, report_view, api_trends):
        monkeypatch.setattr(module, "utc_now", lambda: held.now)
    return held


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> HistoryReader:
    fake = HistoryReader()
    monkeypatch.setattr(h, "store", fake)
    monkeypatch.setattr(bd, "store", fake)
    monkeypatch.setattr(h, "history_core_service", h.HistoryCoreService())
    monkeypatch.setattr(bd, "breakdowns_core_service", bd.BreakdownsCoreService())
    monkeypatch.setattr(api_trends, "_HELD", {})
    return fake


@pytest.fixture
async def page(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


def _down(_: Mapping[str, object]) -> list[Row]:
    raise store_down()


# --- 1. request counts of an earlier read, beside today's spend ----------------------------------


@pytest.mark.parametrize("path", ["/breakdowns?range=7d", "/report/2026-12"])
@pytest.mark.parametrize("rollup_fails", [False, True], ids=["control", "rollup-fails"])
async def test_request_counts_of_an_earlier_read_are_marked(
    page: httpx.AsyncClient,
    store: HistoryReader,
    clock: Clock,
    path: str,
    rollup_fails: bool,
) -> None:
    """Six hours on, the spend is read and only the rollup's read fails."""
    day = {"_time": h.day_start(TODAY), "host": "gmain"}
    clock.now = NOW - timedelta(hours=6)
    store.cost = [cost(TODAY, 10.0, host="gmain")]
    store.answer(bd.Q_REQUEST_DAYS, [{**day, "_value": 111}])
    assert ">111<" in (await page.get(path)).text
    clock.now = NOW
    store.cost = [cost(TODAY, 90.0, host="gmain")]
    store.answer(bd.Q_REQUEST_DAYS, _down if rollup_fails else [{**day, "_value": 999}])
    html = (await page.get(path)).text
    assert "$90.00" in html
    if not rollup_fails:
        assert ">999<" in html and 'class="live stale"' not in html
        return
    old = re.search(r">111<", html) is not None
    marked = 'class="live stale"' in html or "could not be read" in html
    assert not old or marked, "111 requests of 6 h ago beside $90.00 of now, unmarked"


# --- 2. the hour grid is every caller's own read -------------------------------------------------


@pytest.mark.parametrize("down", [False, True], ids=["healthy", "store-hangs"])
@pytest.mark.parametrize("read", ["control-day-facts", "hour-grid"])
async def test_ten_displays_share_one_hour_grid_read(
    store: HistoryReader,
    monkeypatch: pytest.MonkeyPatch,
    clock: Clock,
    down: bool,
    read: str,
) -> None:
    """Each read takes 50 ms, two at once, as the history's gate lets them."""
    whole, gate = store.query, asyncio.Semaphore(2)

    async def slowly(query: str | StoreRead, params: Mapping[str, object]) -> list[Row]:
        async with gate:
            await asyncio.sleep(0.05)
            return await whole(query, params)

    monkeypatch.setattr(store, "query", slowly)
    ask = api_trends.UsageTrendsCoreService.trends
    choice = HistoryChoice(range=RangePreset.D7)
    store.cost = [cost(TODAY, 3.0)]
    await ask(choice, NOW)
    store.sent.clear()
    store.error = store_down() if down else None
    later = NOW + h.HOURLY_TTL
    answers = await asyncio.gather(*(ask(choice, later) for _ in range(DISPLAYS)))
    assert all(a.stale is down for a in answers)
    query = h.Q_DAY_COST if read == "control-day-facts" else h.Q_HOURLY_COST
    n = store.sent.count(query.name)
    # Once the days' read has failed, the hours held are answered with no read of their own.
    assert n == (0 if down and query is h.Q_HOURLY_COST else 1), (
        f"{n} reads of {query.name}: hanging, the last display waits {n // 2} x"
        f" {settings.database.command_timeout} s"
    )


async def test_callers_of_one_hour_grid_share_its_read_and_its_failure(
    store: HistoryReader,
) -> None:
    svc, week = h.HistoryCoreService(), Period(first=TODAY, last=TODAY)

    async def ask() -> object:
        try:
            return await svc.hourly(week, {}, NOW)
        except h.HistoryUnavailableError as failed:
            return str(failed)

    store.error = store_down()
    failed = await asyncio.gather(*(ask() for _ in range(DISPLAYS)))
    assert all(isinstance(f, str) for f in failed)
    assert store.sent.count(h.Q_HOURLY_COST.name) == 1
    store.error = None
    grids = await asyncio.gather(*(ask() for _ in range(DISPLAYS)))
    assert all(isinstance(g, HourGrid) for g in grids)
    assert store.sent.count(h.Q_HOURLY_COST.name) == 2


# --- 3. today's event figures after an outage ----------------------------------------------------


@pytest.mark.parametrize("outage", [False, True], ids=["control", "one-minute-outage"])
async def test_todays_tools_come_back_with_the_store(
    reader: FakeReader, outage: bool
) -> None:
    """The store is out for one minute, just as the day read is due, then answers everything."""
    svc = core.usage_core_service
    repo = BreakdownDimension.REPO
    ran = {"tool": "Bash", "decided": 1, "rejected": 0, "ran": 1, "failed": 0}
    reader.answer(core.Q_TOOLS, [{**ran, "ms": 10, "slowest": 10}])
    first, _ = await svc.snapshot(repo, now=NOW)
    assert first.tools
    reader.error = store_down() if outage else None
    _, stale = await svc.snapshot(repo, now=NOW + timedelta(minutes=5))
    assert stale is outage
    await asyncio.sleep(0.02)
    reader.error = None
    reader.answer(core.Q_TOOLS, [{**ran, "ran": 7, "ms": 10, "slowest": 10}])
    slices = len(core.day_slices(core.windows_for(NOW, CHICAGO).today, NOW))
    seen = []
    for seconds in range(360, 660, 15):  # the loop's own pace, the store answering
        snap, stale = await svc.snapshot(repo, now=NOW + timedelta(seconds=seconds))
        await asyncio.sleep(0.01)
        assert not stale and snap.tools
        seen.append(snap.tools[0].ran or 0)
    if outage:
        # What was held at first, and the day read again at the next refresh, not at the hold's end.
        assert seen[0] == slices and min(seen[1:]) > slices, seen


async def test_a_query_that_keeps_failing_is_shown_as_unavailable_in_ten_minutes(
    reader: FakeReader,
) -> None:
    """The store answers everything but the tools: what was read of them is held while it is under
    ten minutes old, and never shown as today's past that."""
    svc, repo = core.usage_core_service, BreakdownDimension.REPO
    ran = {"tool": "Bash", "decided": 1, "rejected": 0, "ran": 1, "failed": 0}
    reader.answer(core.Q_TOOLS, [{**ran, "ms": 10, "slowest": 10}])
    await svc.snapshot(repo, now=NOW)
    reader.answer(core.Q_TOOLS, _down)
    held = {}
    for minute in (5, 6, 9, 10, 11, 16):
        snap, stale = await svc.snapshot(repo, now=NOW + timedelta(minutes=minute))
        await asyncio.sleep(0.02)
        assert not stale and snap.cache is not None
        held[minute] = snap.tools is not None
    assert held == {5: True, 6: True, 9: True, 10: False, 11: False, 16: False}


# --- 4. the timeouts one answer adds up ----------------------------------------------------------


@pytest.mark.parametrize("hangs", [False, True], ids=["control", "store-hangs"])
@pytest.mark.parametrize("what", ["trends", "trends page", "breakdowns page", "report"])
async def test_one_answer_waits_for_one_timeout(
    page: httpx.AsyncClient,
    store: HistoryReader,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
    hangs: bool,
) -> None:
    """An hour after a good read everything is due, and every read hangs until its timeout."""
    monkeypatch.setattr(trends_view, "utc_now", lambda: clock.now)
    store.cost = [cost(TODAY, 3.0)]
    timeout = 0.4

    async def stale() -> bool:
        if what == "trends":
            choice = HistoryChoice(range=RangePreset.D7)
            answer = await api_trends.UsageTrendsCoreService.trends(choice, clock.now)
            return answer.stale
        paths = {
            "trends page": "/trends?range=7d",
            "breakdowns page": "/breakdowns?range=7d",
            "report": "/report/2026-12",
        }
        return 'class="live stale"' in (await page.get(paths[what])).text

    assert not await stale()
    whole = store.query
    waits = []

    async def hanging(
        query: str | StoreRead, params: Mapping[str, object]
    ) -> list[Row]:
        if not hangs:
            return await whole(query, params)
        waits.append(asyncio.get_running_loop().time())
        await asyncio.sleep(timeout)
        raise store_down()

    monkeypatch.setattr(store, "query", hanging)
    clock.now = NOW + timedelta(hours=1)
    assert await stale() is hangs
    # One round of reads, sent together: none starts after the first has timed out.
    assert not waits or max(waits) - min(waits) < timeout


async def test_a_day_that_settles_in_an_outage_is_still_served(
    store: HistoryReader,
) -> None:
    """Yesterday was last read before its midnight; today is read, then the store goes down
    before yesterday's settled read."""
    yesterday = TODAY - timedelta(days=1)
    midnight = h.day_start(TODAY)
    store.cost = [cost(yesterday, 4.0), cost(TODAY, 1.0)]
    svc = h.HistoryCoreService()
    both = Period(first=yesterday, last=TODAY)
    await svc.facts(both, midnight + timedelta(minutes=5))
    settled = midnight + h.SETTLE + timedelta(minutes=1)
    await svc.facts(Period(first=TODAY, last=TODAY), settled)
    store.error = store_down()
    facts = await svc.facts(both, settled + timedelta(seconds=10))
    assert facts.stale and h.totals(facts, both, {}).usd == 5.0


# --- 5. a midnight that happens twice ------------------------------------------------------------


@pytest.mark.parametrize(
    "zone", ["America/Chicago", "Atlantic/Azores", "America/Havana"]
)
def test_today_starts_at_its_first_midnight_all_day(zone: str) -> None:
    """Every quarter hour of 2027's autumn clock-change day, Today's start is the history's."""
    tz = ZoneInfo(zone)
    day = date(2027, 10, 31) if zone == "Atlantic/Azores" else date(2027, 11, 7)
    start = datetime(day.year, day.month, day.day, tzinfo=tz).astimezone(UTC)
    wrong = []
    for n in range(25 * 4):
        now = start + timedelta(minutes=15 * n)
        assert now.astimezone(tz).date() == day
        if core.windows_for(now, tz).today != start:
            wrong.append(now.isoformat())
    assert not wrong, f"Today leaves out its first hour at {wrong}"


# --- 6. a cycle's defect, an outage, and shutdown ------------------------------------------------


async def test_control_the_loop_outlives_a_defect_and_an_outage(
    reader: FakeReader,
) -> None:
    svc = core.usage_core_service
    repo = BreakdownDimension.REPO
    reader.answer(core.Q_TOTAL, [{"_value": 1.0}])
    await svc.snapshot(repo)
    loop = svc._loop
    for error in (ValueError("a defect"), store_down()):
        reader.error = error
        await svc.read_now()
        assert (await svc.snapshot(repo))[1] is True
    reader.error = None
    reader.answer(core.Q_TOTAL, [{"_value": 2.0}])
    await svc.read_now()
    snap, stale = await svc.snapshot(repo)
    assert (snap.spend.today, stale) == (2.0, False)
    assert svc._loop is loop


async def test_control_close_leaves_no_task(reader: FakeReader) -> None:
    before = asyncio.all_tasks()
    svc = core.usage_core_service
    svc.start_keeping_warm()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    await svc.close()
    assert not {t for t in asyncio.all_tasks() - before if not t.done()}
