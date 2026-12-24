"""The Breakdowns page and the monthly report under hostile and edge inputs: tag values that
hold markup, a month segment that is not one, a signed-out caller, the real rollup across
daylight saving and on the first day with data, the current month's calendar and comparison,
days whose spend is unknown, and the request counts' cache bound."""

import re
from collections.abc import AsyncIterator, Iterator, Mapping
from datetime import UTC, date, datetime
from html import unescape
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import telemetry_crud, usage_crud
from app.crud.usage_crud import Row
from app.schemas.history_schema import Measures, Period
from app.services.core import breakdowns_core_service as bd
from app.services.core import history_core_service as history
from app.services.views import breakdowns_view_service as bd_view
from app.services.views import report_view_service as report_view
from app.services.views import trends_view_service as trends
from tests import test_breakdowns as tb
from tests.conftest import signed_in_client
from tests.test_history_core import HistoryReader, cost
from tests.test_trends import NOW, TODAY

NOV_20, NOV_26, DEC_1 = date(2026, 11, 20), date(2026, 11, 26), date(2026, 12, 1)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[HistoryReader]:
    """The same store as test_breakdowns' `seeded`: Nov 26 luxpm $100; Dec 1 luxpm $40, luxwx $2;
    Dec 3 (today) luxwx $10."""
    reader = HistoryReader()
    monkeypatch.setattr(history, "store", reader)
    monkeypatch.setattr(bd, "store", reader)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(bd, "breakdowns_core_service", bd.BreakdownsCoreService())
    for module in (trends, bd_view, report_view, bd):
        monkeypatch.setattr(module, "utc_now", lambda: NOW)
    reader.cost = [
        cost(NOV_26, 100.0, repo="luxpm", host=tb.HOST10, model=tb.OPUS),
        cost(DEC_1, 40.0, repo="luxpm", host=tb.HOST10, model=tb.OPUS),
        cost(DEC_1, 2.0, repo="luxwx", host=tb.HOST11, model=tb.HAIKU),
        cost(TODAY, 10.0, repo="luxwx", host=tb.HOST11, model=tb.OPUS),
    ]
    requests = [tb._requests(DEC_1, 7, tb.HOST10, "luxpm", tb.OPUS, "main")]
    reader.answer(bd.Q_REQUEST_DAYS, lambda p: tb._within(requests, p))
    yield reader


@pytest.fixture
async def web(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


# ---- 1. the first data day's requests are never read -------------------------------------------


async def test_requests_of_the_first_data_day_are_read_whole(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nov 20 (the day DATA_FLOOR falls in) has spend in the history from 20:38Z, but the request
    read starts at DATA_FLOOR while the rollup's Nov 20 row sits at Chicago midnight (06:00Z), so
    `day >= start` drops the whole day: Nov 20 always shows 0 requests."""
    after_floor = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)  # 16:00 in Chicago
    await telemetry_crud.insert_events(
        db, [tb._event("api_request", after_floor, "f1", source="repl_main_thread")]
    )
    reader = HistoryReader()
    monkeypatch.setattr(bd, "store", reader)
    service = bd.BreakdownsCoreService()
    await service.requests(Period(first=NOV_20, last=NOV_20), now=NOW)
    (params,) = reader.params_of(bd.Q_REQUEST_DAYS)
    start, stop = params["start"], params["stop"]
    assert isinstance(start, datetime) and isinstance(stop, datetime)
    # Control: the real rollup does hold the request, on Nov 20's Chicago midnight.
    held = await usage_crud.request_day_counts(db, tb._midnight(NOV_20), stop)
    assert [r["_value"] for r in held] == [1.0]
    # Break: the window the service reads it with finds nothing.
    read = await usage_crud.request_day_counts(db, start, stop)
    assert [r["_value"] for r in read] == [1.0]


async def test_request_days_across_spring_forward_on_the_real_rollup(
    db: AsyncSession,
) -> None:
    """Mar 14 2027 springs forward: 23:30 on Mar 13 (CST) and 23:30 on Mar 14 (CDT) each land on
    their own Chicago day."""
    await telemetry_crud.insert_events(
        db,
        [
            tb._event("api_request", datetime(2027, 3, 14, 5, 30, tzinfo=UTC), "d1"),
            tb._event("api_request", datetime(2027, 3, 15, 4, 30, tzinfo=UTC), "d2"),
        ],
    )
    rows = await usage_crud.request_day_counts(
        db, history.day_start(date(2027, 3, 13)), history.day_start(date(2027, 3, 16))
    )
    facts = bd.request_facts(rows)
    assert sorted((f.day, f.n) for f in facts) == [
        (date(2027, 3, 13), 1),
        (date(2027, 3, 14), 1),
    ]


# ---- 2. December's report says the data starts this month --------------------------------------


async def test_a_later_month_with_nothing_to_compare_names_where_the_data_starts(
    web: httpx.AsyncClient, fake: HistoryReader
) -> None:
    """The data starts Nov 20; on Dec 3 the report compares Dec 1-3 with Nov 1-3, which the data
    does not reach, and labels that "the data starts this month": false in December."""
    html = (await web.get("/report/2026-12")).text
    assert ">$52.00<" in html  # control: the page drew its figures
    assert "the data starts this month" not in html


async def test_november_report_rightly_says_the_data_starts_this_month(
    web: httpx.AsyncClient, fake: HistoryReader
) -> None:
    html = (await web.get("/report/2026-11")).text
    assert "the data starts this month" in html


# ---- 3. the current month's calendar draws the weeks before it -----------------------------------


def _cell_titles(html: str) -> list[str]:
    return re.findall(r"<title>([^<:]+):", html.split("busiest days")[1])


async def test_the_current_month_s_calendar_ends_today_after_a_year_of_weeks(
    web: httpx.AsyncClient, fake: HistoryReader
) -> None:
    """On Thu Dec 3 the month's calendar is Trends': 53 weeks ending with today's, from Mon Dec 1
    2025, its last day today, no day after it drawn."""
    titles = _cell_titles((await web.get("/report/2026-12")).text)
    assert titles[0] == "Mon Dec 1" and titles[-1] == "Thu Dec 3", (
        titles[:1],
        titles[-1:],
    )
    assert len(titles) == 52 * 7 + 4


async def test_a_past_month_s_calendar_ends_with_its_last_day(
    web: httpx.AsyncClient, fake: HistoryReader
) -> None:
    titles = _cell_titles((await web.get("/report/2026-11")).text)
    assert titles[0] == "Mon Dec 1" and titles[-1] == "Mon Nov 30"
    assert len(titles) == 52 * 7 + 1


# ---- 4. the current month on its 1st is compared with the day before -----------------------------


async def test_the_report_on_the_1st_compares_with_the_1st_of_the_month_before(
    fake: HistoryReader,
) -> None:
    """The current month is compared with the same days of the month before; on the 1st that is
    the 1st of the month before, but previous_period's single-day rule gives the day before."""
    jan_1 = datetime(2027, 1, 1, 20, tzinfo=UTC)
    r = await bd.breakdowns_core_service.report(date(2027, 1, 1), now=jan_1)
    assert r.period == Period(first=date(2027, 1, 1), last=date(2027, 1, 1))
    assert r.previous == Period(first=date(2026, 12, 1), last=date(2026, 12, 1))


async def test_report_on_the_second_compares_the_same_days(
    fake: HistoryReader,
) -> None:
    jan_2 = datetime(2027, 1, 2, 20, tzinfo=UTC)
    r = await bd.breakdowns_core_service.report(date(2027, 1, 1), now=jan_2)
    assert r.previous == Period(first=date(2026, 12, 1), last=date(2026, 12, 2))


# ---- 5. the busiest days drop a day whose spend is unknown ---------------------------------------


def test_busiest_lists_a_day_whose_spend_is_unknown_last() -> None:
    """busiest() promises an unknown spend last; `if m.usd` drops it instead."""
    days = {date(2026, 12, 1): Measures(usd=None), date(2026, 12, 2): Measures(usd=5.0)}
    assert bd.busiest(days) == [date(2026, 12, 2), date(2026, 12, 1)]


def test_busiest_orders_known_days() -> None:
    days = {date(2026, 12, 1): Measures(usd=1.0), date(2026, 12, 2): Measures(usd=5.0)}
    assert bd.busiest(days) == [date(2026, 12, 2), date(2026, 12, 1)]


# ---- controls: injection, drill-down round trip, the 422 page, the session gate -----------------

NASTY = '<script>alert(1)</script>"&x=1#frag'


async def test_a_hostile_repo_tag_is_escaped_and_drills_back_to_itself(
    web: httpx.AsyncClient, fake: HistoryReader
) -> None:
    fake.cost.append(cost(DEC_1, 7.0, repo=NASTY))
    for path, params in (("/breakdowns", {"range": "7d"}), ("/report/2026-12", {})):
        html = (await web.get(path, params=params)).text
        assert "<script>alert(1)" not in html, path
        assert "&lt;script&gt;" in html, path
    html = (await web.get("/breakdowns", params={"range": "7d"})).text
    hrefs = [unescape(h) for h in re.findall(r'href="([^"]*)"', html)]
    drills = [h for h in hrefs if "by=model" in h and "script" in h]
    assert drills
    assert parse_qs(urlsplit(drills[0]).query)["repo"] == [NASTY]


async def test_the_422_page_echoes_no_value(
    web: httpx.AsyncClient, fake: HistoryReader
) -> None:
    r = await web.get(
        "/breakdowns", params={"by": "<b>x</b>", "user": "someone@example.com"}
    )
    assert r.status_code == 422
    assert "someone@example.com" not in r.text and "<b>x</b>" not in r.text


async def test_a_month_segment_is_never_reflected(
    web: httpx.AsyncClient, fake: HistoryReader
) -> None:
    r = await web.get("/report/%3Cscript%3E")
    assert r.status_code == 404 and "<script>" not in r.text


async def test_signed_out_gets_no_page_nor_422(
    db: AsyncSession, fake: HistoryReader
) -> None:
    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as anonymous:
        for path in ("/breakdowns?by=bad", "/report/2026-13", "/report/2026-12"):
            r = await anonymous.get(path)
            assert r.status_code in (302, 303, 401), (path, r.status_code)
            assert "$" not in r.text and "holds a choice" not in r.text, path


async def test_requests_cache_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader = HistoryReader()

    def rows(_: Mapping[str, object]) -> list[Row]:
        return []

    reader.answer(bd.Q_REQUEST_DAYS, rows)
    monkeypatch.setattr(bd, "store", reader)
    service = bd.BreakdownsCoreService()
    for n in range(10):
        for m in range(n, 10):
            first, last = date(2026, 11, 20 + n), date(2026, 11, 20 + m)
            await service.requests(Period(first=first, last=last), NOW)
    assert len(reader.params_of(bd.Q_REQUEST_DAYS)) == 55
    assert len(service._held) == bd.REQUESTS_HELD
