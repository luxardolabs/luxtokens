"""The usage history: per-day totals over any span of Chicago days, read and kept.

Fixed reads of the telemetry store take a span of days: spend (`claude_code.cost.usage`), tokens
(one read per type, `claude_code.token.usage`) and code output (lines, commits, sessions). Each
sums the points per day of the display zone (midnight to midnight there, DST included) and per
combination of the tags the history slices by. The rows are folded into day facts: one per day
and combination of tag values, holding every measure. Any filter, split or breakdown is then
computed from the facts, with no further read.

A day is read once it has settled (SETTLE after its midnight, so the last minute's points have
arrived), kept, and read again after RECENT_TTL or SETTLED_TTL: an export can come late. A day that has not settled
(today, and yesterday for SETTLE after midnight) is read again when its last read is older than
LIVE_TTL. When a day's read fails its earlier one is served, marked stale. Settled days are
read in chunks of at most CHUNK_DAYS, the newest first, so no one read spans more than two weeks
of points and an old stretch that cannot be read keeps no newer day from being read.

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
    Period,
    PeriodSummary,
)
from app.schemas.usage_schema import NONE_LABEL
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


def _span(p: Params) -> tuple[datetime, datetime]:
    """A read's range, [start, stop)."""
    return p.time("start"), p.time("stop")


def _day_cost(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.day_sums(
        db, (usage_crud.COST,), _TAG_NAMES, *_span(p), p.text("zone")
    )


def _day_tokens(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.day_sums(
        db,
        (usage_crud.TOKENS,),
        _TAG_NAMES,
        *_span(p),
        p.text("zone"),
        kind=None if p.text("type") == OTHER_TYPES else p.text("type"),
        other_than=tuple(TOKEN_FIELDS) if p.text("type") == OTHER_TYPES else (),
    )


def _day_activity(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.day_sums(
        db, (LINES, COMMITS, SESSIONS), _TAG_NAMES, *_span(p), p.text("zone")
    )


def _hourly_cost(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.hour_sums(db, usage_crud.COST, *_span(p), p.filters("f_"))


# Per day of the display zone and combination of TAGS' values: spend; tokens of one `type` (the
# four types are read side by side); lines (by `type`), commits and sessions (`_measurement`).
Q_DAY_COST = StoreRead("day cost", _day_cost, history=True)
Q_DAY_TOKENS = StoreRead("day tokens", _day_tokens, history=True)
Q_DAY_ACTIVITY = StoreRead("day activity", _day_activity, history=True)

# Spend per hour over the whole span, under the viewer's filters (one TagIs per dimension,
# `everything` where none): the hour grid has no tags to keep.
Q_HOURLY_COST = StoreRead("hourly cost", _hourly_cost, history=True)
# The hour grid reads at most this many days, the last of the period's.
HOURLY_REACH_DAYS = 90
HOURLY_TTL = timedelta(minutes=5)
HOURLY_HELD = 32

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


# A busy day of this fleet holds a few hundred combinations of tag values.
DAY_FACTS_MAX = 5_000
REST_LABEL = "(all others)"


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
        """Each day's facts; past DAY_FACTS_MAX of them, the smallest are one, tagged REST_LABEL
        throughout, so a day of countless tag values is held (and added up) in bounded room."""
        out: dict[date, list[DayFact]] = {}
        for (day, tags), cell in self.cells.items():
            out.setdefault(day, []).append(
                DayFact(day=day, tags=tags, measures=_measures(cell))
            )
        for day, facts in out.items():
            if len(facts) > DAY_FACTS_MAX:
                facts.sort(key=lambda f: _usd_key(f.measures))
                rest = add_measures(f.measures for f in facts[DAY_FACTS_MAX - 1 :])
                tags = (REST_LABEL,) * len(_DIMENSIONS)
                out[day] = [
                    *facts[: DAY_FACTS_MAX - 1],
                    DayFact(day=day, tags=tags, measures=rest),
                ]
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
        kind = row.get("type")
        if kind == "added":
            return "lines_added"
        return "lines_removed" if kind == "removed" else None
    if measurement == COMMITS:
        return "commits"
    return "sessions" if measurement == SESSIONS else None


def fold(
    cost: list[Row], tokens: list[Row], activity: list[Row]
) -> dict[date, list[DayFact]]:
    """The three queries' rows as day facts. A token row of a type TOKEN_FIELDS does not
    name is other_tokens; a lines row that is neither added nor removed is not counted."""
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
    link opened would drop the filter and show every value's figures."""
    return len(name) <= FILTER_LENGTH_MAX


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


def previous_period(period: Period) -> Period:
    """The period to compare with: the month before for a whole calendar month, the same days
    of the month before for a month to date of two days or more (cut at that month's end), and
    otherwise the same number of days just before (a single day: the day before)."""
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
    length = (last - first).days + 1
    return Period(first=first - timedelta(days=length), last=first - timedelta(days=1))


def change(current: float | None, previous: float | None) -> Change:
    delta = None if current is None or previous is None else current - previous
    percent = None if delta is None or not previous else delta / previous * 100
    return Change(current=current, previous=previous, delta=delta, percent=percent)


def month_run_rate(month_usd: float | None, now: datetime) -> float | None:
    """The month's spend so far, carried at its pace to the month's end: the spend divided by
    the share of the month (in the display zone, to the second) that has passed. None in the
    month's first hour, when the pace says nothing yet."""
    if month_usd is None:
        return None
    local = now.astimezone(_zone())
    start = day_start(local.date().replace(day=1))
    days_in_month = calendar.monthrange(local.year, local.month)[1]
    end = day_start(local.date().replace(day=days_in_month) + timedelta(days=1))
    elapsed = now - start
    if elapsed < timedelta(hours=1):
        return None
    return month_usd / (elapsed / (end - start))


# Numbers each state of every history held in this process: a new one after every read from
# the store, so two facts of one version, for the same days, hold the same figures.
_VERSIONS = itertools.count(1)
_NEVER = datetime.min.replace(tzinfo=UTC)


# The spans whose last failure is remembered, for the calls that waited meanwhile.
FAILED_SPANS = 64


class HistoryCoreService:
    """Holds every settled day read so far (each read again after RECENT_TTL or SETTLED_TTL),
    and the latest read of the days that have not settled. One read runs at a time; a caller that
    needs a span another call is reading waits for it, and shares its failure where it needs one
    of the days that failed: while the store hangs, each waiting caller would otherwise add a
    read's whole timeout to the next one's wait."""

    def __init__(self) -> None:
        self._settled: dict[date, list[DayFact]] = {}
        self._settled_read_at: dict[date, datetime] = {}
        self._live: dict[date, list[DayFact]] = {}
        self._live_read_at = _NEVER
        # How many reads have failed, the last failure of each span of days read, by its number,
        # and what the latest one raised.
        self._failures = 0
        self._failed_spans: dict[tuple[date, date], int] = {}
        self._failed_with = ""
        self._lock = asyncio.Lock()
        self._hourly: dict[object, HourGrid] = {}
        self._version = next(_VERSIONS)

    async def facts(self, period: Period, now: datetime | None = None) -> HistoryFacts:
        """Every fact of the period's days that have data (none before the first day with data,
        none after today). Raises HistoryUnavailableError when a day the history does not hold
        yet cannot be read. When a read fails, or failed while this call waited, the days it was
        for are served as held: `stale`, `read_at` the oldest read among them."""
        now = now or utc_now()
        first = max(period.first, first_day())
        last = min(period.last, today(now))
        wanted = _days(first, last) if first <= last else []
        held_from: list[datetime] = []
        failures = self._failures
        async with self._lock:
            due = [d for d in wanted if settled(d, now) and self._settled_due(d, now)]
            for run_first, run_last in reversed(_runs(due, CHUNK_DAYS)):
                run = _days(run_first, run_last)
                try:
                    read = await self._read_or_share(run_first, run_last, failures)
                except HistoryUnavailableError:
                    unread = [d for d in due if d <= run_last]
                    # A day that has just settled is still held from its live read: kept with
                    # that read's time, and still due, as it was read before it settled.
                    for day in unread:
                        if day in self._live and day not in self._settled:
                            self._settled[day] = self._live[day]
                            self._settled_read_at[day] = self._live_read_at
                    if not all(d in self._settled for d in unread):
                        raise
                    held_from += [self._settled_read_at[d] for d in unread]
                    break
                changed = any(self._settled.get(d) != read.get(d, []) for d in run)
                for day in run:
                    self._settled[day] = read.get(day, [])
                    self._settled_read_at[day] = now
                if changed:
                    self._version = next(_VERSIONS)
            live = [d for d in wanted if not settled(d, now)]
            if live and self._live_due(live, now):
                try:
                    read = await self._read_or_share(live[0], live[-1], failures)
                except HistoryUnavailableError:
                    if not all(d in self._live for d in live):
                        raise
                    held_from.append(self._live_read_at)
                else:
                    self._live = {d: read.get(d, []) for d in live}
                    self._live_read_at = now
                    self._version = next(_VERSIONS)
            days = {
                d: self._settled[d] if d in self._settled else self._live.get(d, [])
                for d in wanted
            }
        return HistoryFacts(
            days=days,
            read_at=min(held_from, default=now),
            stale=bool(held_from),
            version=self._version,
        )

    def _settled_due(self, day: date, now: datetime) -> bool:
        read_at = self._settled_read_at.get(day)
        if read_at is None or not settled(day, read_at):
            return True
        recent = today(now) - day <= timedelta(days=RECENT_DAYS)
        return now - read_at >= (RECENT_TTL if recent else SETTLED_TTL)

    def _live_due(self, live: list[date], now: datetime) -> bool:
        if any(d not in self._live for d in live):
            return True
        return now - self._live_read_at >= LIVE_TTL

    async def _read_or_share(
        self, first: date, last: date, since: int
    ) -> dict[date, list[DayFact]]:
        """The days' facts; or, in place of a read, the failure of one that failed after the
        `since`-th and was for any of them."""
        if any(
            number > since and first <= failed_last and failed_first <= last
            for (failed_first, failed_last), number in self._failed_spans.items()
        ):
            raise HistoryUnavailableError(self._failed_with)
        try:
            return await self._read(first, last)
        except HistoryUnavailableError as e:
            self._failures += 1
            self._failed_spans.pop((first, last), None)
            self._failed_spans[(first, last)] = self._failures
            while len(self._failed_spans) > FAILED_SPANS:
                del self._failed_spans[next(iter(self._failed_spans))]
            self._failed_with = str(e)
            raise

    async def _read(self, first: date, last: date) -> dict[date, list[DayFact]]:
        params = {
            "zone": settings.default_timezone,
            "start": max(day_start(first), DATA_FLOOR),
            "stop": day_start(last + timedelta(days=1)),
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
            first_error = failed.exceptions[0]
            raise HistoryUnavailableError(type(first_error).__name__) from first_error
        cost, activity, *by_type = (task.result() for task in tasks)
        return fold(cost, [row for rows in by_type for row in rows], activity)

    async def hourly(
        self, period: Period, filters: Filters, now: datetime | None = None
    ) -> HourGrid:
        """Spend per weekday and hour of the display zone over the period's last
        HOURLY_REACH_DAYS days with data, under the filters. Held for HOURLY_TTL per period and
        filters (the HOURLY_HELD latest). When the store cannot be read, the held grid however
        old (its read_at says when); HistoryUnavailableError when none is held."""
        now = now or utc_now()
        last = min(period.last, today(now))
        first = max(
            period.first, first_day(), last - timedelta(days=HOURLY_REACH_DAYS - 1)
        )
        reach = Period(first=first, last=last)
        key = (
            first,
            last,
            tuple((d, tuple(sorted(v))) for d, v in sorted(filters.items()) if v),
        )
        held = self._hourly.get(key)
        if held is not None and not hours_overdue(held, now):
            return held
        if first > last:
            return HourGrid(period=reach, cells=[], read_at=now, clipped=False)
        params: dict[str, object] = {
            "zone": settings.default_timezone,
            "start": max(day_start(first), DATA_FLOOR),
            "stop": day_start(last + timedelta(days=1)),
        }
        for dimension in HistoryDimension:
            values = tuple(filters.get(dimension, ()))
            params[f"f_{dimension.value}"] = TagIs(
                TAGS[dimension],
                tuple(v for v in values if v != NONE_LABEL),
                missing=NONE_LABEL in values,
                everything=not values,
            )
        try:
            rows = await store.query(Q_HOURLY_COST, params)
        except _READ_ERRORS as e:
            if held is not None:
                return held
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
        grid = HourGrid(
            period=reach,
            cells=[
                HourCell(weekday=w, hour=h, usd=v) for (w, h), v in sorted(sums.items())
            ],
            read_at=now,
            clipped=reach.first > max(period.first, first_day()),
        )
        self._hourly[key] = grid
        while len(self._hourly) > HOURLY_HELD:
            self._hourly.pop(next(iter(self._hourly)))
        return grid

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
