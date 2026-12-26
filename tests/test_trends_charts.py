"""The Trends page's charts and comparisons: bars grouped by week or month and stacked by
model, repo or host, the 7-day average, this week and this month against the same days before,
the calendar and the hour-of-the-week heatmaps, and the hourly read behind the last."""

import re
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime, timedelta
from html import unescape

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.enum_model import RangePreset, TrendGroup
from app.schemas.history_schema import DayPoint, HistoryChoice, Measures, Period
from app.services.core import history_core_service as history
from app.services.core import trends_core_service as trends_core
from app.services.views import trends_view_service as trends
from app.services.views.chart_view_service import ChartViewService, Day, levels
from tests.conftest import FakeReader, signed_in_client, store_down
from tests.test_history_core import HistoryReader, cost

NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)  # Thursday, 14:00 in Chicago
TODAY = date(2026, 12, 3)


# --- the hourly read (its SQL: test_history_store_reads) ------------------------------------


@pytest.fixture
def hours(monkeypatch: pytest.MonkeyPatch) -> Iterator[HistoryReader]:
    fake = HistoryReader()
    monkeypatch.setattr(history, "store", fake)
    yield fake


async def test_hours_are_held_for_a_while_and_read_at_most_90_days(
    hours: HistoryReader,
) -> None:
    svc = history.HistoryCoreService()
    year = Period(first=date(2026, 1, 1), last=date(2027, 6, 30))
    later = datetime(2027, 6, 30, 20, tzinfo=UTC)
    grid = await svc.hourly(year, {}, later)
    assert grid.clipped and (grid.period.first, grid.period.last) == (
        date(2027, 4, 2),
        date(2027, 6, 30),
    )
    await svc.hourly(year, {}, later + timedelta(minutes=4))
    assert len(hours.sent) == 1
    held = await svc.hourly(year, {}, later + history.HOURLY_TTL)
    assert len(hours.sent) == 2
    hours.error = store_down()
    # The store down: the held grid, however old, and a read was tried.
    stale = await svc.hourly(year, {}, later + 2 * history.HOURLY_TTL)
    assert stale == held and len(hours.sent) == 3
    # Nothing held: unavailable.
    with pytest.raises(history.HistoryUnavailableError):
        await history.HistoryCoreService().hourly(
            year, {}, later + 2 * history.HOURLY_TTL
        )


# --- averages, grouping, stacking -------------------------------------------------------------


def _point(day: date, usd: float | None, has_data: bool = True) -> DayPoint:
    return DayPoint(day=day, measures=Measures(usd=usd), has_data=has_data)


def test_the_average_needs_seven_known_days_behind_it() -> None:
    days = [date(2026, 11, 20) + timedelta(days=n) for n in range(10)]
    points = [_point(d, 7.0 * (n + 1)) for n, d in enumerate(days)]
    values = [{"a": p.measures.usd} for p in points]
    average = trends.moving_average(points, values)
    assert average[:6] == [None] * 6
    assert average[6] == pytest.approx(sum(7.0 * k for k in range(1, 8)) / 7)
    assert average[9] == pytest.approx(sum(7.0 * k for k in range(4, 11)) / 7)
    values[8] = {"a": None}
    assert trends.moving_average(points, values)[8:] == [None, None]
    before = [_point(date(2026, 11, 19), None, has_data=False), *points]
    average = trends.moving_average(before, [{"a": None}, *[{"a": 1.0}] * 10])
    assert average[6] is None and average[7] == 1.0


def test_days_group_into_weeks_from_monday_and_calendar_months() -> None:
    days = [
        date(2026, 11, 28) + timedelta(days=n) for n in range(6)
    ]  # Sat Nov 28 .. Thu Dec 3
    points = [_point(d, 1.0) for d in days]
    values = [{"a": 1.0, "b": 2.0} for _ in days]
    weeks = trends.bar_columns(points, values, TrendGroup.WEEK, TODAY)
    assert [(c.label, c.title, c.values["a"], c.partial) for c in weeks] == [
        ("Nov 23", "week of Nov 23", 2.0, True),  # the days start on its Saturday
        ("Nov 30", "week of Nov 30", 4.0, True),
    ]
    months = trends.bar_columns(points, values, TrendGroup.MONTH, TODAY)
    assert [(c.label, c.title, c.values["b"]) for c in months] == [
        ("Nov", "November 2026", 6.0),
        ("Dec", "December 2026", 6.0),
    ]


# --- heatmaps ---------------------------------------------------------------------------------


def test_levels_split_the_values_above_zero_into_quarters() -> None:
    assert levels([]) == [] and levels([0.0, 0.0]) == []
    assert levels([1, 2, 3, 4, 5, 6, 7, 8]) == [1, 3, 5, 7]


def test_the_calendar_has_a_column_per_week_and_a_row_per_weekday() -> None:
    days = [
        Day(date(2026, 11, 19), None, "Thu Nov 19", "", has_data=False),
        Day(date(2026, 11, 20), 4.0, "Fri Nov 20", "/d/20"),
        Day(date(2026, 11, 23), 1.0, "Mon Nov 23", "/d/23"),
        Day(date(2026, 11, 24), 0.0, "Tue Nov 24", "/d/24"),
    ]
    heat = ChartViewService.calendar(days, "usd")
    by_label = {c.label: c for c in heat.cells}
    # Thursday and Friday sit in the first column, Monday tops the second.
    assert (
        by_label["Thu Nov 19"].x == by_label["Fri Nov 20"].x < by_label["Mon Nov 23"].x
    )
    assert (
        by_label["Mon Nov 23"].y < by_label["Tue Nov 24"].y < by_label["Thu Nov 19"].y
    )
    assert by_label["Thu Nov 19"].level == -1 and by_label["Thu Nov 19"].url == ""
    assert by_label["Tue Nov 24"].level == 0 and by_label["Mon Nov 23"].level == 2
    assert by_label["Fri Nov 20"].level == 4 and by_label["Fri Nov 20"].url == "/d/20"
    assert heat.col_labels[-1].text == "Nov"


def test_the_calendar_spans_a_year_of_weeks_whatever_the_range() -> None:
    # Four days still draw 53 week columns ending with their week; the weeks before are blank.
    days = [Day(date(2026, 12, d), 1.0, f"Dec {d}", f"/d/{d}") for d in (1, 2, 3, 4)]
    heat = ChartViewService.calendar(days, "usd")
    columns = sorted({c.x for c in heat.cells})
    assert len(columns) == 53 and heat.full
    first = min(heat.cells, key=lambda c: (c.x, c.y))
    assert first.label == "Mon Dec 1" and first.level == -1 and first.url == ""
    assert [c.label for c in heat.cells if c.x == columns[-1]] == [
        "Mon Nov 30",
        "Dec 1",
        "Dec 2",
        "Dec 3",
        "Dec 4",
    ]
    assert heat.col_labels[0].text == "Dec" and heat.col_labels[-1].text == "Dec"


def test_the_hour_grid_has_every_hour_of_the_week() -> None:
    heat = ChartViewService.hour_grid({(0, 9): 5.0, (6, 23): 1.0}, "usd")
    assert len(heat.cells) == 7 * 24
    cells = {c.label: c for c in heat.cells}
    assert cells["Mon 09:00"].level == 4 and cells["Sun 23:00"].level == 2
    assert cells["Wed 12:00"].level == 0 and cells["Wed 12:00"].value == 0.0
    assert not heat.empty and ChartViewService.hour_grid({}, "usd").empty


def test_the_hour_grid_is_a_full_width_banner() -> None:
    # Its cells are twice as wide as tall, and it fills the page's width whatever the range.
    heat = ChartViewService.hour_grid({(0, 9): 5.0}, "usd")
    cell = heat.cells[0]
    assert heat.full and cell.width == 2 * cell.size
    assert heat.width >= 3 * heat.height


# --- the page ---------------------------------------------------------------------------------


@pytest.fixture
def seeded(
    monkeypatch: pytest.MonkeyPatch, reader: FakeReader
) -> Iterator[HistoryReader]:
    fake = HistoryReader()
    monkeypatch.setattr(history, "store", fake)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(trends, "utc_now", lambda: NOW)
    for day, usd, repo in (
        (date(2026, 11, 24), 30.0, "luxpm"),  # last week's Tuesday
        (date(2026, 12, 1), 10.0, "luxpm"),  # this week's Tuesday
        (date(2026, 12, 1), 5.0, "luxwx"),
        (date(2026, 12, 2), 5.0, "luxwx"),
    ):
        fake.cost.append(cost(day, usd, repo=repo, model="claude-opus-5-5"))
    fake.answer(
        history.Q_HOURLY_COST,
        [{"_time": datetime(2026, 12, 1, 15, tzinfo=UTC), "_value": 10.0}],
    )
    yield fake


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


async def test_this_week_against_last_week_and_this_month_so_far(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/trends")).text
    # Mon Nov 30 - Thu Dec 3 (20) against Mon Nov 23 - Thu Nov 26 (30).
    assert "Nov 30 – Dec 3 · 4 days vs Nov 23 – Nov 26 · 4 days" in html
    assert (
        'data-unit="usd">$20.00</strong> <span class="card-change good">▼ 33%</span>'
        in html
    )
    # Nov 1 - 3 is before the data starts: nothing to compare Dec 1 - 3 with, and why.
    assert (
        "Dec 1 – Dec 3 · 3 days · nothing to compare: the data starts Nov 20, 2026"
        in html
    )


@pytest.mark.parametrize(
    ("last", "before"),
    [
        (date(2027, 3, 30), (date(2027, 2, 1), date(2027, 2, 28))),
        (date(2027, 3, 1), (date(2027, 2, 1), date(2027, 2, 1))),
        (date(2027, 2, 27), (date(2027, 1, 1), date(2027, 1, 27))),
        # The month's last day: the whole month before.
        (date(2027, 2, 28), (date(2027, 1, 1), date(2027, 1, 31))),
    ],
)
def test_a_month_so_far_compares_with_the_month_before(
    last: date, before: tuple[date, date]
) -> None:
    got = trends_core.earlier_month(Period(first=last.replace(day=1), last=last))
    assert (got.first, got.last) == before


@pytest.mark.parametrize(
    ("choice", "today", "before"),
    [
        (
            HistoryChoice(range=RangePreset.D7),
            date(2027, 3, 7),
            (date(2027, 2, 22), date(2027, 2, 28)),
        ),
        # A custom range with no day is the default range, 30 days.
        (
            HistoryChoice(range=RangePreset.CUSTOM),
            date(2027, 3, 30),
            (date(2027, 1, 30), date(2027, 2, 28)),
        ),
        (
            HistoryChoice(RangePreset.CUSTOM, date(2027, 3, 1), date(2027, 3, 7)),
            date(2027, 3, 20),
            (date(2027, 2, 1), date(2027, 2, 7)),
        ),
        (
            HistoryChoice(range=RangePreset.LAST_MONTH),
            date(2027, 3, 7),
            (date(2027, 1, 1), date(2027, 1, 31)),
        ),
    ],
    ids=["7d", "custom-blank", "custom-month-start", "last-month"],
)
def test_a_range_compares_by_what_was_asked_for(
    choice: HistoryChoice, today: date, before: tuple[date, date]
) -> None:
    got = trends_core.earlier_period(choice, trends_core.resolve(choice, today))
    assert (got.first, got.last) == before


def test_the_pulse_reads_from_the_month_before() -> None:
    assert trends.pulse_span(date(2026, 12, 3)) == Period(
        first=date(2026, 11, 1), last=date(2026, 12, 3)
    )
    # Early in a month, last week's days are in the span too.
    assert trends.pulse_span(date(2026, 12, 1)).first == date(2026, 11, 1)
    assert trends.pulse_span(date(2026, 3, 2)).first == date(2026, 2, 1)
    assert trends.pulse_span(date(2026, 3, 8)).first == date(2026, 2, 1)


async def test_bars_stack_by_repo_and_group_by_week(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/trends", params={"range": "all", "stack": "repo"})).text
    assert (
        '<span class="key m-1">luxpm</span><span class="key m-2">luxwx</span>' in html
    )
    assert "Tue Dec 1 · luxwx: $5.00" in html and "Tue Dec 1 · luxpm: $10.00" in html
    html = (await client.get("/trends", params={"range": "all", "group": "week"})).text
    assert "<title>week of Nov 30: $20.00</title>" in html
    assert 'class="avg"' not in html  # the average is drawn on daily bars only
    hrefs = [unescape(h) for h in re.findall(r'href="([^"]*)"', html)]
    assert "/trends?range=all&group=week&stack=host" in hrefs
    assert "/trends?range=all" in hrefs  # back to daily bars


async def test_the_heatmaps_render_and_a_day_opens_alone(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/trends", params={"range": "all"})).text
    hrefs = [unescape(h) for h in re.findall(r'href="([^"]*)"', html)]
    assert "/trends?range=custom&from=2026-12-01&to=2026-12-01" in hrefs
    assert '<rect class="cell l4 s2"' in html and '--t: 100.0%"' in html
    assert "<title>Tue 9 AM (09:00): $10.00</title>" in html
    assert "Spend by hour of the week, Chicago time." in html
    # Each heatmap has a row of its own and spans it.
    assert "heat-pair" not in html
    assert html.count('<figure class="heatmap full') == 2
    assert html.count('<figure class="heatmap full calendar">') == 1


async def test_a_failed_hourly_read_leaves_the_rest_of_the_page(
    client: httpx.AsyncClient, seeded: HistoryReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down(*_args: object, **_kwargs: object) -> None:
        raise history.HistoryUnavailableError("TimeoutError")

    monkeypatch.setattr(history.history_core_service, "hourly", down)
    r = await client.get("/trends")
    assert r.status_code == 200
    assert "The hours could not be read from the usage database just now." in r.text
    assert "this week" in r.text


async def test_unknown_group_or_stack_is_refused(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    assert (await client.get("/trends", params={"group": "year"})).status_code == 422
    assert (await client.get("/trends", params={"stack": "session"})).status_code == 422


def test_squares_shade_continuously_by_rank() -> None:
    from app.services.views.chart_view_service import positions

    assert (
        positions([]) == {}
        and positions([0.0]) == {}
        and positions([5.0]) == {5.0: 1.0}
    )
    places = positions([1.0, 2.0, 2.0, 100.0, 0.0])
    # Ranks, not sizes: 100 is the top, the tied 2s share the middle, 1 is the bottom.
    assert places == {1.0: 0.0, 2.0: 0.5, 100.0: 1.0}
    heat = ChartViewService.hour_grid(
        {(0, h): float(h + 1) for h in range(7)} | {(1, 0): 0.0}, "usd"
    )
    cells = {c.label: c for c in heat.cells}
    shades = [
        (cells[f"Mon {h:02d}:00"].stop, cells[f"Mon {h:02d}:00"].t) for h in range(7)
    ]
    # Seven ranks spread evenly over the three segments, from the bottom to the top.
    assert shades == [
        (0, 0.0),
        (0, 50.0),
        (1, 0.0),
        (1, 50.0),
        (2, 0.0),
        (2, 50.0),
        (2, 100.0),
    ]
    assert cells["Tue 00:00"].level == 0


async def test_the_hour_map_names_the_servers_own_time_zone(
    client: httpx.AsyncClient,
    seeded: HistoryReader,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "default_timezone", "America/New_York")
    html = (await client.get("/trends", params={"range": "all"})).text
    assert "Spend by hour of the week, New York time." in html
