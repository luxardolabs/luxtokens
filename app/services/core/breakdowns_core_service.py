"""The breakdowns and the monthly report: the history's figures per value of one dimension (or
pair of values of two) over a period against the period before, the API requests counted per day
from the events' daily rollup, and one calendar month's report.

Requests are counted by `claude_event_daily` (migrations 010 and 013) per day and every dimension the
history splits by: host, repo, model, query source, user, effort, skill and MCP server.
Transport-agnostic: the pages label and draw these."""

import asyncio
import calendar
import re
from collections import Counter
from collections.abc import Awaitable, Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import usage_crud
from app.crud.usage_crud import Row
from app.models.enum_model import BreakdownSort, HistoryDimension
from app.schemas.breakdowns_schema import (
    BreakdownRow,
    ReportFigures,
    RequestCounts,
    RequestFact,
)
from app.schemas.history_schema import (
    BreakdownLine,
    HistoryFacts,
    Measures,
    Names,
    Period,
)
from app.schemas.usage_schema import NONE_LABEL
from app.services.core import history_core_service as history
from app.services.core import token_figures_core_service as tokens
from app.services.core.history_core_service import Filters
from app.services.core.trends_core_service import earlier_month
from app.services.core.usage_core_service import MAX_COUNT, utc_now
from app.services.core.usage_order_core_service import merged_label
from app.services.core.usage_store_core_service import (
    STORE_ERRORS,
    Params,
    StoreRead,
    store,
)

# A RequestFact's `tags` follow HistoryDimension's order, as a DayFact's do; each is read from
# the request row's key of the same name.
REQUEST_DIMENSIONS = tuple(HistoryDimension)
# A drill-down splits by the first of these that is neither filtered nor the one drilled from.
DRILL_ORDER = (
    HistoryDimension.REPO,
    HistoryDimension.MODEL,
    HistoryDimension.HOST,
    HistoryDimension.USER,
    HistoryDimension.SKILL,
    HistoryDimension.MCP,
    HistoryDimension.EFFORT,
    HistoryDimension.SOURCE,
)
# The table's rows, the first by the chosen sort; the rest are summed in one more.
TABLE_ROWS = 200
# The share chart names the largest few rows; the rest are one (merged_label).
SHARE_SHOWN = 6
# The report's largest repos, models and hosts, and its busiest days.
REPORT_TOP = 5
REPORT_DIMENSIONS = (
    HistoryDimension.REPO,
    HistoryDimension.MODEL,
    HistoryDimension.HOST,
)
# A request count read is held as long as the history holds today's figures.
REQUESTS_TTL = history.LIVE_TTL
REQUESTS_HELD = 16

_DIMENSIONS = tuple(HistoryDimension)
_MONTH = re.compile(r"([0-9]{4})-([0-9]{2})")
Key = tuple[str, str | None]


def _request_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.request_day_counts(
        db,
        p.time("start"),
        p.time("stop"),
        keep=p.filters(history.KEEP),
    )


# Per day, host, repo, model and query source: the API requests the rollup counted.
Q_REQUEST_DAYS = StoreRead("request days", _request_read, history=True)


def _label(value: object) -> str:
    """A tag value as the history names it: a missing or empty one is NONE_LABEL."""
    return value if isinstance(value, str) and value else NONE_LABEL


# What a request's query source is to the metrics, by the word before its first ":"; any other
# (`compact`, `agent_summary`, `web_search_tool`, ...) is AUXILIARY. A crowded day's are read under
# the metrics' names already.
_SOURCE_NAMES = {
    usage_crud.MAIN_THREAD: usage_crud.MAIN_KEY,
    "agent": usage_crud.SUBAGENT_KEY,
    usage_crud.MAIN_KEY: usage_crud.MAIN_KEY,
    usage_crud.SUBAGENT_KEY: usage_crud.SUBAGENT_KEY,
    history.REST_LABEL: history.REST_LABEL,
}
AUXILIARY = usage_crud.AUXILIARY_KEY


def _request_tag(row: Row, dimension: HistoryDimension) -> str:
    """A request's tag as the metrics name it, so its count falls in the row of its spend."""
    label = _label(row.get(dimension.value))
    if dimension is not HistoryDimension.SOURCE or label == NONE_LABEL:
        return label
    return _SOURCE_NAMES.get(label.split(":", 1)[0], AUXILIARY)


def _day(value: object) -> date:
    if not isinstance(value, datetime):
        raise TypeError(f"request row has no _time: {value!r}")
    return history.today(value)


def request_facts(rows: Iterable[Row]) -> list[RequestFact]:
    """The rows as facts; a count that is not a whole number from 0 to MAX_COUNT is dropped (the
    rollup counts rows, so none is)."""
    out = []
    for row in rows:
        n = row.get("_value")
        if not isinstance(n, int | float) or not 0 <= n <= MAX_COUNT:
            continue
        out.append(
            RequestFact(
                day=_day(row.get("_time")),
                tags=tuple(_request_tag(row, d) for d in REQUEST_DIMENSIONS),
                n=int(n),
            )
        )
    return out


def _request_facts_from(first: date, rows: Iterable[Row]) -> list[RequestFact]:
    """The rows' facts, one of a day before `first` counted on `first`."""
    return [
        f if f.day >= first else f.model_copy(update={"day": first})
        for f in request_facts(rows)
    ]


def same_names(
    facts: HistoryFacts, counts: RequestCounts | None
) -> tuple[HistoryFacts, RequestCounts | None]:
    """The two with one set of tag values kept apart on each crowded day, so a row's spend and
    its requests are of the same points: each side is read on its own, and can hold the day whole
    or by an earlier set (history_core_service.DayNames)."""
    if counts is None:
        return facts, counts
    crowded = [
        day
        for day in {*facts.names, *counts.names}
        if facts.names.get(day) != counts.names.get(day)
    ]
    if not crowded:
        return facts, counts
    days = dict(facts.days)
    for day in crowded:
        if day in counts.names and day in days:
            days[day] = history.fold_names(days[day], counts.names[day])
    folded = [
        fact.model_copy(
            update={"tags": history.folded_tags(fact.tags, facts.names[fact.day])}
        )
        if fact.day in crowded and fact.day in facts.names
        else fact
        for fact in counts.facts
    ]
    return facts.model_copy(update={"days": days}), counts._replace(facts=folded)


def request_counts(
    facts: Sequence[RequestFact],
    period: Period,
    filters: Filters,
    by: HistoryDimension,
    then: HistoryDimension | None,
) -> dict[Key, int]:
    """The period's requests per value of `by` (and pair with `then`), under the filters."""
    match = [
        (REQUEST_DIMENSIONS.index(d), frozenset(values))
        for d, values in filters.items()
        if tuple(values)
    ]
    first = REQUEST_DIMENSIONS.index(by)
    second = None if then is None else REQUEST_DIMENSIONS.index(then)
    out: dict[Key, int] = {}
    for fact in facts:
        if not period.first <= fact.day <= period.last:
            continue
        if not all(fact.tags[i] in ok for i, ok in match):
            continue
        key = (fact.tags[first], None if second is None else fact.tags[second])
        out[key] = out.get(key, 0) + fact.n
    return out


def total_requests(facts: Sequence[RequestFact], period: Period) -> int:
    return sum(f.n for f in facts if period.first <= f.day <= period.last)


def daily_usd(
    facts: HistoryFacts,
    period: Period,
    filters: Filters,
    by: HistoryDimension,
    then: HistoryDimension | None,
    shown: Iterable[BreakdownRow],
) -> dict[Key, list[float | None]]:
    """Each shown row's spend per day of the period (a day it has none is 0)."""
    first = _DIMENSIONS.index(by)
    second = None if then is None else _DIMENSIONS.index(then)
    days = [
        period.first + timedelta(days=n)
        for n in range((period.last - period.first).days + 1)
    ]
    per_key: dict[Key, dict[int, list[Measures]]] = {
        (row.value, row.then): {} for row in shown
    }
    for i, day in enumerate(days):
        for fact in history.matching(facts.days.get(day, []), filters):
            key = (fact.tags[first], None if second is None else fact.tags[second])
            if key in per_key:
                per_key[key].setdefault(i, []).append(fact.measures)
    return {
        key: [history.spend(by_day.get(i, [])) for i in range(len(days))]
        for key, by_day in per_key.items()
    }


def rows(
    facts: HistoryFacts,
    period: Period,
    previous: Period,
    filters: Filters,
    by: HistoryDimension,
    then: HistoryDimension | None = None,
    requests: Sequence[RequestFact] | None = None,
) -> list[BreakdownRow]:
    """The period's figures per value of `by` (and pair with `then`), the most spent first, each
    against `previous` (when the data covers all of it) and with its requests (when `requests`
    were read). `(none)` is a row of its own, and so is a name with nothing but requests, or with
    figures in `previous` alone: the rows add up to the totals of both periods."""
    compared = history.comparable(previous)
    before = (
        {
            (line.value, line.then): line.measures
            for line in history.breakdown(facts, previous, filters, by, then)
        }
        if compared
        else {}
    )
    counted = requests is not None
    now_counts = (
        {} if requests is None else request_counts(requests, period, filters, by, then)
    )
    then_counts = (
        request_counts(requests, previous, filters, by, then)
        if requests is not None and compared
        else {}
    )
    current = {
        (line.value, line.then): line.measures
        for line in history.breakdown(facts, period, filters, by, then)
    }
    names = dict.fromkeys((*current, *now_counts, *before, *then_counts))
    found = [
        BreakdownRow(
            value=key[0],
            then=key[1],
            measures=current.get(key, Measures()),
            previous=before.get(key, Measures()) if compared else None,
            requests=now_counts.get(key, 0) if counted else None,
            previous_requests=(
                then_counts.get(key, 0) if counted and compared else None
            ),
        )
        for key in names
    ]
    return sort_rows(found, BreakdownSort.USD)


def _spend_change(row: BreakdownRow) -> float | None:
    if row.previous is None:
        return None
    return history.change(row.measures.usd, row.previous.usd).delta


def _figure(row: BreakdownRow, sort: BreakdownSort) -> float | None:
    m = row.measures
    match sort:
        case BreakdownSort.USD:
            return m.usd
        case BreakdownSort.CHANGE:
            return _spend_change(row)
        case BreakdownSort.TOKENS:
            return None if m.tokens is None else float(m.tokens)
        case BreakdownSort.SESSIONS:
            return None if m.sessions is None else float(m.sessions)
        case BreakdownSort.REQUESTS:
            return None if row.requests is None else float(row.requests)
        case BreakdownSort.LINES:
            return None if m.lines_added is None else float(m.lines_added)
        case _:
            return None if m.commits is None else float(m.commits)


def sort_rows(rows: Sequence[BreakdownRow], sort: BreakdownSort) -> list[BreakdownRow]:
    """The rows by name (A to Z), or by a figure: the largest first, an unknown one last, ties by
    name."""
    if sort is BreakdownSort.NAME:
        return sorted(
            rows, key=lambda r: (r.value.casefold(), (r.then or "").casefold())
        )

    def key(row: BreakdownRow) -> tuple[bool, float, str, str]:
        value = _figure(row, sort)
        return value is None, -(value or 0.0), row.value, row.then or ""

    return sorted(rows, key=key)


def _added(counts: Iterable[int | None]) -> int | None:
    known = list(counts)
    numbers = [n for n in known if n is not None]
    return sum(numbers) if len(numbers) == len(known) else None


def rest_row(rows: Sequence[BreakdownRow]) -> BreakdownRow:
    """The rows past TABLE_ROWS as one, named by how many they are."""
    before = [r.previous for r in rows if r.previous is not None]
    return BreakdownRow(
        value=f"{len(rows):,} more",
        measures=history.add_measures(r.measures for r in rows),
        previous=history.add_measures(before) if len(before) == len(rows) else None,
        requests=_added(r.requests for r in rows),
        previous_requests=_added(r.previous_requests for r in rows),
    )


def share(
    rows: Sequence[BreakdownRow], shown: int = SHARE_SHOWN
) -> list[tuple[str, float | None]]:
    """The largest spends by name (a pair as "a · b"), the rest summed as one, named apart from
    them (merged_label), in the order the rows rank by spend. A row that spent nothing has no
    share; one whose spend is unknown makes the rest's unknown when it falls there."""
    ranked = [r for r in sort_rows(rows, BreakdownSort.USD) if r.measures.usd != 0]
    named = [
        (r.value if r.then is None else f"{r.value} · {r.then}", r.measures.usd)
        for r in ranked[:shown]
    ]
    rest = ranked[shown:]
    if rest:
        label = merged_label({name for name, _ in named}, len(rest))
        named.append((label, history.spend(r.measures for r in rest)))
    return named


def next_dimension(by: HistoryDimension, filters: Filters) -> HistoryDimension | None:
    """The dimension a drill-down from `by` splits by next: the first of DRILL_ORDER neither
    filtered nor `by`; None when every other one is filtered."""
    used = {d for d, values in filters.items() if tuple(values)}
    return next((d for d in DRILL_ORDER if d is not by and d not in used), None)


# ---- the monthly report ------------------------------------------------------------------------


def parse_month(text: str) -> date | None:
    """A `YYYY-MM` path segment as the month's first day; None when it is not one."""
    found = _MONTH.fullmatch(text)
    if found is None:
        return None
    year, month = int(found[1]), int(found[2])
    if not 1 <= month <= 12 or year < 1:
        return None
    return date(year, month, 1)


def month_end(month: date) -> date:
    return month.replace(day=calendar.monthrange(month.year, month.month)[1])


def month_before(month: date) -> date:
    return (month - timedelta(days=1)).replace(day=1)


def month_after(month: date) -> date:
    return month_end(month) + timedelta(days=1)


def first_month() -> date:
    """The month the data starts in."""
    return history.first_day().replace(day=1)


def month_period(month: date, today: date) -> Period:
    """The month's days, to today in the current month. Only for a month that has started."""
    return Period(first=month, last=min(month_end(month), today))


def report_previous(period: Period) -> Period:
    """The days a month's report compares with: earlier_month, as Trends and Breakdowns compare
    this month and last month."""
    return earlier_month(period)


def oldest_read(facts: HistoryFacts, counts: RequestCounts | None) -> datetime:
    """The history's read time, or that of the requests beside it when an earlier read's are
    older."""
    if counts is None or not counts.stale:
        return facts.read_at
    return min(facts.read_at, counts.read_at)


def any_stale(facts: HistoryFacts, counts: RequestCounts | None) -> bool:
    """Whether some of a page's figures, its requests included, are an earlier read's."""
    return facts.stale or (counts is not None and counts.stale)


def _day_totals(facts: HistoryFacts, period: Period) -> dict[date, Measures]:
    return {
        day: history.add_measures(f.measures for f in day_facts)
        for day, day_facts in sorted(facts.days.items())
        if period.first <= day <= period.last
    }


def busiest(days: dict[date, Measures], count: int = REPORT_TOP) -> list[date]:
    """The days that spent the most, the most first (an unknown spend last, ties by day)."""
    spent = [d for d, m in days.items() if m.usd is None or m.usd > 0]
    return sorted(spent, key=lambda d: (days[d].usd is None, -(days[d].usd or 0), d))[
        :count
    ]


def top_lines(
    facts: HistoryFacts, period: Period, dimension: HistoryDimension
) -> list[BreakdownLine]:
    """The values that spent the most, the most first. One that spent nothing is not listed, as
    with the days: sessions, lines and commits name no model, so they make a `(none)` of $0."""
    lines = history.breakdown(facts, period, {}, dimension)
    return [n for n in lines if n.measures.usd is None or n.measures.usd > 0][
        :REPORT_TOP
    ]


def _earlier(held: RequestCounts | None) -> RequestCounts | None:
    """What a failed read answers: the counts held, marked as an earlier read's."""
    return None if held is None else held._replace(stale=True)


def _report(
    month: date, period: Period, facts: HistoryFacts, counts: RequestCounts | None
) -> ReportFigures:
    """The month's report over `period`, from the figures read."""
    facts, counts = same_names(facts, counts)
    previous = report_previous(period)
    compared = history.comparable(previous)
    return ReportFigures(
        month=month,
        period=period,
        coverage=history.coverage(period),
        totals=history.totals(facts, period, {}),
        previous=previous,
        previous_totals=history.totals(facts, previous, {}) if compared else None,
        requests=None if counts is None else total_requests(counts.facts, period),
        previous_requests=(
            total_requests(counts.facts, previous)
            if counts is not None and compared
            else None
        ),
        saved=tokens.saved_at_least(tokens.models(facts, period, {})),
        previous_saved=(
            tokens.saved_at_least(tokens.models(facts, previous, {}))
            if compared
            else None
        ),
        top={d: top_lines(facts, period, d) for d in REPORT_DIMENSIONS},
        days=_day_totals(facts, period),
        read_at=oldest_read(facts, counts),
        stale=any_stale(facts, counts),
    )


class BreakdownsCoreService:
    """Holds the rollup's request counts per span of days (REQUESTS_TTL each, the REQUESTS_HELD
    latest), and builds the monthly report from them and the history. One read runs at a time; a
    call that waited while a read of its span failed shares the failure, so waiting calls never add a hanging
    store's timeouts up."""

    def __init__(self) -> None:
        self._held: dict[tuple[date, date], RequestCounts] = {}
        self._lock = asyncio.Lock()
        # How many reads have failed, and the last failure of each span, by its number.
        self._failures = 0
        self._failed: dict[tuple[date, date], int] = {}

    async def requests(
        self, period: Period, now: datetime | None = None, *, read: bool = True
    ) -> RequestCounts | None:
        """The requests counted over the period's days that have data. When the store cannot be
        read, or with `read` off (the caller's other read has just failed), the counts held for the span, `stale`; None when none are (a page then shows no
        count). A rollup row is a whole day, so the first day with data is read whole: its few
        requests before DATA_FLOOR, untagged test traffic, count under (none). Where the rollup's
        days are another zone's than DEFAULT_TIMEZONE, the one holding the first day's start
        begins before it: its requests count on the first day."""
        now = now or utc_now()
        first = max(period.first, history.first_day())
        last = min(period.last, history.today(now))
        if first > last:
            return RequestCounts([], now, stale=False)
        key = (first, last)
        failures = self._failures
        async with self._lock:
            held = self._held.get(key)
            if held is not None and now - held.read_at < REQUESTS_TTL:
                return held
            if not read or self._failed.get(key, 0) > failures:
                return _earlier(held)
            try:
                facts, names = await self._read(first, last, now)
            except STORE_ERRORS:
                self._failures += 1
                self._failed.pop(key, None)
                self._failed[key] = self._failures
                while len(self._failed) > REQUESTS_HELD:
                    del self._failed[next(iter(self._failed))]
                return _earlier(held)
            counts = RequestCounts(facts, now, stale=False, names=names)
            self._held[key] = counts
            while len(self._held) > REQUESTS_HELD:
                self._held.pop(next(iter(self._held)))
            return counts

    async def _read(
        self, first: date, last: date, now: datetime
    ) -> tuple[list[RequestFact], dict[date, Names]]:
        """The days' requests, each day of at most DAY_FACTS_MAX facts, and the crowded ones'
        kept tag values."""
        facts, crowded = await self._read_days(first, last, {})
        if not crowded:
            return facts, {}
        facts = [f for f in facts if f.day not in crowded]
        names: dict[date, Names] = {}
        for day in crowded:
            found, names[day] = await self._read_crowded(day, now)
            facts += found
        return facts, names

    async def _read_crowded(
        self, day: date, now: datetime
    ) -> tuple[list[RequestFact], Names]:
        """A crowded day's requests by the values its points are kept by: those held, or, once
        they make too many combinations, new ones."""
        held = history.history_core_service.day_names
        for _ in range(2):
            names = await held.of(day, now)
            facts, past = await self._read_days(day, day, history.keep_params(names))
            if not past:
                return facts, names
            held.drop(day)
        raise ConnectionError("a day's tag values grew faster than its reads")

    async def _read_days(
        self, first: date, last: date, keep: Mapping[str, object]
    ) -> tuple[list[RequestFact], list[date]]:
        """The days' requests, and the days with more than DAY_FACTS_MAX facts, which are not all
        there."""
        rows = await store.query(
            Q_REQUEST_DAYS,
            {
                "start": history.rollup_start(first),
                "stop": history.day_start(last + timedelta(days=1)),
                **keep,
            },
        )
        facts = await asyncio.to_thread(_request_facts_from, first, rows)
        sizes = Counter(f.day for f in facts)
        return facts, sorted(d for d, n in sizes.items() if n > history.DAY_FACTS_MAX)

    async def report(self, month: date, now: datetime | None = None) -> ReportFigures:
        """The month's report (to today in the current month), against the same days of the
        month before (report_previous). Raises HistoryUnavailableError when the history cannot be
        read."""
        now = now or utc_now()
        period = month_period(month, history.today(now))
        span = Period(first=report_previous(period).first, last=period.last)
        facts = await history.history_core_service.facts(span, now)
        counts = await self.requests(span, now, read=not facts.stale)
        # Off the event loop: a crowded month's figures take seconds to add up.
        return await asyncio.to_thread(_report, month, period, facts, counts)


breakdowns_core_service = BreakdownsCoreService()
