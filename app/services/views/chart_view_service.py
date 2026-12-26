"""Chart geometry for the history pages: stacked bars in SVG units, gridlines at round values,
and the same figures as a table. Pure: figures in, coordinates out; the templates draw them
(`bar_chart` in app/templates/web/macros/ui.html) and the theme colors them."""

import calendar
import math
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import NamedTuple

from app.schemas.dashboard_schema import Donut, DonutSlice
from app.schemas.history_schema import Series
from app.schemas.trends_schema import (
    BarChart,
    ChartColumn,
    ChartKey,
    ChartSegment,
    ChartTick,
    HeatCell,
    HeatLabel,
    Heatmap,
    TableRow,
)

# A donut's ring is 100 long (the SVG circles' pathLength); the gap of the page's colour after
# each slice, when there are two or more, and how many values take a slice of their own before
# the rest are one "other" slice.
DONUT_GAP = 0.8
DONUT_RANKED = 4

CHART_WIDTH = 720.0
CHART_HEIGHT = 160.0
# The share of a column's slot its bar fills; the rest is the gap between bars.
BAR_FILL = 0.72
X_LABELS = 5


class Column(NamedTuple):
    """One bar's figures: its axis label, its tooltip label, each series' value (a missing key is
    zero; None is unknown), and whether its day is still going on."""

    label: str
    title: str
    values: Mapping[str, float | None]
    partial: bool = False


def nice_ceiling(value: float) -> float:
    """The smallest of 1, 2, 2.5 and 5 times a power of ten that is at least `value` (0 for 0)."""
    if value <= 0:
        return 0.0
    power = 10.0 ** math.floor(math.log10(value))
    for step in (1.0, 2.0, 2.5, 5.0, 10.0):
        if step * power >= value * (1 - 1e-12):
            return step * power
    return 10.0 * power


def _known(value: float | None) -> float:
    return value if value is not None and value > 0 else 0.0


def _total(
    values: Mapping[str, float | None], series: Sequence[Series]
) -> float | None:
    parts = [values.get(s.key, 0.0) for s in series]
    if any(p is None for p in parts):
        return None
    return sum(p for p in parts if p is not None)


def _spread(labels: Sequence[str], count: int) -> list[str]:
    """`count` labels evenly spread over the columns, the first and last among them."""
    if len(labels) <= count:
        return list(labels)
    picks = sorted({round(i * (len(labels) - 1) / (count - 1)) for i in range(count)})
    return [labels[i] for i in picks]


class ChartViewService:
    """The charts every history page draws."""

    @staticmethod
    def bar_chart(
        columns: Sequence[Column],
        series: Sequence[Series],
        unit: str,
        line: Sequence[float | None] = (),
        line_label: str = "",
    ) -> BarChart:
        return _bar_chart(columns, series, unit, line, line_label)

    @staticmethod
    def calendar(days: Sequence[Day], unit: str) -> Heatmap:
        """A calendar of a year of weeks (CALENDAR_WEEKS) ending with the last day's."""
        return _calendar(days, unit, CALENDAR_WEEKS)

    @staticmethod
    def hour_grid(values: Mapping[tuple[int, int], float | None], unit: str) -> Heatmap:
        return _hour_grid(values, unit)

    @staticmethod
    def spark(values: Sequence[float | None]) -> str:
        return _spark(values)


def _bar_chart(
    columns: Sequence[Column],
    series: Sequence[Series],
    unit: str,
    line: Sequence[float | None],
    line_label: str,
) -> BarChart:
    """A stacked bar per column, the first series at the bottom. A bar's height is the sum of
    its known values; an unknown value draws nothing and its total is unknown (–). `line`, one
    value per column (None: no point), is drawn over the bars through each bar's middle."""
    heights = [sum(_known(c.values.get(s.key, 0.0)) for s in series) for c in columns]
    top = nice_ceiling(max([*heights, *(_known(v) for v in line)], default=0.0))
    # A figure that is unknown or below zero has no height, and is still not nothing.
    told = any(c.values.get(s.key, 0.0) != 0 for c in columns for s in series)
    slot = CHART_WIDTH / max(len(columns), 1)
    width = max(slot * BAR_FILL, 1.0)
    drawn = []
    for i, column in enumerate(columns):
        base = CHART_HEIGHT
        segments = []
        for s in series:
            value = column.values.get(s.key, 0.0)
            height = 0.0 if top == 0 else _known(value) / top * CHART_HEIGHT
            if height > 0:
                base -= height
                segments.append(
                    ChartSegment(
                        y=round(base, 3),
                        height=round(height, 3),
                        color=s.color,
                        label=f"{column.title} · {s.label}",
                        value=value,
                    )
                )
        drawn.append(
            ChartColumn(
                x=round(i * slot + (slot - width) / 2, 3),
                width=round(width, 3),
                label=column.title,
                total=_total(column.values, series),
                segments=segments,
                partial=column.partial,
            )
        )
    return BarChart(
        width=CHART_WIDTH,
        height=CHART_HEIGHT,
        unit=unit,
        columns=drawn,
        ticks=(
            [
                ChartTick(
                    percent=p * 100, y=round(CHART_HEIGHT * (1 - p), 3), value=top * p
                )
                for p in (0.5, 1.0)
            ]
            if top
            else []
        ),
        x_labels=_spread([c.label for c in columns], X_LABELS),
        keys=[ChartKey(label=s.label, color=s.color) for s in series],
        table_heads=[s.label for s in series],
        table=[
            TableRow(
                label=c.title,
                total=_total(c.values, series),
                values=[c.values.get(s.key, 0.0) for s in series],
            )
            for c in reversed(columns)
        ],
        empty=top == 0 and not told,
        undrawn=top == 0 and told,
        line_points=_line(line, slot, top),
        line_label=line_label if any(v is not None for v in line) else "",
    )


def _line(values: Sequence[float | None], slot: float, top: float) -> str:
    """SVG polyline points through each known value, at its column's middle."""
    if top == 0:
        return ""
    return " ".join(
        f"{round(i * slot + slot / 2, 3)},{round(CHART_HEIGHT - _known(v) / top * CHART_HEIGHT, 3)}"
        for i, v in enumerate(values)
        if v is not None
    )


# A table row's daily line: a 100 x 24 box, a point a day, the row's largest day at the top.
SPARK_WIDTH = 100
SPARK_HEIGHT = 24


def _spark(values: Sequence[float | None]) -> str:
    """SVG polyline points for a row's values, an unknown day drawn at 0; empty with fewer than
    two days or nothing above zero."""
    top = max((_known(v) for v in values), default=0.0)
    if len(values) < 2 or top <= 0:
        return ""
    step = SPARK_WIDTH / (len(values) - 1)
    return " ".join(
        f"{round(i * step, 2)},{round(SPARK_HEIGHT - _known(v) / top * SPARK_HEIGHT, 2)}"
        for i, v in enumerate(values)
    )


class Day(NamedTuple):
    """One day of a calendar heatmap: its value (None: unknown), its tooltip, the URL it opens,
    and whether it has data at all (a day before the first one with data is drawn empty)."""

    day: date
    value: float | None
    title: str
    url: str
    has_data: bool = True


CELL = 12.0
GAP = 2.0
LABEL_LEFT = 26.0
LABEL_TOP = 14.0
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# The hour map is a banner across the page: its cells twice as wide as tall, so at full width
# its rows stay short and its labels a readable size.
HOUR_CELL_WIDTH = 2 * CELL
# The calendar shows at least a year of weeks, ending with the range's last, so it spans the page
# at one size whatever the range: the days before the range are blank padding.
CALENDAR_WEEKS = 53


def levels(values: Sequence[float]) -> list[float]:
    """The value each shade from 1 to 4 starts at: the smallest value above zero, then the
    quartiles of the values above zero (each shade holds about a quarter of the cells)."""
    positive = sorted(v for v in values if v > 0)
    if not positive:
        return []
    picks = [
        positive[min(len(positive) - 1, int(len(positive) * q))]
        for q in (0.25, 0.5, 0.75)
    ]
    return [positive[0], *picks]


def positions(values: Sequence[float]) -> dict[float, float]:
    """Each value above zero's place on the heat scale, 0 to 1: its percentile rank among them
    (equal values share the mean of their ranks; a single value sits at the top). By rank, not by
    size, so one outlier does not press every other square into the faintest shade."""
    positive = sorted(v for v in values if v > 0)
    if not positive:
        return {}
    if len(positive) == 1:
        return {positive[0]: 1.0}
    ranks: dict[float, list[int]] = {}
    for i, v in enumerate(positive):
        ranks.setdefault(v, []).append(i)
    top = len(positive) - 1
    return {v: sum(r) / len(r) / top for v, r in ranks.items()}


def _shade(value: float | None, places: Mapping[float, float]) -> tuple[int, float]:
    """The segment of the four-stop scale a value falls in, and how far along it (percent)."""
    if value is None or value not in places:
        return 0, 0.0
    along = places[value] * 3
    stop = min(int(along), 2)
    return stop, round((along - stop) * 100, 1)


def _level(value: float | None, starts: Sequence[float]) -> int:
    if value is None or value <= 0 or not starts:
        return 0
    return max(1, sum(1 for s in starts if value >= s))


def _blank_day(day: date) -> Day:
    """A padding day before the range: drawn blank, with no figure and no link."""
    title = (
        f"{calendar.day_abbr[day.weekday()]} {calendar.month_abbr[day.month]} {day.day}"
    )
    return Day(day, None, title, "", has_data=False)


def _calendar(days: Sequence[Day], unit: str, at_least: int) -> Heatmap:
    """A column per week (Monday on top), a row per weekday, one shaded square per day, at least
    `at_least` columns: the weeks before the first day are padded with blank days. Each month's
    first week is labelled with the month. At CALENDAR_WEEKS or more it spans its row; fewer (a
    month's) keep their drawn size."""
    if not days:
        return Heatmap(
            width=0,
            height=0,
            unit=unit,
            cells=[],
            row_labels=[],
            col_labels=[],
            levels=[],
            empty=True,
        )
    last_week = days[-1].day - timedelta(days=days[-1].day.weekday())
    start = min(
        days[0].day - timedelta(days=days[0].day.weekday()),
        last_week - timedelta(weeks=max(at_least, 1) - 1),
    )
    padding = [
        _blank_day(start + timedelta(days=n)) for n in range((days[0].day - start).days)
    ]
    known = [d.value for d in days if d.has_data and d.value is not None]
    starts = levels(known)
    places = positions(known)
    step = CELL + GAP
    cells = []
    # One label per column: when a week holds the end of one month and the 1st of the next
    # (the first column can), the later month names it.
    labels: dict[int, HeatLabel] = {}
    seen_months: set[tuple[int, int]] = set()
    weeks = 0
    for d in [*padding, *days]:
        week = (d.day - start).days // 7
        weeks = max(weeks, week + 1)
        x = LABEL_LEFT + week * step
        cells.append(
            HeatCell(
                x=x,
                y=LABEL_TOP + d.day.weekday() * step,
                size=CELL,
                level=_level(d.value, starts) if d.has_data else -1,
                stop=_shade(d.value, places)[0],
                t=_shade(d.value, places)[1],
                label=d.title,
                value=d.value,
                url=d.url if d.has_data else "",
            )
        )
        month = (d.day.year, d.day.month)
        if month not in seen_months and (d.day.day <= 7 or not seen_months):
            seen_months.add(month)
            labels[week] = HeatLabel(
                text=calendar.month_abbr[d.day.month], x=x, y=LABEL_TOP - 4
            )
    return Heatmap(
        width=LABEL_LEFT + weeks * step,
        height=LABEL_TOP + 7 * step,
        full=at_least >= CALENDAR_WEEKS,
        calendar=True,
        unit=unit,
        cells=cells,
        row_labels=[
            HeatLabel(
                text=WEEKDAYS[w], x=LABEL_LEFT - 4, y=LABEL_TOP + w * step + CELL - 2
            )
            for w in (0, 2, 4, 6)
        ],
        col_labels=[labels[w] for w in sorted(labels)],
        levels=starts,
        empty=not starts,
    )


def hour12(hour: int) -> str:
    """An hour of the day in 12-hour form: 12 AM, 9 AM, 12 PM, 2 PM."""
    return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"


def _hour12_short(hour: int) -> str:
    """An hour as the hour map's column label shows it in 12-hour form: 12a, 9a, 12p, 3p."""
    return f"{hour % 12 or 12}{'a' if hour < 12 else 'p'}"


def _hour_grid(values: Mapping[tuple[int, int], float | None], unit: str) -> Heatmap:
    """A row per weekday (Monday on top), a column per hour from midnight, one shaded cell
    per hour, spanning the page's width."""
    known = [v for v in values.values() if v is not None]
    starts = levels(known)
    places = positions(known)
    step = CELL + GAP
    across = HOUR_CELL_WIDTH + GAP
    cells = [
        HeatCell(
            x=LABEL_LEFT + hour * across,
            y=LABEL_TOP + weekday * step,
            size=CELL,
            width=HOUR_CELL_WIDTH,
            level=_level(values.get((weekday, hour)), starts),
            stop=_shade(values.get((weekday, hour)), places)[0],
            t=_shade(values.get((weekday, hour)), places)[1],
            label=f"{WEEKDAYS[weekday]} {hour:02d}:00",
            label12=f"{WEEKDAYS[weekday]} {hour12(hour)} ({hour:02d}:00)",
            value=values.get((weekday, hour), 0.0),
        )
        for weekday in range(7)
        for hour in range(24)
    ]
    return Heatmap(
        width=LABEL_LEFT + 24 * across,
        height=LABEL_TOP + 7 * step,
        full=True,
        unit=unit,
        cells=cells,
        row_labels=[
            HeatLabel(
                text=WEEKDAYS[w], x=LABEL_LEFT - 4, y=LABEL_TOP + w * step + CELL - 2
            )
            for w in range(7)
        ],
        col_labels=[
            HeatLabel(
                text=f"{h:02d}",
                text12=_hour12_short(h),
                x=LABEL_LEFT + h * across,
                y=LABEL_TOP - 4,
            )
            for h in (0, 3, 6, 9, 12, 15, 18, 21)
        ],
        levels=starts,
        empty=not starts,
    )


def donut(values: Sequence[float | None]) -> Donut:
    """The ring of `values`, largest first: the DONUT_RANKED largest a slice each, the rest one
    "other" slice. Nothing spent, or any amount unknown (None), is the bare track; a value of
    nothing takes no slice; one slice is the whole ring, with no gap."""
    if any(v is None for v in values):
        return Donut(slices=[])
    known = sorted((v for v in values if v is not None and v > 0), reverse=True)
    parts = known[:DONUT_RANKED]
    if rest := sum(known[DONUT_RANKED:]):
        parts.append(rest)
    total = sum(parts)
    if total <= 0:
        return Donut(slices=[])
    gap = DONUT_GAP if len(parts) > 1 else 0.0
    slices, start = [], 0.0
    for rank, part in enumerate(parts, start=1):
        share = part / total * 100
        slices.append(DonutSlice(rank=rank, start=start, length=max(share - gap, 0.0)))
        start += share
    return Donut(slices=slices)
