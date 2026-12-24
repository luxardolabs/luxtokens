"""The calendar's month labels on Trends' 53-week calendar, for every last day over a year and a
week and several range lengths: one label per column, every drawn 1st named, and nothing moved that
the earlier labelling drew alone; and the month report's comparison and month segment."""

import calendar
from datetime import date, timedelta

import pytest

from app.services.core import breakdowns_core_service as bd
from app.services.views.chart_view_service import (
    CALENDAR_WEEKS,
    CELL,
    GAP,
    LABEL_LEFT,
    ChartViewService,
    Day,
)

STEP = CELL + GAP


def _days(first: date, last: date) -> list[Day]:
    return [
        Day(day=first + timedelta(days=n), value=1.0, title="", url="")
        for n in range((last - first).days + 1)
    ]


def _labels(first: date, last: date) -> list[tuple[str, float]]:
    heat = ChartViewService.calendar(_days(first, last), "usd")
    return [(label.text, label.x) for label in heat.col_labels]


def _base_labels(first: date, last: date) -> list[tuple[str, float]]:
    """The labels as a label per first-seen month draws them, with no rule for a shared column."""
    last_week = last - timedelta(days=last.weekday())
    start = min(
        first - timedelta(days=first.weekday()),
        last_week - timedelta(weeks=CALENDAR_WEEKS - 1),
    )
    out: list[tuple[str, float]] = []
    seen: set[tuple[int, int]] = set()
    day = start
    while day <= last:
        month = (day.year, day.month)
        if month not in seen and (day.day <= 7 or not seen):
            seen.add(month)
            week = (day - start).days // 7
            out.append((calendar.month_abbr[day.month], LABEL_LEFT + week * STEP))
        day += timedelta(days=1)
    return out


def _stacked(labels: list[tuple[str, float]]) -> list[tuple[str, float]]:
    xs = [x for _, x in labels]
    return [lab for lab in labels if xs.count(lab[1]) > 1]


# A year and a week of last days: every weekday at every month boundary, one year boundary.
LASTS = [date(2026, 11, 20) + timedelta(days=n) for n in range(371)]
LENGTHS = (1, 7, 30, 365)


# ---- 1. Trends' calendar still stacks two months in its first column ------------------------


def test_trends_calendar_on_dec_9_2026_has_no_stacked_labels() -> None:
    """Control: today's 'all' range (Nov 20 .. Dec 9 2026)."""
    assert _stacked(_labels(date(2026, 11, 20), date(2026, 12, 9))) == []


def test_trends_calendar_in_the_last_week_of_2026_names_its_first_column_once() -> None:
    """The 'all' range on Wed Dec 30 2026: 53 weeks back from Mon Dec 28 2026 is Mon Dec 29 2025,
    so the first column holds Dec 29-31 and Jan 1 2026: it is named once, by January."""
    labels = _labels(date(2026, 11, 20), date(2026, 12, 30))
    assert _stacked(labels) == [], labels


def test_no_trends_calendar_stacks_two_labels() -> None:
    """Every last day from Nov 20 2026 for 800 days, every range length Trends draws."""
    bad = []
    for last in LASTS:
        for length in LENGTHS:
            first = max(last - timedelta(days=length - 1), date(2026, 11, 20))
            stacked = _stacked(_labels(first, last))
            if stacked:
                bad.append((first, last, stacked))
    assert bad == [], f"{len(bad)} ranges, e.g. {bad[:3]}"


# ---- 2. no label that stood alone is moved or dropped ----------------------------------------


def test_only_labels_that_shared_a_column_differ() -> None:
    """Against a label per first-seen month: every difference is a label that shared its column
    with another; nothing that stood alone was moved or dropped, and nothing was added."""
    bad = []
    for last in LASTS:
        for length in LENGTHS:
            first = max(last - timedelta(days=length - 1), date(2026, 11, 20))
            new, old = _labels(first, last), _base_labels(first, last)
            if new == old:
                continue
            alone_old = [lab for lab in old if lab not in _stacked(old)]
            if not set(alone_old) <= set(new) or not set(new) <= set(old):
                bad.append((first, last, old, new))
    assert bad == [], f"{len(bad)} ranges, e.g. {bad[:2]}"


def test_every_month_whose_first_is_drawn_is_named() -> None:
    """A month whose 1st is a drawn cell (padding or range) is labelled in that 1st's column."""
    bad = []
    for last in LASTS:
        for length in LENGTHS:
            first = max(last - timedelta(days=length - 1), date(2026, 11, 20))
            heat = ChartViewService.calendar(_days(first, last), "usd")
            last_week = last - timedelta(days=last.weekday())
            start = min(
                first - timedelta(days=first.weekday()),
                last_week - timedelta(weeks=CALENDAR_WEEKS - 1),
            )
            labels = {(lab.text, lab.x) for lab in heat.col_labels}
            day = start
            while day <= last:
                if day.day == 1:
                    x = LABEL_LEFT + (day - start).days // 7 * STEP
                    if (calendar.month_abbr[day.month], x) not in labels:
                        bad.append((first, last, day))
                day += timedelta(days=1)
    assert bad == [], f"{len(bad)} ranges, e.g. {bad[:3]}"


# ---- 3. the report's comparison --------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "last", "want_first", "want_last"),
    [
        (date(2027, 3, 1), date(2027, 3, 1), date(2027, 2, 1), date(2027, 2, 1)),
        (date(2027, 3, 1), date(2027, 3, 2), date(2027, 2, 1), date(2027, 2, 2)),
        (date(2027, 3, 1), date(2027, 3, 31), date(2027, 2, 1), date(2027, 2, 28)),
        (date(2027, 1, 1), date(2027, 1, 1), date(2026, 12, 1), date(2026, 12, 1)),
        (date(2027, 1, 1), date(2027, 1, 31), date(2026, 12, 1), date(2026, 12, 31)),
    ],
)
def test_report_previous(
    first: date, last: date, want_first: date, want_last: date
) -> None:
    from app.schemas.history_schema import Period

    got = bd.report_previous(Period(first=first, last=last))
    assert (got.first, got.last) == (want_first, want_last)


@pytest.mark.parametrize("text", ["2026-12", "0001-01", "9999-12"])
def test_parse_month_accepts(text: str) -> None:
    assert bd.parse_month(text) is not None


@pytest.mark.parametrize(
    "text",
    [
        "2026-13",
        "2026-00",
        "0000-01",
        "2026-1",
        "+2026-12",
        "2026-12 ",
        " 2026-12",
        "٢٠٢٦-١٢",
    ],
)
def test_parse_month_refuses(text: str) -> None:
    assert bd.parse_month(text) is None
