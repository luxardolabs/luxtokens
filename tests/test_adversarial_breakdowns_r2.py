"""The monthly report under edge inputs: its comparison for every month length, its calendar's labels, and month segments that are not ASCII `YYYY-MM`."""

import re
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.history_schema import Period
from app.services.core import breakdowns_core_service as bd
from app.services.core import history_core_service as history
from app.services.views import breakdowns_view_service as bd_view
from app.services.views import report_view_service as report_view
from app.services.views import trends_view_service as trends
from app.services.views.chart_view_service import ChartViewService, Day
from tests import test_breakdowns as tb
from tests.conftest import signed_in_client
from tests.test_history_core import HistoryReader, cost
from tests.test_trends import NOW, TODAY

DEC_1 = date(2026, 12, 1)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[HistoryReader]:
    reader = HistoryReader()
    monkeypatch.setattr(history, "store", reader)
    monkeypatch.setattr(bd, "store", reader)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(bd, "breakdowns_core_service", bd.BreakdownsCoreService())
    for module in (trends, bd_view, report_view, bd):
        monkeypatch.setattr(module, "utc_now", lambda: NOW)
    reader.cost = [
        cost(DEC_1, 40.0, repo="luxpm", host=tb.HOST10, model=tb.OPUS),
        cost(TODAY, 10.0, repo="luxwx", host=tb.HOST11, model=tb.OPUS),
    ]
    reader.answer(bd.Q_REQUEST_DAYS, lambda p: [])
    yield reader


@pytest.fixture
async def web(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


# ---- 1. a whole 30-day month (or February) is compared with only part of the month before -------


@pytest.mark.parametrize(
    ("month", "before"),
    [
        (date(2027, 4, 1), Period(first=date(2027, 3, 1), last=date(2027, 3, 31))),
        (date(2027, 2, 1), Period(first=date(2027, 1, 1), last=date(2027, 1, 31))),
        (date(2028, 2, 1), Period(first=date(2028, 1, 1), last=date(2028, 1, 31))),
        (date(2027, 6, 1), Period(first=date(2027, 5, 1), last=date(2027, 5, 31))),
    ],
)
def test_a_whole_month_compares_with_the_whole_month_before(
    month: date, before: Period
) -> None:
    """report_previous promises "a whole month compares with the whole month before", but caps
    the previous month at the report's last day number: April (30 days) gets March 1-30."""
    whole = Period(first=month, last=bd.month_end(month))
    # The history's own rule (Trends, Breakdowns) gets it right for the same period.
    assert history.previous_period(whole) == before
    assert bd.report_previous(whole) == before


@pytest.mark.parametrize(
    ("month", "before"),
    [
        (date(2027, 3, 1), Period(first=date(2027, 2, 1), last=date(2027, 2, 28))),
        (date(2027, 1, 1), Period(first=date(2026, 12, 1), last=date(2026, 12, 31))),
        (date(2027, 5, 1), Period(first=date(2027, 4, 1), last=date(2027, 4, 30))),
    ],
)
def test_a_month_after_a_shorter_or_equal_month(month: date, before: Period) -> None:
    whole = Period(first=month, last=bd.month_end(month))
    assert bd.report_previous(whole) == before


async def test_april_s_report_counts_march_31_in_the_month_before(
    fake: HistoryReader,
) -> None:
    """End to end: March 2027 spends $31 on the 31st and $1 on the 1st; April's report (read in
    May) says the month before spent $1."""
    fake.cost = [
        cost(date(2027, 3, 1), 1.0, repo="luxpm"),
        cost(date(2027, 3, 31), 31.0, repo="luxpm"),
        cost(date(2027, 4, 10), 5.0, repo="luxpm"),
    ]
    may_5 = datetime(2027, 5, 5, 18, tzinfo=UTC)
    r = await bd.breakdowns_core_service.report(date(2027, 4, 1), now=may_5)
    assert r.totals.usd == 5.0  # control: April's own figure
    assert r.previous_totals is not None
    assert r.previous_totals.usd == 32.0


# ---- 2. the month calendar labels two months at the same column ---------------------------------


def _month_days(first: date, last: date) -> list[Day]:
    return [
        Day(day=first + timedelta(days=n), value=1.0, title="", url="")
        for n in range((last - first).days + 1)
    ]


@pytest.mark.parametrize(
    "first",
    [date(2026, 12, 1), date(2026, 11, 1), date(2027, 3, 1), date(2027, 4, 1)],
)
def test_a_month_calendar_labels_each_column_once(first: date) -> None:
    """A month's calendar is Trends' year of weeks ending with the month's; no column carries two
    month names, and the month's own name is drawn."""
    last = bd.month_end(first)
    heat = ChartViewService.calendar(_month_days(first, last), "usd")
    texts = [label.text for label in heat.col_labels]
    xs = [label.x for label in heat.col_labels]
    assert len(set(xs)) == len(xs), list(zip(texts, xs, strict=True))
    assert first.strftime("%b") in texts, texts


async def test_the_december_report_s_calendar_labels_each_column_once(
    web: httpx.AsyncClient, fake: HistoryReader
) -> None:
    html = (await web.get("/report/2026-12")).text
    assert ">$50.00<" in html  # control: the page drew its figures
    calendar_svg = html.split("busiest days")[1].split("</svg>")[0]
    # The month names: the labels on the row above the cells (the weekdays share one x).
    xs = re.findall(r'class="heat-label" x="([\d.]+)" y="10(?:\.0)?"', calendar_svg)
    assert len(xs) >= 12, xs
    assert ">Dec<" in calendar_svg
    assert len(xs) == len(set(xs)), xs


# ---- 3. a month segment that is not ASCII YYYY-MM is answered --------------------------------


@pytest.mark.parametrize(
    "segment",
    [
        "%EF%BC%92%EF%BC%90%EF%BC%92%EF%BC%96-%EF%BC%91%EF%BC%92",  # fullwidth 2026-12
        "2026-12%0A",  # a trailing newline
    ],
)
async def test_a_month_not_written_yyyy_mm_is_404(
    web: httpx.AsyncClient, fake: HistoryReader, segment: str
) -> None:
    """parse_month's `\\d` matches any Unicode digit and its `$` matches before a final newline,
    so these malformed months answer December's report instead of 404."""
    r = await web.get(f"/report/{segment}")
    assert r.status_code == 404, (segment, r.status_code)


async def test_the_canonical_month_answers_and_a_bad_one_does_not(
    web: httpx.AsyncClient, fake: HistoryReader
) -> None:
    assert (await web.get("/report/2026-12")).status_code == 200
    assert (await web.get("/report/2026-1x")).status_code == 404
