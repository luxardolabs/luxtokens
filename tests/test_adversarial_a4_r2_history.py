"""The history pages around their edges: a crowded day's fold against the hour map and against a repo
named "(none)", the report's links on the first of a month, a view of held days beside another
view's read, and the spend and requests of a machine whose clock runs fast."""

import asyncio
import re
import threading
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, date, datetime, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.usage_crud import Row
from app.models.enum_model import HistoryDimension, RangePreset
from app.schemas.history_schema import DayFact, HistoryChoice, Period
from app.services.core import breakdowns_core_service as bd
from app.services.core import history_core_service as history
from app.services.core import usage_trends_core_service as api_trends
from app.services.core.usage_store_core_service import StoreRead
from app.services.views import breakdowns_view_service as bd_view
from app.services.views import report_view_service as report_view
from app.services.views import trends_view_service as trends
from tests.conftest import signed_in_client
from tests.store_rows import cost, event, insert

ZONE = ZoneInfo("America/Chicago")
OPUS = "claude-opus-5-5"
HAIKU = "claude-haiku-4-5"
REPO = HistoryDimension.REPO
MODEL = HistoryDimension.MODEL
CROWDED = date(2026, 12, 19)
TODAY = date(2026, 12, 20)
# How long a test waits for what must not wait: a hang, not a slow machine.
HANG_S = 30.0


def chicago(year: int, month: int, day: int, hour: int = 12) -> datetime:
    return datetime(year, month, day, hour, tzinfo=ZONE).astimezone(UTC)


def _day(day: date) -> Period:
    return Period(first=day, last=day)


class Clock:
    def __init__(self) -> None:
        self.now = chicago(2026, 12, 20, 14)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    held = Clock()
    for module in (trends, bd_view, report_view, bd):
        monkeypatch.setattr(module, "utc_now", lambda: held.now)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(bd, "breakdowns_core_service", bd.BreakdownsCoreService())
    return held


@pytest_asyncio.fixture
async def client(db: AsyncSession, clock: Clock) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


async def _get(client: httpx.AsyncClient, path: str, **params: str) -> str:
    r = await client.get(path, params=params or None)
    assert r.status_code == 200, r.text[:300]
    return r.text


def _compare(html: str) -> str:
    found = re.search(r'<p class="compare">(.*?)</p>', html, re.S)
    assert found
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", found.group(1))).split())


async def _crowd(db: AsyncSession, at: datetime, names: int) -> None:
    """A cent of spend per name, each its own repo."""
    await db.execute(
        text(
            """
            INSERT INTO claude_metric
                (time, name, value, repository, model, attributes, series_key)
            SELECT CAST(:at AS timestamptz), 'claude_code.cost.usage', 0.01, 'r' || n,
                   'claude-opus-5-5', '{}', md5('crowd-' || n)
            FROM generate_series(1, :names) n
            """
        ),
        {"at": at, "names": names},
    )


# ── The hour map under a filter that a crowded day counts in "(all others)" ─────────────────


@pytest.mark.parametrize(
    ("chosen", "span", "shown"),
    [
        ("kept", "week", True),
        ("rest", "week", False),
        ("folded", "week", False),
        ("folded with a model of its own", "week", True),
        ("folded", "today", True),
    ],
)
async def test_the_hours_add_up_to_the_total_or_say_they_cannot(
    client: httpx.AsyncClient,
    db: AsyncSession,
    clock: Clock,
    chosen: str,
    span: str,
    shown: bool,
) -> None:
    """The hours are read by the points' own names: a filter on "(all others)", or on a name a
    crowded day of the range does not keep, would show other hours than the spend beside it."""
    at = chicago(2026, 12, 19)
    await insert(db, cost(at, 50.0, repo="luxpm", model=OPUS))
    await _crowd(db, at, 6_000)
    facts = await history.history_core_service.facts(_day(CROWDED), clock.now)
    kept = facts.names[CROWDED][0]
    folded = next(name for n in range(1, 6_001) if (name := f"r{n}") not in kept)
    await insert(
        db,
        cost(chicago(2026, 12, 20, 9), 3.0, repo=folded, model=HAIKU),
        cost(chicago(2026, 12, 20, 9), 2.0, repo="luxpm", model=OPUS),
    )
    filters: Mapping[HistoryDimension, tuple[str, ...]] = {
        "kept": {REPO: ("luxpm",)},
        "rest": {REPO: (history.REST_LABEL,)},
        "folded": {REPO: (folded,)},
        "folded with a model of its own": {REPO: (folded,), MODEL: (HAIKU,)},
    }[chosen]
    choice = (
        HistoryChoice(range=RangePreset.D7, filters=filters)
        if span == "week"
        else HistoryChoice(
            range=RangePreset.CUSTOM, first=TODAY, last=TODAY, filters=filters
        )
    )
    answer = await api_trends.UsageTrendsCoreService.trends(choice, clock.now)
    html = await _get(client, f"/trends?{urlencode(trends.query(choice))}")
    spent = answer.cards.spend.value
    assert spent
    if shown:
        assert answer.hour_week is not None and answer.hour_week_note == ""
        hours = sum(v or 0.0 for day in answer.hour_week.values for v in day)
        assert hours == pytest.approx(spent, abs=0.01)
        assert "Spend by hour of the week, Chicago time." in html
        assert history.HOURS_FOLDED not in html
    else:
        assert answer.hour_week is None
        assert answer.hour_week_note == history.HOURS_FOLDED
        assert history.HOURS_FOLDED in html
        assert "Spend by hour of the week" not in html


async def test_hours_that_could_not_be_read_say_so_in_the_trends_read(
    db: AsyncSession, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await insert(db, cost(chicago(2026, 12, 19), 5.0, repo="luxpm", model=OPUS))
    query = history.store.query

    async def no_hours(read: StoreRead, params: Mapping[str, object]) -> object:
        if read is history.Q_HOURLY_COST:
            raise TimeoutError
        return await query(read, params)

    monkeypatch.setattr(history.store, "query", no_hours)
    choice = HistoryChoice(range=RangePreset.D7)
    answer = await api_trends.UsageTrendsCoreService.trends(choice, clock.now)
    assert answer.cards.spend.value == 5.0
    assert answer.hour_week is None
    assert answer.hour_week_note == history.HOURS_UNREAD


# ── A tag that is literally "(none)" on a crowded day ───────────────────────────────────────


@pytest.mark.parametrize("names", [100, 6_000], ids=["control", "crowded"])
async def test_a_repo_named_none_keeps_its_row_on_a_crowded_day(
    db: AsyncSession, clock: Clock, names: int
) -> None:
    """A crowded day always keeps "(none)", a tag that holds that text included. The requests of
    the day are few, so they are not folded: a name's spend and requests are in one row."""
    at = chicago(2026, 12, 19)
    await insert(
        db,
        cost(at, 50.0, repo="(none)", model=OPUS),
        event("api_request", at, {}, repo="(none)"),
    )
    await _crowd(db, at, names)
    day = _day(CROWDED)
    facts, counts = bd.same_names(
        await history.history_core_service.facts(day, clock.now),
        await bd.breakdowns_core_service.requests(day, clock.now),
    )
    assert counts is not None
    rows = {r.value: r for r in bd.rows(facts, day, day, {}, REPO, None, counts.facts)}
    mine = rows["(none)"]
    assert (mine.measures.usd, mine.requests) == (50.0, 1)


# ── The report against the page its own link opens ──────────────────────────────────────────


@pytest.mark.parametrize("day", [1, 2, 30], ids=["the-1st", "the-2nd", "the-last"])
@pytest.mark.parametrize("page", ["trends", "breakdowns"])
async def test_the_reports_link_compares_as_the_report_does(
    client: httpx.AsyncClient, clock: Clock, page: str, day: int
) -> None:
    clock.now = chicago(2027, 4, day, 14)
    report = unescape(await _get(client, "/report/2027-04"))
    link = f"/{page}?range=mtd"
    if day > 1:
        link = f"/{page}?range=custom&from=2027-04-01&to=2027-04-{day:02}"
    assert f'href="{link}"' in report
    html = await _get(client, link)
    said = _compare(report).split(" ·")[0]
    assert said.startswith("vs Mar 1")
    assert _compare(html).split(" ·")[0] == said


@pytest.mark.parametrize("page", ["trends", "breakdowns"])
async def test_an_earlier_months_report_links_its_own_days(
    client: httpx.AsyncClient, clock: Clock, page: str
) -> None:
    clock.now = chicago(2027, 4, 1, 14)
    report = unescape(await _get(client, "/report/2027-03"))
    link = f"/{page}?range=custom&from=2027-03-01&to=2027-03-31"
    assert f'href="{link}"' in report
    said = _compare(report).split(" ·")[0]
    assert said.startswith("vs Feb 1")
    assert _compare(await _get(client, link)).split(" ·")[0] == said


# ── A view beside another view's read ───────────────────────────────────────────────────────


class Gate:
    """The store's reads, each held until `open` is set."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.reading = asyncio.Event()
        self.open = asyncio.Event()
        self._query = history.store.query
        monkeypatch.setattr(history.store, "query", self._wait)

    async def _wait(self, read: StoreRead, params: Mapping[str, object]) -> object:
        self.reading.set()
        await self.open.wait()
        return await self._query(read, params)


async def test_a_view_of_held_days_does_not_wait_for_another_views_read(
    db: AsyncSession, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    await insert(
        db,
        cost(chicago(2026, 12, 19), 7.0, repo="luxpm", model=OPUS),
        cost(chicago(2026, 12, 20), 5.0, repo="luxpm", model=OPUS),
    )
    service = history.history_core_service
    await service.facts(_day(TODAY), clock.now)
    gate = Gate(monkeypatch)
    other = asyncio.create_task(service.facts(_day(CROWDED), clock.now))
    await gate.reading.wait()
    async with asyncio.timeout(HANG_S):
        held = await service.facts(_day(TODAY), clock.now)
    assert not other.done()
    assert history.totals(held, _day(TODAY), {}).usd == 5.0
    assert not held.stale
    gate.open.set()
    assert history.totals(await other, _day(CROWDED), {}).usd == 7.0


async def test_a_view_during_a_read_of_its_own_days_gets_them_whole(
    db: AsyncSession, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While a read replaces days not yet due for another call, that call gets the earlier
    figures, all of one version; the next one after the read gets the new figures."""
    span = Period(first=CROWDED, last=TODAY)
    await insert(
        db,
        cost(chicago(2026, 12, 19), 7.0, repo="luxpm", model=OPUS),
        cost(chicago(2026, 12, 20), 5.0, repo="luxpm", model=OPUS),
    )
    service = history.history_core_service
    before = await service.facts(span, clock.now)
    await insert(
        db,
        cost(chicago(2026, 12, 19), 10.0, repo="luxpm", model=OPUS),
        cost(chicago(2026, 12, 20), 10.0, repo="luxpm", model=OPUS),
    )
    gate = Gate(monkeypatch)
    later = clock.now + history.RECENT_TTL
    replacing = asyncio.create_task(service.facts(span, later))
    await gate.reading.wait()
    async with asyncio.timeout(HANG_S):
        during = await service.facts(span, clock.now + timedelta(seconds=30))
    assert (during.version, during.days) == (before.version, before.days)
    gate.open.set()
    after = await replacing
    assert history.totals(after, span, {}).usd == 32.0
    again = await service.facts(span, later)
    assert again.version == after.version != before.version
    assert again.days == after.days


async def test_a_reads_rows_are_added_up_off_the_event_loop(
    db: AsyncSession, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two weeks of full days take seconds to add up, meanwhile the app answers."""
    await insert(db, cost(chicago(2026, 12, 19), 7.0, repo="luxpm", model=OPUS))
    ran_on = []
    whole = history.fold

    def fold(
        cost_rows: list[Row],
        tokens: list[Row],
        activity: list[Row],
    ) -> dict[date, list[DayFact]]:
        ran_on.append(threading.get_ident())
        return whole(cost_rows, tokens, activity)

    monkeypatch.setattr(history, "fold", fold)
    facts = await history.history_core_service.facts(_day(CROWDED), clock.now)
    assert history.totals(facts, _day(CROWDED), {}).usd == 7.0
    assert ran_on and threading.get_ident() not in ran_on


# ── A clock that runs fast: spend and requests of one minute ────────────────────────────────


def _spend_and_requests(html: str) -> tuple[str, str]:
    """The one row of the Breakdowns table: its spend and its requests."""
    table = html.split('class="rows breakdown-rows"')[1].split("</ul>")[0]
    (row,) = table.split('<li class="row">')[1:]
    cells = re.findall(r'<span class="num[^"]*">([^<]*)</span>', row)
    return cells[0], cells[8]


async def test_a_fast_clocks_requests_come_first_and_its_spend_in_its_time(
    client: httpx.AsyncClient, db: AsyncSession, clock: Clock
) -> None:
    """figures.md: requests are counted by whole day, spend up to the moment of the read."""
    at = clock.now + timedelta(minutes=10)
    await insert(
        db,
        cost(at, 5.0, repo="luxpm", model=OPUS),
        event("api_request", at, {}, repo="luxpm"),
    )
    html = await _get(client, "/breakdowns", range="7d")
    assert _spend_and_requests(html) == ("$0.00", "1")
    clock.now = at + timedelta(minutes=1)
    html = await _get(client, "/breakdowns", range="7d")
    assert _spend_and_requests(html) == ("$5.00", "1")


# ── The guide's words for the cards ─────────────────────────────────────────────────────────


async def test_the_guide_says_what_this_month_is_compared_with(
    client: httpx.AsyncClient, clock: Clock
) -> None:
    clock.now = chicago(2027, 3, 10, 14)
    said = _compare(await _get(client, "/trends", range="mtd"))
    assert said.startswith("vs Feb 1 – Feb 10")
    guide = (Path(__file__).parents[1] / "docs/user-guide/trends.md").read_text()
    assert "**This month** compares with the same days of last month" in guide
