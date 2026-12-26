"""The usage history: per-day totals over any span of Chicago days, read and kept.

Fixed reads of the telemetry store take a span of days: spend (`claude_code.cost.usage`), tokens
(one read per type, `claude_code.token.usage`) and code output (lines, commits, sessions). Each
sums the points per day of the display zone (midnight to midnight there, DST included) and per
combination of the tags the history slices by. The rows are folded into day facts: one per day
and combination of tag values, holding every measure. Any filter, split or breakdown is then
computed from the facts, with no further read.

A day is read once it has settled (SETTLE after its midnight, so the last minute's points have
arrived), kept, and read again after RECENT_TTL or SETTLED_TTL: an export can come late. A day
that has not settled (today, and yesterday for SETTLE after midnight) is read up to now, first,
and again when its last read is older than LIVE_TTL. When a day's read fails its earlier one is
served, marked stale. Settled days are read in chunks of at most CHUNK_DAYS, the newest first, so
no one read spans more than two weeks of points and an old stretch that cannot be read keeps no
newer day from being read.

A day holds at most DAY_FACTS_MAX facts. One with more combinations of tag values, in its points
or in its API requests, is crowded: it keeps in each dimension the values that tell the most
(DayNames), and every other value there is REST_LABEL, in the points and the requests alike, so
the day's totals stay exact and a kept value's figures stay together.

Request counts are not part of the history: the events' daily rollup (`claude_event_daily`) counts
them per day and every dimension the history splits by, read beside it by breakdowns_core_service.
Sessions (`claude_code.session.count`) are part of it.

Read-only, like every read in the app.
"""

import asyncio
import calendar
import itertools
import math
from collections.abc import Awaitable, Iterable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from operator import attrgetter
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.crud import usage_crud
from app.crud.usage_crud import Row, TagIs
from app.models.enum_model import Coverage, HistoryDimension
from app.schemas.history_schema import (
    BreakdownLine,
    Change,
    DayFact,
    DayPoint,
    HistoryFacts,
    HourCell,
    HourGrid,
    Measures,
    Names,
    Period,
    PeriodSummary,
)
from app.schemas.usage_schema import NONE_LABEL
from app.services.core._usage_shared_reads import SharedRead
from app.services.core.first_day_core_service import first_day_core_service
from app.services.core.usage_core_service import (
    DATA_FLOOR,
    MAX_COUNT,
    MAX_USD,
    bounded_sum,
    utc_now,
)
from app.services.core.usage_store_core_service import (
    STORE_ERRORS,
    Params,
    StoreRead,
    store,
)

SETTLE = timedelta(minutes=15)
LIVE_TTL = timedelta(seconds=60)
CHUNK_DAYS = 14
# A settled day is read again once its last read is this old: a machine's late export, or a copy
# from another store (make dev-sync), reaches a day after it settled, mostly within a few days.
RECENT_DAYS = 3
RECENT_TTL = timedelta(minutes=15)
SETTLED_TTL = timedelta(hours=6)
# A tag value longer than this is not offered as a filter, nor taken as one.
FILTER_LENGTH_MAX = 200

# The tag each dimension reads, in HistoryDimension's order (a DayFact's `tags`).
TAGS: Mapping[HistoryDimension, str] = {
    HistoryDimension.REPO: "vcs.repository.name",
    HistoryDimension.HOST: "host.name",
    HistoryDimension.MODEL: "model",
    HistoryDimension.SKILL: "skill.name",
    HistoryDimension.MCP: "mcp_server.name",
    HistoryDimension.EFFORT: "effort",
    HistoryDimension.SOURCE: "query_source",
    HistoryDimension.USER: usage_crud.USER_TAG,
}
_DIMENSIONS = tuple(HistoryDimension)
_TAG_NAMES = tuple(TAGS.values())

LINES = usage_crud.LINES
COMMITS = usage_crud.COMMITS
SESSIONS = usage_crud.SESSIONS
DAY_METRICS = (usage_crud.COST, usage_crud.TOKENS, LINES, COMMITS, SESSIONS)
# A lines row's `type` for the removed ones; any other, or none, is added.
REMOVED = "removed"

# The most facts a day holds: one per combination of tag values.
DAY_FACTS_MAX = usage_crud.DAY_COMBINATIONS_MAX
# The most values a crowded day keeps per dimension; fewer when their combinations are still
# past DAY_FACTS_MAX.
NAMES_KEPT = 1_000
REST_LABEL = usage_crud.REST_LABEL
# The start of the parameters that carry a crowded day's kept values, one TagIs per dimension.
KEEP = "keep_"


def _span(p: Params) -> tuple[datetime, datetime]:
    """A read's range, [start, stop)."""
    return p.time("start"), p.time("stop")


def _day_cost(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.day_sums(
        db,
        (usage_crud.COST,),
        _TAG_NAMES,
        *_span(p),
        p.text("zone"),
        keep=p.filters(KEEP),
    )


def _day_tokens(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.day_sums(
        db,
        (usage_crud.TOKENS,),
        _TAG_NAMES,
        *_span(p),
        p.text("zone"),
        keep=p.filters(KEEP),
        kind=None if p.text("type") == OTHER_TYPES else p.text("type"),
        other_than=tuple(TOKEN_FIELDS) if p.text("type") == OTHER_TYPES else (),
        types=() if p.text("type") == OTHER_TYPES else (p.text("type"),),
    )


def _day_activity(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.day_sums(
        db,
        (LINES, COMMITS, SESSIONS),
        _TAG_NAMES,
        *_span(p),
        p.text("zone"),
        keep=p.filters(KEEP),
        types=(REMOVED,),
    )


def _day_names(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.day_names(
        db,
        DAY_METRICS,
        _TAG_NAMES,
        (*TOKEN_FIELDS, REMOVED),
        *_span(p),
        p.time("requests_from"),
        most=NAMES_KEPT,
    )


def _day_combinations(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.day_combinations(
        db,
        DAY_METRICS,
        *_span(p),
        p.time("requests_from"),
        p.filters(KEEP),
        most=DAY_FACTS_MAX,
    )


def _hourly_cost(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.hour_sums(db, usage_crud.COST, *_span(p), p.filters("f_"))


# Per day of the display zone and combination of TAGS' values: spend; tokens of one `type` (the
# four types are read side by side); lines (by `type`), commits and sessions (`_measurement`).
Q_DAY_COST = StoreRead("day cost", _day_cost, history=True)
Q_DAY_TOKENS = StoreRead("day tokens", _day_tokens, history=True)
Q_DAY_ACTIVITY = StoreRead("day activity", _day_activity, history=True)
# A crowded day's values per dimension, the most telling first, and how many combinations are
# left once the others are one.
Q_DAY_NAMES = StoreRead("day names", _day_names, history=True)
Q_DAY_COMBINATIONS = StoreRead("day combinations", _day_combinations, history=True)

# Spend per hour over the whole span, under the viewer's filters (one TagIs per dimension,
# `everything` where none): the hour grid has no tags to keep.
Q_HOURLY_COST = StoreRead("hourly cost", _hourly_cost, history=True)
# The hour grid reads at most this many days, the last of the period's.
HOURLY_REACH_DAYS = 90
HOURLY_TTL = timedelta(minutes=5)
HOURLY_HELD = 32
# Why there is no hour grid, as the Trends page and the trends read say it.
HOURS_UNREAD = "The hours could not be read from the usage database just now."
HOURS_FOLDED = (
    "The hours cannot show this filter: a day in the range had too many names to keep apart, "
    f"and some it may choose are counted together as {REST_LABEL}."
)

# A token row's `type`, and the measure it adds to.
TOKEN_FIELDS: Mapping[str, str] = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cacheRead": "cache_read_tokens",
    "cacheCreation": "cache_write_tokens",
}
# The read of every token type TOKEN_FIELDS does not name.
OTHER_TYPES = "(other types)"
_USD_FIELDS = frozenset({"usd"})
_MEASURE_FIELDS = tuple(Measures.model_fields)

# What a read that could not be done raises (any other error is a defect).
_READ_ERRORS = STORE_ERRORS


class HistoryUnavailableError(Exception):
    """The store could not be read for a span of days the history does not hold yet."""


def _zone() -> ZoneInfo:
    return ZoneInfo(settings.default_timezone)


def first_day() -> date:
    """The first day with data, in the display zone; today while the store is empty."""
    return first_day_core_service.first().astimezone(_zone()).date()


def today(now: datetime) -> date:
    return now.astimezone(_zone()).date()


def day_start(day: date) -> datetime:
    """The UTC instant of `day`'s midnight in the display zone (DST resolved for that day)."""
    return datetime.combine(day, time(), tzinfo=_zone()).astimezone(UTC)


def settled(day: date, now: datetime) -> bool:
    """Whether every point of `day` has arrived: SETTLE past the midnight that ends it."""
    return now >= day_start(day + timedelta(days=1)) + SETTLE


def coverage(period: Period) -> Coverage:
    start = first_day()
    if period.last < start:
        return Coverage.NONE
    return Coverage.PARTIAL if period.first < start else Coverage.FULL


def comparable(previous: Period) -> bool:
    """Whether a period can be compared with the one before it: the data covers every day of
    `previous`, whole. Against fewer, a steady spend would show as a rise; the data's first day
    counts as part of one, as it starts when its first point was sent."""
    return coverage(previous) is Coverage.FULL and previous.first > first_day()


def hours_overdue(grid: HourGrid, now: datetime) -> bool:
    """Whether the hour grid is due to be read again: one served when it is, is an earlier
    read's, because the new one failed."""
    return now - grid.read_at >= HOURLY_TTL


def hours_reach(period: Period, now: datetime) -> Period:
    """The days of `period` the hour grid reads: its last HOURLY_REACH_DAYS with data."""
    last = min(period.last, today(now))
    first = max(period.first, first_day(), last - timedelta(days=HOURLY_REACH_DAYS - 1))
    return Period(first=first, last=last)


def _days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def _runs(days: list[date], longest: int) -> list[tuple[date, date]]:
    """Consecutive days as (first, last) spans of at most `longest` days each."""
    runs: list[tuple[date, date]] = []
    for day in sorted(days):
        if runs and day == runs[-1][1] + timedelta(days=1):
            first, _ = runs[-1]
            if (day - first).days < longest:
                runs[-1] = (first, day)
                continue
        runs.append((day, day))
    return runs


def _value(value: object, bound: float, *, count: bool) -> float | None:
    """A summed value: None for anything that is not a finite number within +-bound (and, for a
    count, not negative)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, int) and abs(value) > bound:
        return None
    f = float(value)
    if not math.isfinite(f) or abs(f) > bound or (count and f < 0):
        return None
    return f


def _tag(row: Row, tag: str) -> str:
    value = row.get(tag)
    return value if isinstance(value, str) and value else NONE_LABEL


def _day_of(row: Row) -> date:
    value = row.get("_time")
    if not isinstance(value, datetime):
        raise TypeError(f"row has no _time: {sorted(row)}")
    return value.astimezone(_zone()).date()


def _add(a: float | None, b: float | None, bound: float) -> float | None:
    return bounded_sum((a, b), bound)


class _Fold:
    """Rows of the three queries, summed into one Measures per (day, tag values)."""

    def __init__(self) -> None:
        self.cells: dict[tuple[date, tuple[str, ...]], dict[str, float | None]] = {}

    def add(self, row: Row, field: str) -> None:
        key = (_day_of(row), tuple(_tag(row, TAGS[d]) for d in _DIMENSIONS))
        cell = self.cells.setdefault(key, dict.fromkeys(_MEASURE_FIELDS, 0.0))
        is_usd = field in _USD_FIELDS
        bound = MAX_USD if is_usd else MAX_COUNT
        value = _value(row.get("_value"), bound, count=not is_usd)
        cell[field] = _add(cell[field], value, bound)

    def facts(self) -> dict[date, list[DayFact]]:
        out: dict[date, list[DayFact]] = {}
        for (day, tags), cell in self.cells.items():
            out.setdefault(day, []).append(
                DayFact(day=day, tags=tags, measures=_measures(cell))
            )
        return out


def _measures(sums: Mapping[str, float | None]) -> Measures:
    return Measures(
        usd=sums["usd"],
        input_tokens=_count(sums["input_tokens"]),
        output_tokens=_count(sums["output_tokens"]),
        cache_read_tokens=_count(sums["cache_read_tokens"]),
        cache_write_tokens=_count(sums["cache_write_tokens"]),
        other_tokens=_count(sums["other_tokens"]),
        lines_added=_count(sums["lines_added"]),
        lines_removed=_count(sums["lines_removed"]),
        commits=_count(sums["commits"]),
        sessions=_count(sums["sessions"]),
    )


def _activity_field(row: Row) -> str | None:
    measurement = row.get("_measurement")
    if measurement == LINES:
        return "lines_removed" if row.get("type") == REMOVED else "lines_added"
    if measurement == COMMITS:
        return "commits"
    return "sessions" if measurement == SESSIONS else None


def fold(
    cost: list[Row], tokens: list[Row], activity: list[Row]
) -> dict[date, list[DayFact]]:
    """The three queries' rows as day facts. A token row of a type TOKEN_FIELDS does not
    name is other_tokens; a lines row that is not removed is added, as Today counts it."""
    folded = _Fold()
    for row in cost:
        folded.add(row, "usd")
    for row in tokens:
        folded.add(row, TOKEN_FIELDS.get(str(row.get("type")), "other_tokens"))
    for row in activity:
        activity_field = _activity_field(row)
        if activity_field is not None:
            folded.add(row, activity_field)
    return folded.facts()


_FIELDS_OF = attrgetter(*_MEASURE_FIELDS)
_BOUNDS = tuple(MAX_USD if f in _USD_FIELDS else MAX_COUNT for f in _MEASURE_FIELDS)


def add_measures(parts: Iterable[Measures]) -> Measures:
    """The sum of every part, field by field, added as `_add` adds: a field turns unknown when a
    part's is, or when its running sum passes its bound, and stays unknown. Inline, as every
    history page and the trends read sum tens of thousands of parts per answer."""
    sums: list[float | None] = [0.0] * len(_MEASURE_FIELDS)
    for part in parts:
        for i, value in enumerate(_FIELDS_OF(part)):
            total = sums[i]
            if total is None:
                continue
            if value is None:
                sums[i] = None
                continue
            total += value
            bound = _BOUNDS[i]
            sums[i] = total if -bound <= total <= bound else None
    return _measures(dict(zip(_MEASURE_FIELDS, sums, strict=True)))


def spend(parts: Iterable[Measures]) -> float | None:
    """The parts' spend, added as add_measures adds its `usd`."""
    total = 0.0
    for part in parts:
        if part.usd is None:
            return None
        total += part.usd
        if not -MAX_USD <= total <= MAX_USD:
            return None
    return total


def _count(value: float | None) -> int | None:
    return None if value is None else int(value)


Filters = Mapping[HistoryDimension, Iterable[str]]
# The most values a filter offers per dimension (the Trends menu, the trends read's
# filter_values).
FILTER_VALUES_SHOWN = 12


def _matcher(filters: Filters) -> list[tuple[int, frozenset[str]]]:
    return [
        (_DIMENSIONS.index(d), frozenset(values))
        for d, values in filters.items()
        if values
    ]


def matching(facts: Iterable[DayFact], filters: Filters) -> list[DayFact]:
    """The facts whose tags match every filter (a filter is a set of accepted values)."""
    match = _matcher(filters)
    return [f for f in facts if all(f.tags[i] in ok for i, ok in match)]


def hours_folded(facts: HistoryFacts, reach: Period, filters: Filters) -> bool:
    """Whether spend the filters may choose is counted under REST_LABEL on a crowded day of
    `reach`. The hour grid is read by the points' own names, so it would then not add up to the
    facts' totals: a chosen REST_LABEL matches no point, and a chosen name the day does not keep
    is found by the grid alone."""
    chosen = _matcher(filters)
    for day, names in facts.names.items():
        if not reach.first <= day <= reach.last:
            continue
        # The filters that choose a value the day does not keep apart.
        loose = {i for i, ok in chosen if REST_LABEL in ok or not ok <= names[i]}
        if loose and any(
            fact.measures.usd != 0
            and any(fact.tags[i] == REST_LABEL for i in loose)
            and all(
                fact.tags[i] in ok or (i in loose and fact.tags[i] == REST_LABEL)
                for i, ok in chosen
            )
            for fact in facts.days.get(day, [])
        ):
            return True
    return False


def _in_period(facts: HistoryFacts, period: Period) -> list[DayFact]:
    return [
        fact
        for day, day_facts in facts.days.items()
        if period.first <= day <= period.last
        for fact in day_facts
    ]


def totals(facts: HistoryFacts, period: Period, filters: Filters) -> Measures:
    return add_measures(
        f.measures for f in matching(_in_period(facts, period), filters)
    )


def daily(
    facts: HistoryFacts,
    period: Period,
    filters: Filters,
    split: HistoryDimension | None = None,
) -> list[DayPoint]:
    """One point per day of the period, in order. A day without data before the first day
    with data says so (`has_data`); a day without data after it is all zeros."""
    start = first_day()
    index = None if split is None else _DIMENSIONS.index(split)
    points = []
    for day in _days(period.first, period.last):
        chosen = matching(facts.days.get(day, []), filters)
        by: dict[str, list[Measures]] = {}
        if index is not None:
            for fact in chosen:
                by.setdefault(fact.tags[index], []).append(fact.measures)
        points.append(
            DayPoint(
                day=day,
                measures=add_measures(f.measures for f in chosen),
                split={value: add_measures(parts) for value, parts in by.items()},
                has_data=day >= start,
            )
        )
    return points


def _usd_key(measures: Measures) -> tuple[bool, float]:
    """The largest spend first, unknown spend last."""
    return measures.usd is None, -(measures.usd or 0.0)


def breakdown(
    facts: HistoryFacts,
    period: Period,
    filters: Filters,
    by: HistoryDimension,
    then_by: HistoryDimension | None = None,
) -> list[BreakdownLine]:
    """The period's totals per value of `by` (and per pair with `then_by`), the most spent
    first. A missing tag is its own line, NONE_LABEL."""
    first = _DIMENSIONS.index(by)
    second = None if then_by is None else _DIMENSIONS.index(then_by)
    groups: dict[tuple[str, str | None], list[Measures]] = {}
    for fact in matching(_in_period(facts, period), filters):
        key = (fact.tags[first], None if second is None else fact.tags[second])
        groups.setdefault(key, []).append(fact.measures)
    lines = [
        BreakdownLine(value=value, then=then, measures=add_measures(parts))
        for (value, then), parts in groups.items()
    ]
    return sorted(
        lines, key=lambda line: (_usd_key(line.measures), line.value, line.then or "")
    )


def filterable(name: str) -> bool:
    """Whether a tag value can be a filter. A longer one is drawn with no link: the page the
    link opened would drop the filter and show every value's figures. So is one holding a
    carriage return, which a form's field does not carry as it is."""
    return len(name) <= FILTER_LENGTH_MAX and "\r" not in name


def filter_values(
    facts: HistoryFacts,
    period: Period,
    filters: Filters,
    dimensions: Iterable[HistoryDimension],
) -> dict[HistoryDimension, list[str]]:
    """Each dimension's values a filter offers: those in the period under the OTHER dimensions'
    filters, the most spent first, at most FILTER_VALUES_SHOWN, then any chosen value not among
    them. A dimension with one value (or none) and nothing chosen filters nothing: left out."""
    offered: dict[HistoryDimension, list[str]] = {}
    in_period = _in_period(facts, period)
    for dimension in dimensions:
        others = {d: v for d, v in filters.items() if d is not dimension}
        index = _DIMENSIONS.index(dimension)
        groups: dict[str, list[Measures]] = {}
        for fact in matching(in_period, others):
            if filterable(fact.tags[index]):
                groups.setdefault(fact.tags[index], []).append(fact.measures)
        # Ranked as breakdown ranks its lines: the most spent first, unknown last, then by name.
        ranked = sorted(
            ((spend(parts), value) for value, parts in groups.items()),
            key=lambda pair: (pair[0] is None, -(pair[0] or 0.0), pair[1]),
        )
        chosen = list(filters.get(dimension, ()))
        shown = [value for _, value in ranked[:FILTER_VALUES_SHOWN]]
        shown += [v for v in chosen if v not in shown]
        if len(shown) >= 2 or chosen:
            offered[dimension] = shown
    return offered


def days_before(period: Period) -> Period:
    """As many days as the period has, ending the day before it starts."""
    length = (period.last - period.first).days + 1
    return Period(
        first=period.first - timedelta(days=length),
        last=period.first - timedelta(days=1),
    )


def previous_period(period: Period) -> Period:
    """The period that days picked by hand compare with: the month before for a whole calendar
    month, the same days of the month before for a month to date of two days or more (cut at that
    month's end), and otherwise days_before (a single day: the day before)."""
    first, last = period.first, period.last
    if (
        first.day == 1
        and last > first
        and (first.year, first.month) == (last.year, last.month)
    ):
        prev_last_day = first - timedelta(days=1)
        prev_first = prev_last_day.replace(day=1)
        month_end = calendar.monthrange(first.year, first.month)[1]
        if last.day == month_end:
            return Period(first=prev_first, last=prev_last_day)
        return Period(
            first=prev_first,
            last=prev_first.replace(day=min(last.day, prev_last_day.day)),
        )
    return days_before(period)


def change(current: float | None, previous: float | None) -> Change:
    """A figure against the period before's. No percentage of zero or less (what caching saved
    can be a loss): it would say nothing, or call a rise a fall."""
    delta = None if current is None or previous is None else current - previous
    percent = (
        None
        if delta is None or previous is None or previous <= 0
        else delta / previous * 100
    )
    return Change(current=current, previous=previous, delta=delta, percent=percent)


def month_run_rate(month_usd: float | None, now: datetime) -> float | None:
    """The month's spend so far, carried at its pace to the month's end: the spend per second
    since the month started in the display zone (or the data did, later in it) over every second
    from there to the month's end. None in the first hour, when the pace says nothing yet."""
    if month_usd is None:
        return None
    local = now.astimezone(_zone())
    start = max(day_start(local.date().replace(day=1)), first_day_core_service.first())
    days_in_month = calendar.monthrange(local.year, local.month)[1]
    end = day_start(local.date().replace(day=days_in_month) + timedelta(days=1))
    elapsed = now - start
    if elapsed < timedelta(hours=1):
        return None
    return month_usd * ((end - start) / elapsed)


# Numbers each state of every history held in this process: a new one after every read from
# the store, so two facts of one version, for the same days, hold the same figures.
_VERSIONS = itertools.count(1)
# What an hour grid is held by: its days and its filters.
type HourKey = tuple[date, date, tuple[tuple[HistoryDimension, tuple[str, ...]], ...]]


# The spans whose last failure is remembered, for the calls that waited meanwhile.
FAILED_SPANS = 64


def rollup_start(first: date) -> datetime:
    """Where the rollup's days of a span that starts on `first` begin. The first day with data is
    read whole, so for it: just past the midnight before, where a rollup in DEFAULT_TIMEZONE has
    no other day, and one in another zone has the day that holds the data's start."""
    if first == first_day():
        return day_start(first - timedelta(days=1)) + timedelta(microseconds=1)
    return day_start(first)


def keep_params(names: Names) -> dict[str, object]:
    """A crowded day's kept values as a read's parameters. NONE_LABEL is one of them: a missing
    tag stays missing without it, and a tag can hold that very text."""
    return {
        f"{KEEP}{d.value}": TagIs(TAGS[d], tuple(sorted(kept)))
        for d, kept in zip(_DIMENSIONS, names, strict=True)
    }


def folded_tags(tags: tuple[str, ...], names: Names) -> tuple[str, ...]:
    """The tags with every value `names` does not keep as REST_LABEL."""
    return tuple(
        t if t in kept else REST_LABEL for t, kept in zip(tags, names, strict=True)
    )


def fold_names(facts: Iterable[DayFact], names: Names) -> list[DayFact]:
    """A day's facts with only `names` kept apart: facts whose tags are then the same are one."""
    groups: dict[tuple[str, ...], list[DayFact]] = {}
    for fact in facts:
        groups.setdefault(folded_tags(fact.tags, names), []).append(fact)
    return [
        DayFact(
            day=parts[0].day,
            tags=tags,
            measures=add_measures(f.measures for f in parts),
        )
        for tags, parts in groups.items()
    ]


# How many crowded days' kept values are held.
CROWDED_HELD = 64


class DayNames:
    """The values each crowded day keeps per dimension, one set for its points and its API
    requests: those with the largest share of any one of the day's figures (spend, each token
    type, lines, commits, sessions, requests), at most NAMES_KEPT, and fewer (halved until they
    fit) while the points or the requests still have more than DAY_FACTS_MAX combinations of
    them. NONE_LABEL is always kept. Read once per day by whichever read finds it crowded, and
    held for RECENT_TTL, or until its values make more than DAY_FACTS_MAX again (`drop`)."""

    def __init__(self) -> None:
        self._held: dict[date, tuple[datetime, Names]] = {}
        self._reads: SharedRead[date, Names] = SharedRead(0)

    async def of(self, day: date, now: datetime) -> Names:
        """The day's kept values. Raises what the store's reads raise."""
        held = self._held.get(day)
        if held is not None and now - held[0] < RECENT_TTL:
            return held[1]
        return await self._reads.get(day, lambda: self._read(day, now))

    def drop(self, day: date) -> None:
        self._held.pop(day, None)

    async def _read(self, day: date, now: datetime) -> Names:
        span = {
            "start": max(day_start(day), DATA_FLOOR),
            "stop": day_start(day + timedelta(days=1)),
            "requests_from": rollup_start(day),
        }
        ranked: dict[str, list[str]] = {tag: [] for tag in _TAG_NAMES}
        for row in await store.query(Q_DAY_NAMES, span):
            ranked[str(row["tag"])].append(str(row["value"]))
        shown = NAMES_KEPT
        while True:
            names = tuple(
                frozenset((*ranked[tag][:shown], NONE_LABEL)) for tag in _TAG_NAMES
            )
            (left,) = await store.query(
                Q_DAY_COMBINATIONS, {**span, **keep_params(names)}
            )
            sizes = (left["metrics"], left["requests"])
            if shown == 0 or all(
                isinstance(n, int) and n <= DAY_FACTS_MAX for n in sizes
            ):
                break
            shown //= 2
        self.drop(day)
        self._held[day] = (now, names)
        while len(self._held) > CROWDED_HELD:
            del self._held[next(iter(self._held))]
        return names


class HistoryCoreService:
    """Holds the latest read of every day read so far: a settled one is read again after
    RECENT_TTL or SETTLED_TTL, one that has not settled after LIVE_TTL. One read runs at a time; a
    caller none of whose days is due is answered from what is held, whatever is being read; one
    that needs a span another call is reading waits for it, and shares its failure where it needs
    one of the days that failed. A call whose read failed starts no other: while the store
    hangs, each would otherwise add a read's whole timeout to the wait."""

    def __init__(self) -> None:
        self._held: dict[date, list[DayFact]] = {}
        self._read_at: dict[date, datetime] = {}
        # The values each held day that is crowded keeps.
        self._names: dict[date, Names] = {}
        self.day_names = DayNames()
        # How many reads have failed, the last failure of each span of days read, by its number,
        # and what the latest one raised.
        self._failures = 0
        self._failed_spans: dict[tuple[date, date], int] = {}
        self._failed_with = ""
        self._lock = asyncio.Lock()
        self._hourly: dict[HourKey, HourGrid] = {}
        self._hourly_reads: SharedRead[HourKey, HourGrid] = SharedRead(0)
        self._version = next(_VERSIONS)

    async def facts(self, period: Period, now: datetime | None = None) -> HistoryFacts:
        """Every fact of the period's days that have data (none before the first day with data,
        none after today). Raises HistoryUnavailableError when a day the history does not hold
        yet cannot be read. When a read fails, or failed while this call waited, it and every
        read still due are left, and those days served as held: `stale`, `read_at` the oldest
        read among them."""
        now = now or utc_now()
        first = max(period.first, first_day())
        last = min(period.last, today(now))
        wanted = _days(first, last) if first <= last else []
        # No read to wait for. A read puts its days in place with no await between them, so what
        # is held is whole at any moment another call runs.
        if not any(self._due(d, now) for d in wanted):
            return self._as_held(wanted, now, [])
        held_from: list[datetime] = []
        failures = self._failures
        async with self._lock:
            due = [d for d in wanted if self._due(d, now)]
            # The days that have not settled first, as one read, whichever of them is due.
            live = [d for d in wanted if not settled(d, now)]
            runs = [(live[0], live[-1])] if any(d in due for d in live) else []
            runs += reversed(_runs([d for d in due if settled(d, now)], CHUNK_DAYS))
            for n, (run_first, run_last) in enumerate(runs):
                try:
                    read, names = await self._read_or_share(
                        run_first, run_last, failures, now
                    )
                except HistoryUnavailableError:
                    unread = [d for run in runs[n:] for d in _days(*run)]
                    if not all(d in self._held for d in unread):
                        raise
                    held_from = [self._read_at[d] for d in unread]
                    break
                run = _days(run_first, run_last)
                if any(self._held.get(d) != read.get(d, []) for d in run):
                    self._version = next(_VERSIONS)
                for day in run:
                    self._held[day] = read.get(day, [])
                    self._read_at[day] = now
                    self._names.pop(day, None)
                self._names.update(names)
            return self._as_held(wanted, now, held_from)

    def _as_held(
        self, wanted: list[date], now: datetime, held_from: list[datetime]
    ) -> HistoryFacts:
        """The wanted days as they are held; `held_from` is when those that could not be read
        again were read."""
        return HistoryFacts(
            days={d: self._held[d] for d in wanted},
            read_at=min(held_from, default=now),
            stale=bool(held_from),
            version=self._version,
            names={d: self._names[d] for d in wanted if d in self._names},
        )

    def _due(self, day: date, now: datetime) -> bool:
        read_at = self._read_at.get(day)
        if read_at is None:
            return True
        if not settled(day, now):
            return now - read_at >= LIVE_TTL
        if not settled(day, read_at):
            return True
        recent = today(now) - day <= timedelta(days=RECENT_DAYS)
        return now - read_at >= (RECENT_TTL if recent else SETTLED_TTL)

    async def _read_or_share(
        self, first: date, last: date, since: int, now: datetime
    ) -> tuple[dict[date, list[DayFact]], dict[date, Names]]:
        """The days' facts and the crowded ones' kept values; or, in place of a read, the failure of one that failed after the
        `since`-th and was for any of them."""
        if any(
            number > since and first <= failed_last and failed_first <= last
            for (failed_first, failed_last), number in self._failed_spans.items()
        ):
            raise HistoryUnavailableError(self._failed_with)
        try:
            return await self._read(first, last, now)
        except HistoryUnavailableError as e:
            self._failures += 1
            self._failed_spans.pop((first, last), None)
            self._failed_spans[(first, last)] = self._failures
            while len(self._failed_spans) > FAILED_SPANS:
                del self._failed_spans[next(iter(self._failed_spans))]
            self._failed_with = str(e)
            raise

    async def _read(
        self, first: date, last: date, now: datetime
    ) -> tuple[dict[date, list[DayFact]], dict[date, Names]]:
        """The days' facts, each day of at most DAY_FACTS_MAX, and the crowded ones' names."""
        try:
            facts, crowded = await self._read_days(first, last, now, {})
            names: dict[date, Names] = {}
            for day in crowded:
                facts[day], names[day] = await self._read_crowded(day, now)
        except _READ_ERRORS as e:
            raise HistoryUnavailableError(type(e).__name__) from e
        return facts, names

    async def _read_crowded(
        self, day: date, now: datetime
    ) -> tuple[list[DayFact], Names]:
        """A crowded day's facts by its kept values: those held, or, once they make too many
        combinations, new ones."""
        for _ in range(2):
            names = await self.day_names.of(day, now)
            facts, past = await self._read_days(day, day, now, keep_params(names))
            if not past:
                return facts.get(day, []), names
            self.day_names.drop(day)
        raise HistoryUnavailableError("a day's tag values grew faster than its reads")

    async def _read_days(
        self, first: date, last: date, now: datetime, keep: Mapping[str, object]
    ) -> tuple[dict[date, list[DayFact]], list[date]]:
        """The days' facts up to now, and the days with more than DAY_FACTS_MAX of them, whose
        facts are not all there. A point stamped ahead of now counts once its time has come, as
        on Today."""
        params = {
            "zone": settings.default_timezone,
            "start": max(day_start(first), DATA_FLOOR),
            "stop": min(day_start(last + timedelta(days=1)), now),
            **keep,
        }
        reads = [
            store.query(Q_DAY_COST, params),
            store.query(Q_DAY_ACTIVITY, params),
            *(
                store.query(Q_DAY_TOKENS, {**params, "type": t})
                for t in (*TOKEN_FIELDS, OTHER_TYPES)
            ),
        ]
        # A TaskGroup: the first failure stops the other reads instead of leaving them running.
        try:
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(read) for read in reads]
        except* _READ_ERRORS as failed:
            raise failed.exceptions[0] from None
        cost, activity, *by_type = (task.result() for task in tasks)
        # Off the event loop: two weeks of full days are seconds of adding up.
        facts = await asyncio.to_thread(
            fold, cost, [row for rows in by_type for row in rows], activity
        )
        return facts, [d for d, found in facts.items() if len(found) > DAY_FACTS_MAX]

    async def hours_beside(
        self, facts: HistoryFacts, period: Period, filters: Filters, now: datetime
    ) -> tuple[HourGrid | None, str]:
        """The hour grid to show beside `facts` (which cover the period), and "": or None and
        why there is none (HOURS_UNREAD, HOURS_FOLDED)."""
        reach = hours_reach(period, now)
        # Off the event loop: a crowded range is hundreds of thousands of facts.
        if await asyncio.to_thread(hours_folded, facts, reach, filters):
            return None, HOURS_FOLDED
        try:
            return await self.hourly(period, filters, now, read=not facts.stale), ""
        except HistoryUnavailableError:
            return None, HOURS_UNREAD

    async def hourly(
        self,
        period: Period,
        filters: Filters,
        now: datetime | None = None,
        *,
        read: bool = True,
    ) -> HourGrid:
        """Spend per weekday and hour of the display zone over the period's last
        HOURLY_REACH_DAYS days with data, under the filters. Held for HOURLY_TTL per period and
        filters (the HOURLY_HELD latest); callers that ask while it is read share that read, its
        failure too. When the store cannot be read, or with `read` off (the caller's other read
        has just failed), the held grid however old (its read_at says when);
        HistoryUnavailableError when none is held."""
        now = now or utc_now()
        reach = hours_reach(period, now)
        first, last = reach.first, reach.last
        key = (
            first,
            last,
            tuple((d, tuple(sorted(v))) for d, v in sorted(filters.items()) if v),
        )
        # Ranges of one reach share a grid, and each says itself whether it is longer than that.
        cut = {"clipped": first > max(period.first, first_day())}
        held = self._hourly.get(key)
        if held is not None and not hours_overdue(held, now):
            return held.model_copy(update=cut)
        if first > last:
            return HourGrid(period=reach, cells=[], read_at=now, clipped=False)

        async def work() -> HourGrid:
            grid = await self._read_hours(reach, filters, now)
            # Held before the shared read is done, so no caller finds neither.
            self._hourly.pop(key, None)
            self._hourly[key] = grid
            while len(self._hourly) > HOURLY_HELD:
                self._hourly.pop(next(iter(self._hourly)))
            return grid

        try:
            if not read:
                raise HistoryUnavailableError("the usage database could not be read")
            grid = await self._hourly_reads.get(key, work)
        except HistoryUnavailableError:
            if held is None:
                raise
            grid = held
        return grid.model_copy(update=cut)

    async def _read_hours(
        self, reach: Period, filters: Filters, now: datetime
    ) -> HourGrid:
        params: dict[str, object] = {
            "zone": settings.default_timezone,
            "start": max(day_start(reach.first), DATA_FLOOR),
            "stop": min(day_start(reach.last + timedelta(days=1)), now),
        }
        for dimension in HistoryDimension:
            values = tuple(filters.get(dimension, ()))
            # NONE_LABEL is a missing tag, and also a value a tag can hold: the facts name both so.
            params[f"f_{dimension.value}"] = TagIs(
                TAGS[dimension],
                values,
                missing=NONE_LABEL in values,
                everything=not values,
            )
        try:
            rows = await store.query(Q_HOURLY_COST, params)
        except _READ_ERRORS as e:
            raise HistoryUnavailableError(type(e).__name__) from e
        sums: dict[tuple[int, int], float | None] = {}
        for row in rows:
            at = row.get("_time")
            if not isinstance(at, datetime):
                raise TypeError(f"row has no _time: {sorted(row)}")
            local = at.astimezone(_zone())
            cell = (local.weekday(), local.hour)
            value = _value(row.get("_value"), MAX_USD, count=False)
            sums[cell] = _add(sums.get(cell, 0.0), value, MAX_USD)
        return HourGrid(
            period=reach,
            cells=[
                HourCell(weekday=w, hour=h, usd=v) for (w, h), v in sorted(sums.items())
            ],
            read_at=now,
            clipped=False,
        )

    async def summary(
        self, period: Period, filters: Filters, now: datetime | None = None
    ) -> PeriodSummary:
        """The period's totals and the previous period's, read in one call."""
        now = now or utc_now()
        previous = previous_period(period)
        span = Period(first=previous.first, last=period.last)
        facts = await self.facts(span, now)
        return PeriodSummary(
            period=period,
            coverage=coverage(period),
            totals=totals(facts, period, filters),
            previous=previous,
            previous_coverage=coverage(previous),
            previous_totals=(
                totals(facts, previous, filters) if comparable(previous) else None
            ),
            filters={d: sorted(v) for d, v in filters.items() if v},
        )


history_core_service = HistoryCoreService()
