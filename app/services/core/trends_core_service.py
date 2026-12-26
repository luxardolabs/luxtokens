"""The trend figures the Trends page and the trends read share: the days a choice covers, each
day's parts of the measure, bars by day, week or month, the 7-day average and the stack series.

Transport-agnostic: the page labels and draws these, the API answers them as raw values."""

import calendar
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from urllib.parse import quote_plus

from app.models.enum_model import (
    HistoryDimension,
    RangePreset,
    StackBy,
    TrendGroup,
    TrendMeasure,
)
from app.schemas.history_schema import (
    DEFAULT_RANGE,
    Bucket,
    DayPoint,
    HistoryChoice,
    HistoryFacts,
    Measures,
    Period,
    Series,
)
from app.services.core import history_core_service as history
from app.services.core.usage_order_core_service import (
    merged_label,
    model_color,
    model_family,
)

RANGE_DAYS: Mapping[RangePreset, int] = {
    RangePreset.D7: 7,
    RangePreset.D30: 30,
    RangePreset.D90: 90,
}
# A filter parameter's values: at most this many, each at most this long (longer ones and any
# past the count are dropped, never an error: a hand-edited URL still shows a page).
MAX_FILTER_VALUES = 20
MAX_FILTER_LENGTH = history.FILTER_LENGTH_MAX
# Every filter's values together, in the characters a URL writes them with (an emoji takes 12):
# each link on a page carries them all.
MAX_FILTER_TEXT = 2_000

FAMILY_ORDER = ("opus", "sonnet", "haiku", "fable")
STACK_DIMENSIONS: Mapping[StackBy, HistoryDimension] = {
    StackBy.MODEL: HistoryDimension.MODEL,
    StackBy.REPO: HistoryDimension.REPO,
    StackBy.HOST: HistoryDimension.HOST,
    StackBy.USER: HistoryDimension.USER,
}
# A bar stacked by model, repo, host or user shows the period's largest few by name; the rest are one
# "other" part.
STACK_SHOWN = 6
STACK_COLORS = ("m-1", "m-2", "m-3", "m-4", "seg-2", "seg-3")
# The families the spend chart draws beside the four known ones.
FAMILIES_SHOWN = 3
OTHER_COLOR = "m-5"
AVERAGE_DAYS = 7


# The token types, bottom of the bar first, and their colors.
TOKEN_SERIES = (
    Series("cache_read_tokens", "cache read", "seg-1"),
    Series("cache_write_tokens", "cache write", "seg-2"),
    Series("input_tokens", "input", "seg-3"),
    Series("output_tokens", "output", "seg-4"),
)
SESSION_SERIES = (Series("sessions", "sessions", "m-1"),)


def clean_values(values: Iterable[str]) -> tuple[str, ...]:
    """A filter's values as given, each once, at most MAX_FILTER_VALUES; blanks, over-long ones
    and ones holding NUL (no tag value can) dropped. A line break is "\\n", as a tag holds it: a
    browser submits one in a form's field as "\\r\\n"."""
    given = (v.replace("\r\n", "\n") for v in values)
    kept = dict.fromkeys(
        v for v in given if v and len(v) <= MAX_FILTER_LENGTH and "\x00" not in v
    )
    return tuple(kept)[:MAX_FILTER_VALUES]


def _written(value: str) -> int:
    """How many characters a URL writes the value with."""
    return len(quote_plus(value))


def clean_filters(
    given: Mapping[HistoryDimension, Iterable[str]],
) -> dict[HistoryDimension, tuple[str, ...]]:
    """Each dimension's clean_values, those with none left out; values past MAX_FILTER_TEXT
    written characters in all are dropped, never a dimension's first: without any it would filter
    nothing."""
    cleaned = {d: v for d, values in given.items() if (v := clean_values(values))}
    left = MAX_FILTER_TEXT - sum(_written(v[0]) for v in cleaned.values())
    out: dict[HistoryDimension, tuple[str, ...]] = {}
    for dimension, values in cleaned.items():
        kept = [values[0]]
        for value in values[1:]:
            left -= _written(value)
            if left >= 0:
                kept.append(value)
        out[dimension] = tuple(kept)
    return out


def resolve(choice: HistoryChoice, today: date) -> Period:
    """The days the choice covers, never past today. A custom range missing a day, or ending
    before it starts, is read in the order its days come. It starts no earlier than the first day
    with data, and one wholly before that is its last day alone: every day of a range is built."""
    first_day = history.first_day()
    match choice.range:
        case RangePreset.MTD:
            return Period(first=today.replace(day=1), last=today)
        case RangePreset.LAST_MONTH:
            last = today.replace(day=1) - timedelta(days=1)
            return Period(first=last.replace(day=1), last=last)
        case RangePreset.ALL:
            return Period(first=min(first_day, today), last=today)
        case RangePreset.CUSTOM if choice.first is not None or choice.last is not None:
            a = choice.first or choice.last or today
            b = choice.last or choice.first or today
            first, last = sorted((a, b))
            last = min(last, today)
            if last < first_day:
                # A day whose comparison (the day or the month before) is still a date.
                last = max(last, date(1970, 1, 1))
                return Period(first=last, last=last)
            return Period(first=min(max(first, first_day), last), last=last)
        case _:
            days = RANGE_DAYS.get(choice.range, RANGE_DAYS[DEFAULT_RANGE])
            return Period(first=today - timedelta(days=days - 1), last=today)


def earlier_month(period: Period) -> Period:
    """What a month, or its days so far, compares with: the whole month before for a whole
    month, else the same days of it (cut at its end), the 1st alone included."""
    before_last = period.first.replace(day=1) - timedelta(days=1)
    before_first = before_last.replace(day=1)
    month_end = calendar.monthrange(period.last.year, period.last.month)[1]
    if period.last.day == month_end:
        return Period(first=before_first, last=before_last)
    return Period(
        first=before_first,
        last=before_last.replace(day=min(period.last.day, before_last.day)),
    )


def earlier_period(choice: HistoryChoice, period: Period) -> Period:
    """The period a choice's `period` (its `resolve`) is compared with, by the range asked for,
    whatever day it is: earlier_month for this month and last month; for days picked by hand,
    history.previous_period (which takes a whole month, or one's first days, as a month); for
    every other range, as many days just before."""
    picked = choice.first is not None or choice.last is not None
    match choice.range:
        case RangePreset.MTD | RangePreset.LAST_MONTH:
            return earlier_month(period)
        case RangePreset.CUSTOM if picked:
            return history.previous_period(period)
        case _:
            return history.days_before(period)


def as_float(value: int | None) -> float | None:
    return None if value is None else float(value)


def add(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a + b


def family_values(point: DayPoint) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    for model, measures in point.split.items():
        family = model_family(model)
        known = out.get(family, 0.0)
        out[family] = (
            None if known is None or measures.usd is None else known + measures.usd
        )
    return out


def family_parts(
    points: list[DayPoint],
) -> tuple[list[Series], list[dict[str, float | None]]]:
    """A series per model family that spent anything in the period (facts without a model,
    such as commits, spend nothing and draw no series), and each day's spend per series: the
    known families, the largest FAMILIES_SHOWN others, and any more as one."""
    by_day = [family_values(p) for p in points]
    spent: dict[str, float] = {}
    for values in by_day:
        for family, usd in values.items():
            if usd != 0:
                spent[family] = spent.get(family, 0.0) + (usd or 0.0)
    known = [f for f in FAMILY_ORDER if f in spent]
    others = sorted(spent.keys() - set(known), key=lambda f: (-spent[f], f))
    kept = sorted(others[:FAMILIES_SHOWN])
    shown = {*known, *kept}
    series = [Series(f, f, f"m-{model_color(f)}") for f in (*known, *kept)]
    rest = others[FAMILIES_SHOWN:]
    if not rest:
        return series, by_day
    merged = merged_label(shown, len(rest))
    folded = []
    for values in by_day:
        day: dict[str, float | None] = {}
        for family, usd in values.items():
            key = family if family in shown else merged
            day[key] = add(day.get(key, 0.0), usd)
        folded.append(day)
    return [*series, Series(merged, merged, OTHER_COLOR)], folded


def measure_value(measures: Measures, measure: TrendMeasure) -> float | None:
    """The one figure a measure charts: spend, every token, or sessions."""
    match measure:
        case TrendMeasure.USD:
            return measures.usd
        case TrendMeasure.TOKENS:
            return as_float(measures.tokens)
        case _:
            return as_float(measures.sessions)


def parts(point: DayPoint, measure: TrendMeasure) -> dict[str, float | None]:
    """A day's own parts of a counted measure: tokens by type, or sessions."""
    m = point.measures
    if measure is TrendMeasure.TOKENS:
        return {
            "cache_read_tokens": as_float(m.cache_read_tokens),
            "cache_write_tokens": as_float(m.cache_write_tokens),
            "input_tokens": as_float(m.input_tokens),
            "output_tokens": as_float(m.output_tokens),
            **(
                {"other_tokens": as_float(m.other_tokens)}
                if m.other_tokens != 0
                else {}
            ),
        }
    return {"sessions": as_float(m.sessions)}


def stacked(
    point: DayPoint, measure: TrendMeasure, shown: list[str], rest: str
) -> dict[str, float | None]:
    """A day's measure per value of the stack dimension: the shown values by name, the others
    as `rest`."""
    out: dict[str, float | None] = {}
    for value, measures in point.split.items():
        key = value if value in shown else rest
        out[key] = add(out.get(key, 0.0), measure_value(measures, measure))
    return out


def _series_label(dimension: HistoryDimension, value: str) -> str:
    """A model without its "claude-"; any other value whole, as a repo can start so too."""
    model = dimension is HistoryDimension.MODEL
    return value.removeprefix("claude-") if model else value


def stack_series(
    facts: HistoryFacts,
    period: Period,
    filters: Mapping[HistoryDimension, tuple[str, ...]],
    choice: HistoryChoice,
) -> tuple[list[Series], list[str], str]:
    """The series of a bar stacked by model, repo or host, the largest over the period first,
    the values shown by name, and the key of the one series that holds the rest (drawn when a
    value is left out, one whose sum is unknown included, so the bars add up to the total)."""
    dimension = STACK_DIMENSIONS[choice.stack]
    lines = history.breakdown(facts, period, filters, dimension)
    ranked = sorted(
        (
            line
            for line in lines
            if (measure_value(line.measures, choice.measure) or 0) > 0
        ),
        key=lambda line: -(measure_value(line.measures, choice.measure) or 0),
    )
    shown = [line.value for line in ranked[:STACK_SHOWN]]
    series = [
        Series(value, _series_label(dimension, value), STACK_COLORS[i])
        for i, value in enumerate(shown)
    ]
    left_out = [
        line
        for line in lines
        if line.value not in shown and measure_value(line.measures, choice.measure) != 0
    ]
    rest = merged_label(shown, len(left_out))
    if left_out:
        series.append(Series(rest, rest, OTHER_COLOR))
    return series, shown, rest


def chart_parts(
    facts: HistoryFacts,
    period: Period,
    choice: HistoryChoice,
) -> tuple[list[DayPoint], list[Series], list[dict[str, float | None]]]:
    """The period's days under the choice's filters, the series the bars stack, and each day's
    value per series."""
    filters = dict(choice.filters)
    if choice.stack is StackBy.PARTS:
        split = HistoryDimension.MODEL if choice.measure is TrendMeasure.USD else None
        points = history.daily(facts, period, filters, split)
        if choice.measure is TrendMeasure.USD:
            return points, *family_parts(points)
        tokens = choice.measure is TrendMeasure.TOKENS
        series = list(TOKEN_SERIES if tokens else SESSION_SERIES)
        if tokens and any(p.measures.other_tokens != 0 for p in points):
            series.append(Series("other_tokens", "other types", OTHER_COLOR))
        return points, series, [parts(p, choice.measure) for p in points]
    points = history.daily(facts, period, filters, STACK_DIMENSIONS[choice.stack])
    series, shown, rest = stack_series(facts, period, filters, choice)
    return points, series, [stacked(p, choice.measure, shown, rest) for p in points]


def bucket_start(day: date, group: TrendGroup) -> date:
    """The first day of the bar `day` falls in."""
    match group:
        case TrendGroup.WEEK:
            return day - timedelta(days=day.weekday())
        case TrendGroup.MONTH:
            return day.replace(day=1)
        case _:
            return day


def cut_bar(start: date, group: TrendGroup, period: Period, today: date) -> bool:
    """Whether a bar holds only a part of its day, week or month: today is in it, or the period
    starts or ends inside it."""
    match group:
        case TrendGroup.WEEK:
            end = start + timedelta(days=6)
        case TrendGroup.MONTH:
            end = start.replace(day=calendar.monthrange(start.year, start.month)[1])
        case _:
            end = start
    return start <= today <= end or start < period.first or end > period.last


def buckets(
    points: list[DayPoint],
    values: list[dict[str, float | None]],
    group: TrendGroup,
    today: date,
) -> list[Bucket]:
    """One bar per day, week or month: each part summed over its days."""
    merged_by: dict[date, dict[str, float | None]] = {}
    for point, day_parts in zip(points, values, strict=True):
        start = bucket_start(point.day, group)
        merged = merged_by.setdefault(start, {})
        for key, value in day_parts.items():
            merged[key] = add(merged.get(key, 0.0), value)
    if not points:
        return []
    period = Period(first=points[0].day, last=points[-1].day)
    return [
        Bucket(start, merged, cut_bar(start, group, period, today))
        for start, merged in merged_by.items()
    ]


def moving_average(
    points: list[DayPoint],
    values: list[dict[str, float | None]],
    days: int = AVERAGE_DAYS,
) -> list[float | None]:
    """Each day's mean over it and the days before it, `days` in all: None until that many
    days with data are behind it, or when one of them is unknown."""
    totals: list[float | None] = []
    for point, day_parts in zip(points, values, strict=True):
        total: float | None = 0.0
        for value in day_parts.values():
            total = add(total, value)
        totals.append(total if point.has_data else None)
    out: list[float | None] = []
    for i in range(len(totals)):
        window = totals[max(0, i - days + 1) : i + 1]
        if len(window) < days or any(v is None for v in window):
            out.append(None)
        else:
            out.append(sum(v for v in window if v is not None) / days)
    return out


def pulse_span(today: date) -> Period:
    """Every day the pulse rows read: the 1st of last month to today. Last week's Monday is at
    most 13 days back, so it is always among them."""
    return Period(
        first=earlier_month(Period(first=today, last=today)).first, last=today
    )


def pulse_periods(today: date) -> list[tuple[str, Period, Period]]:
    """This week (Monday to today) against the same days last week, and this month so far
    against the month before (earlier_month, as the month range compares)."""
    month = Period(first=today.replace(day=1), last=today)
    week = Period(first=today - timedelta(days=today.weekday()), last=today)
    return [
        (
            "this week",
            week,
            Period(
                first=week.first - timedelta(days=7), last=week.last - timedelta(days=7)
            ),
        ),
        (
            "this month",
            month,
            earlier_month(month),
        ),
    ]


def figure(measures: Measures, field: str) -> float | None:
    """One card's figure: `usd`, `tokens` (every type), `sessions`, `lines_added` or `commits`."""
    value = measures.tokens if field == "tokens" else getattr(measures, field)
    return None if value is None else float(value)


def day_label(day: date) -> str:
    """`Dec 4`."""
    return f"{calendar.month_abbr[day.month]} {day.day}"


def span_label(period: Period) -> str:
    """`Nov 5 – Dec 4 · 30 days`; the years shown when the period crosses one."""
    days = (period.last - period.first).days + 1
    first, last = day_label(period.first), day_label(period.last)
    if period.first.year != period.last.year:
        first, last = f"{first}, {period.first.year}", f"{last}, {period.last.year}"
    shown = first if days == 1 else f"{first} – {last}"
    return f"{shown} · {days} day{'' if days == 1 else 's'}"
