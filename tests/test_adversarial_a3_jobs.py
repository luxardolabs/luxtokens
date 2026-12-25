"""The history the app holds in memory between reads, when a read fails, hangs or is cancelled,
in any display zone and across its clock changes. Each has a control."""

import asyncio
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.crud.usage_crud import Row
from app.main import app
from app.schemas.history_schema import Period
from app.services.core import breakdowns_core_service as bd
from app.services.core import first_day_core_service as first_day
from app.services.core import history_core_service as h
from app.services.core import usage_trends_core_service as api_trends
from app.services.core.usage_store_core_service import StoreRead
from app.services.views import breakdowns_view_service as bd_view
from app.services.views import report_view_service as report_view
from tests.conftest import claimed_device_key, signed_in_client, store_down
from tests.store_rows import cost as cost_point
from tests.store_rows import insert
from tests.test_history_core import HistoryReader, cost

NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)  # 14:00 in Chicago
TODAY = date(2026, 12, 3)
NOV_30 = date(2026, 11, 30)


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
    """The store's answers, and services that have read nothing yet."""
    fake = HistoryReader()
    monkeypatch.setattr(h, "store", fake)
    monkeypatch.setattr(bd, "store", fake)
    monkeypatch.setattr(h, "history_core_service", h.HistoryCoreService())
    monkeypatch.setattr(bd, "breakdowns_core_service", bd.BreakdownsCoreService())
    return fake


@pytest.fixture
async def page(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


@pytest.fixture
async def display(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        yield c


def _usd(facts: h.HistoryFacts, day: date) -> float | None:
    return h.totals(facts, Period(first=day, last=day), {}).usd


# --- a finished month whose last day was read before it ended ------------------------------------


async def _november_after_an_outage(
    page: httpx.AsyncClient, store: HistoryReader, clock: Clock, path: str
) -> str:
    """The page viewed on Nov 30 at 10:00 ($10 so far that day), and again on Dec 1 at 09:00 with
    the store down: Nov 30 went on to $50, which nobody read."""
    store.cost = [cost(NOV_30, 10.0, repo="luxpm")]
    clock.now = datetime(2026, 11, 30, 16, 0, tzinfo=UTC)
    assert (await page.get("/report/2026-11")).status_code == 200
    store.cost = [cost(NOV_30, 50.0, repo="luxpm")]
    store.error = store_down()
    clock.now = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    answer = await page.get(path)
    assert answer.status_code == 200
    assert "$10.00" in answer.text and "$50.00" not in answer.text
    main: str = answer.text.split('class="history page"', 1)[1]
    return main


async def test_a_report_served_from_an_earlier_read_says_stale(
    page: httpx.AsyncClient, store: HistoryReader, clock: Clock
) -> None:
    html = await _november_after_an_outage(page, store, clock, "/report/2026-11")
    assert 'class="live stale"' in html, "$10.00 of November's $50.00, not marked"


async def test_control_a_report_just_read_is_not_stale(
    page: httpx.AsyncClient, store: HistoryReader, clock: Clock
) -> None:
    store.cost = [cost(NOV_30, 10.0, repo="luxpm")]
    html = (await page.get("/report/2026-11")).text
    assert 'class="live ok"' in html and 'class="live stale"' not in html


async def test_control_breakdowns_of_the_same_figures_says_stale(
    page: httpx.AsyncClient, store: HistoryReader, clock: Clock
) -> None:
    html = await _november_after_an_outage(
        page, store, clock, "/breakdowns?range=last-month"
    )
    assert 'class="live stale"' in html


# --- when a stale answer says it was read --------------------------------------------------------


async def test_a_stale_trends_answer_says_when_its_figures_were_read(
    display: httpx.AsyncClient, store: HistoryReader, clock: Clock
) -> None:
    store.cost = [cost(TODAY, 3.0)]
    assert (await display.get("/api/v1/usage/trends")).status_code == 200
    store.error = store_down()
    clock.now = NOW + timedelta(hours=3)
    data = (await display.get("/api/v1/usage/trends")).json()["data"]
    assert data["stale"] is True and data["bars"][-1]["total"] == 3.0
    read_at = datetime.fromisoformat(data["read_at"])
    assert read_at == NOW, f"figures read at {NOW} say they were read at {read_at}"


async def test_control_a_trends_answer_recovers_with_the_store(
    display: httpx.AsyncClient, store: HistoryReader, clock: Clock
) -> None:
    """The answers kept per history version never keep an outage's mark, or its figures."""
    store.cost = [cost(TODAY, 3.0)]
    first = (await display.get("/api/v1/usage/trends")).json()["data"]
    assert (first["stale"], datetime.fromisoformat(first["read_at"])) == (False, NOW)
    store.error = store_down()
    clock.now = NOW + timedelta(minutes=2)
    assert (await display.get("/api/v1/usage/trends")).json()["data"]["stale"] is True
    store.error = None
    clock.now = NOW + timedelta(minutes=4)
    data = (await display.get("/api/v1/usage/trends")).json()["data"]
    assert (data["stale"], data["bars"][-1]["total"]) == (False, 3.0)


async def test_a_day_kept_from_its_live_read_says_that_reads_time(
    store: HistoryReader,
) -> None:
    """Yesterday was read at 14:00 and never since: its figures are that read's, on every later
    answer, and it is read again as soon as the store answers."""
    svc = h.HistoryCoreService()
    period = Period(first=TODAY, last=TODAY)
    store.cost = [cost(TODAY, 3.0)]
    fresh = await svc.facts(period, NOW)
    assert (fresh.stale, fresh.read_at) == (False, NOW)
    store.cost = [cost(TODAY, 8.0)]
    store.error = store_down()
    midnight = h.day_start(TODAY + timedelta(days=1))
    for minutes in (15, 20):
        held = await svc.facts(period, midnight + timedelta(minutes=minutes))
        assert (held.stale, held.read_at, _usd(held, TODAY)) == (True, NOW, 3.0)
    store.error = None
    later = midnight + timedelta(minutes=21)
    whole = await svc.facts(period, later)
    assert (whole.stale, whole.read_at, _usd(whole, TODAY)) == (False, later, 8.0)


async def test_a_day_read_just_before_it_settled_is_read_again_once_it_has(
    store: HistoryReader,
) -> None:
    """The copy kept through a failure is minutes old, and still not taken as the settled day."""
    svc = h.HistoryCoreService()
    period = Period(first=TODAY, last=TODAY)
    settles = h.day_start(TODAY + timedelta(days=1)) + h.SETTLE
    store.cost = [cost(TODAY, 3.0)]
    await svc.facts(period, settles - timedelta(minutes=1))
    store.cost = [cost(TODAY, 8.0)]
    store.error = store_down()
    assert (await svc.facts(period, settles)).stale is True
    store.error = None
    whole = await svc.facts(period, settles + timedelta(minutes=1))
    assert (whole.stale, _usd(whole, TODAY)) == (False, 8.0)


@pytest.mark.parametrize("age", [timedelta(hours=3), h.HOURLY_TTL])
async def test_an_hour_grid_held_through_a_failure_is_marked(
    display: httpx.AsyncClient, store: HistoryReader, clock: Clock, age: timedelta
) -> None:
    """Only the hourly read fails (the heaviest: up to 90 days): its grid is an earlier read's."""
    store.answer(h.Q_HOURLY_COST, [{"_time": NOW - timedelta(hours=1), "_value": 3.0}])
    await display.get("/api/v1/usage/trends")

    def down(_: Mapping[str, object]) -> list[Row]:
        raise store_down()

    store.answer(h.Q_HOURLY_COST, down)
    clock.now = NOW + age
    data = (await display.get("/api/v1/usage/trends")).json()["data"]
    assert data["hour_week"] is not None and data["stale"] is True
    assert datetime.fromisoformat(data["read_at"]) == NOW


async def test_control_an_hour_grid_not_yet_due_is_not_stale(
    display: httpx.AsyncClient, store: HistoryReader, clock: Clock
) -> None:
    store.answer(h.Q_HOURLY_COST, [{"_time": NOW - timedelta(hours=1), "_value": 3.0}])
    await display.get("/api/v1/usage/trends")
    clock.now = NOW + h.HOURLY_TTL - timedelta(seconds=1)
    data = (await display.get("/api/v1/usage/trends")).json()["data"]
    assert data["stale"] is False
    assert datetime.fromisoformat(data["read_at"]) == clock.now


# --- an hour grid in a zone whose hours do not start on UTC's ------------------------------------


@pytest.mark.parametrize(
    "zone",
    [
        pytest.param("Europe/Berlin", id="control-whole-hour-zone"),
        pytest.param("Asia/Kolkata", id="half-hour-zone"),
        pytest.param("Asia/Kathmandu", id="quarter-hour-zone"),
    ],
)
async def test_the_hour_grid_is_in_the_display_zones_hours(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, zone: str
) -> None:
    monkeypatch.setattr(settings, "default_timezone", zone)
    day = date(2026, 12, 2)  # a Wednesday
    # Either side of 01:00 there, and a quarter past midnight.
    midnight = h.day_start(day)
    await insert(
        db,
        cost_point(midnight + timedelta(minutes=15), 2.0),
        cost_point(midnight + timedelta(minutes=59), 3.0),
        cost_point(midnight + timedelta(minutes=60), 4.0),
    )
    svc = h.HistoryCoreService()
    period = Period(first=day, last=day)
    assert _usd(await svc.facts(period, NOW), day) == 9.0
    grid = await svc.hourly(period, {}, NOW)
    assert [(c.weekday, c.hour, c.usd) for c in grid.cells] == [
        (2, 0, 5.0),
        (2, 1, 4.0),
    ]


# --- ten displays while the store does not answer ------------------------------------------------


async def _rounds_of_ten_callers(store: HistoryReader, *, down: bool) -> int:
    """How many times today is read when ten callers ask at once, a minute after it was held."""
    svc = h.HistoryCoreService()
    period = Period(first=TODAY, last=TODAY)
    store.cost = [cost(TODAY, 3.0)]
    await svc.facts(period, NOW)
    store.error = store_down() if down else None
    store.sent.clear()
    later = NOW + h.LIVE_TTL
    answers = await asyncio.gather(*(svc.facts(period, later) for _ in range(10)))
    assert all(a.stale is down and _usd(a, TODAY) == 3.0 for a in answers)
    return store.sent.count(h.Q_DAY_COST.name)


async def test_callers_waiting_on_a_failing_read_share_its_failure(
    store: HistoryReader,
) -> None:
    rounds = await _rounds_of_ten_callers(store, down=True)
    limit = settings.database.command_timeout
    assert rounds == 1, (
        f"{rounds} reads one after another under the one lock: with the store hanging, the"
        f" tenth caller waits up to {rounds} x {limit} s for figures already held"
    )


async def test_a_caller_after_the_failure_reads_again(store: HistoryReader) -> None:
    svc = h.HistoryCoreService()
    period = Period(first=TODAY, last=TODAY)
    store.cost = [cost(TODAY, 3.0)]
    await svc.facts(period, NOW)
    store.error = store_down()
    later = NOW + h.LIVE_TTL
    assert (await svc.facts(period, later)).stale is True
    store.error = None
    store.cost = [cost(TODAY, 4.0)]
    facts = await svc.facts(period, later)
    assert (facts.stale, _usd(facts, TODAY)) == (False, 4.0)


async def test_callers_waiting_for_days_not_held_share_the_failure(
    store: HistoryReader,
) -> None:
    svc = h.HistoryCoreService()
    period = Period(first=TODAY, last=TODAY)
    store.error = store_down()
    answers = await asyncio.gather(
        *(svc.facts(period, NOW) for _ in range(10)), return_exceptions=True
    )
    assert all(isinstance(a, h.HistoryUnavailableError) for a in answers)
    assert len({str(a) for a in answers}) == 1
    assert store.sent.count(h.Q_DAY_COST.name) == 1


async def test_callers_waiting_on_failing_request_counts_share_the_failure(
    store: HistoryReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = store.query

    async def slowly(read: str | StoreRead, params: Mapping[str, object]) -> list[Row]:
        await asyncio.sleep(0)  # the others reach the lock while this read is out
        return await whole(read, params)

    monkeypatch.setattr(store, "query", slowly)
    svc = bd.BreakdownsCoreService()
    period = Period(first=TODAY, last=TODAY)
    store.error = store_down()
    answers = await asyncio.gather(*(svc.requests(period, NOW) for _ in range(10)))
    assert answers == [None] * 10
    assert store.sent.count(bd.Q_REQUEST_DAYS.name) == 1
    # A call after the failure reads again.
    assert await svc.requests(period, NOW) is None
    assert store.sent.count(bd.Q_REQUEST_DAYS.name) == 2


async def test_control_callers_waiting_on_a_good_read_share_it(
    store: HistoryReader,
) -> None:
    assert await _rounds_of_ten_callers(store, down=False) == 1


# --- one old stretch that cannot be read ---------------------------------------------------------


async def _yesterday_with(store: HistoryReader, *, old_fails: bool) -> float | None:
    """Yesterday was held at $1 from a morning's view and ended at $9; the days of a month before
    are due again, and their read alone fails (a statement past its timeout) or does not."""
    first, last = date(2026, 12, 1), date(2027, 1, 10)
    yesterday = last - timedelta(days=1)
    svc = h.HistoryCoreService()
    period = Period(first=first, last=last)
    store.cost = [cost(yesterday, 1.0)]
    await svc.facts(period, h.day_start(yesterday) + timedelta(hours=10))
    store.cost = [cost(yesterday, 9.0)]
    good = store.rows[h.Q_DAY_COST]
    assert callable(good)

    def answer(p: Mapping[str, object]) -> list[Row]:
        if old_fails and p["start"] == h.day_start(first):
            raise store_down()
        return good(p)

    store.answer(h.Q_DAY_COST, answer)
    facts = None
    for minutes in (0, 10, 20):  # each view tries again
        at = h.day_start(last) + timedelta(hours=9, minutes=minutes)
        facts = await svc.facts(period, at)
    assert facts is not None and facts.stale is old_fails
    return _usd(facts, yesterday)


async def test_a_failing_old_stretch_does_not_keep_yesterday_half_read(
    store: HistoryReader,
) -> None:
    assert await _yesterday_with(store, old_fails=True) == 9.0


async def test_control_with_every_stretch_read_yesterday_is_whole(
    store: HistoryReader,
) -> None:
    assert await _yesterday_with(store, old_fails=False) == 9.0


# --- cancellation, clock changes, shutdown -------------------------------------------------------


async def test_a_cancelled_read_leaves_the_next_caller_its_figures(
    store: HistoryReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = h.HistoryCoreService()
    period = Period(first=date(2026, 12, 2), last=TODAY)
    store.cost = [cost(date(2026, 12, 2), 4.0), cost(TODAY, 1.0)]
    reading, never = asyncio.Event(), asyncio.Event()
    real = store.query

    async def hangs(*_: object) -> list[Row]:
        reading.set()
        await never.wait()
        return []

    monkeypatch.setattr(store, "query", hangs)
    first = asyncio.create_task(svc.facts(period, NOW))
    await reading.wait()
    second = asyncio.create_task(svc.facts(period, NOW))
    await asyncio.sleep(0)
    monkeypatch.setattr(store, "query", real)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    facts = await second
    assert (_usd(facts, date(2026, 12, 2)), _usd(facts, TODAY)) == (4.0, 1.0)


@pytest.mark.parametrize("day", [date(2027, 3, 14), date(2027, 11, 7)])
async def test_the_last_minute_of_a_clock_change_day_is_in_its_settled_sum(
    db: AsyncSession, day: date
) -> None:
    end = h.day_start(day + timedelta(days=1))
    assert (end - h.day_start(day)) != timedelta(days=1)  # 23 or 25 hours
    period = Period(first=day, last=day)
    svc = h.HistoryCoreService()
    await insert(db, cost_point(h.day_start(day), 1.0))
    assert _usd(await svc.facts(period, end + timedelta(minutes=5)), day) == 1.0
    await insert(db, cost_point(end - timedelta(seconds=1), 2.0), cost_point(end, 4.0))
    assert _usd(await svc.facts(period, end + h.SETTLE), day) == 3.0


async def test_the_first_day_loop_stops_while_it_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reading, ended = asyncio.Event(), asyncio.Event()

    class Hangs:
        async def query(self, *_: object) -> list[Row]:
            reading.set()
            try:
                await asyncio.Event().wait()
            finally:
                ended.set()
            return []

    monkeypatch.setattr(first_day, "store", Hangs())
    svc = first_day.FirstDayCoreService()
    svc.start()
    await reading.wait()
    await svc.close()
    assert ended.is_set()
