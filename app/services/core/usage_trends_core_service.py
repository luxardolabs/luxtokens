"""The trends read (docs/API.md, "Usage reads"): the Trends page's figures for one choice, as raw
values. It reads the history as one page view does, and computes the bars, the average and the
calendar with the page's own rules (trends_core_service)."""

import asyncio
import itertools
from collections.abc import Mapping
from datetime import date, datetime

from app.models.enum_model import (
    HistoryDimension,
    TrendGroup,
    TrendMeasure,
)
from app.schemas.history_schema import (
    HistoryChoice,
    HistoryFacts,
    HourGrid,
    Period,
    PeriodTotals,
)
from app.schemas.usage_api_schema import (
    CalendarDay,
    HourWeek,
    TrendBar,
    TrendCalendar,
    TrendCard,
    TrendCards,
    TrendPulse,
    TrendRange,
    TrendSeries,
    UsageTrends,
)
from app.services.core import history_core_service as history
from app.services.core import token_figures_core_service as token_figures
from app.services.core._usage_shared_reads import SharedRead
from app.services.core.trends_core_service import (
    AVERAGE_DAYS,
    add,
    buckets,
    chart_parts,
    earlier_period,
    figure,
    measure_value,
    moving_average,
    pulse_periods,
    pulse_span,
    resolve,
    span_label,
)
from app.services.core.usage_core_service import utc_now
from app.services.core.usage_order_core_service import shown_name

USD = "usd"
COUNT = "count"
CARD_FIELDS = {
    "spend": "usd",
    "tokens": "tokens",
    "sessions": "sessions",
    "lines_added": "lines_added",
    "commits": "commits",
}


def _card(value: float | None, before: float | None) -> TrendCard:
    return TrendCard(
        value=value,
        previous=before,
        change_percent=history.change(value, before).percent,
    )


def period_cards(now: PeriodTotals, previous: PeriodTotals | None) -> TrendCards:
    """Each total against the period before (previous null unless the data covers all of that period)."""
    out: dict[str, TrendCard] = {}
    for name, field in CARD_FIELDS.items():
        value = figure(now.totals, field)
        before = None if previous is None else figure(previous.totals, field)
        out[name] = _card(value, before)
    return TrendCards(
        **out,
        cache_hit_percent=_card(
            token_figures.hit_rate(now.totals),
            None if previous is None else token_figures.hit_rate(previous.totals),
        ),
        cache_saved_usd=_card(
            token_figures.saved_at_least(now.by_model),
            None
            if previous is None
            else token_figures.saved_at_least(previous.by_model),
        ),
    )


def period_totals(
    facts: HistoryFacts,
    period: Period,
    filters: Mapping[HistoryDimension, tuple[str, ...]],
) -> PeriodTotals:
    return PeriodTotals(
        totals=history.totals(facts, period, filters),
        by_model=token_figures.models(facts, period, filters),
    )


def _compared(
    facts: HistoryFacts,
    period: Period,
    before: Period,
    filters: Mapping[HistoryDimension, tuple[str, ...]],
) -> TrendCards:
    previous = (
        period_totals(facts, before, filters) if history.comparable(before) else None
    )
    return period_cards(period_totals(facts, period, filters), previous)


# An answer, and the month's spend so far that its run rate is worked out from.
type Worked = tuple[UsageTrends, float | None]

# Answers computed from one state of the history (HistoryFacts.version), kept until the history
# reads the store again (today's figures at most once a LIVE_TTL): a repeat read of the same
# choice is the same answer, with only its read time, its stale mark and its run rate, which run
# on the clock, brought up to date.
_HELD: dict[tuple[object, ...], Worked] = {}
HELD_ANSWERS = 64
# The answers being computed, each shared by every display that asks for it meanwhile.
_WORKED: SharedRead[tuple[object, ...], Worked] = SharedRead(0)


class UsageTrendsCoreService:
    @staticmethod
    def forget() -> None:
        """Drop the answers held: the next caller's is computed."""
        _HELD.clear()

    @staticmethod
    async def trends(choice: HistoryChoice, now: datetime | None = None) -> UsageTrends:
        """The Trends page's figures for `choice`; HistoryUnavailableError when the history
        cannot be read."""
        now = now or utc_now()
        today = history.today(now)
        period = resolve(choice, today)
        before = earlier_period(choice, period)
        pulse_days = pulse_span(today)
        span = Period(
            first=min(before.first, pulse_days.first),
            last=max(period.last, pulse_days.last),
        )
        filters = dict(choice.filters)
        month = Period(first=today.replace(day=1), last=today)
        facts = await history.history_core_service.facts(span, now)
        grid, no_hours = await history.history_core_service.hours_beside(
            facts, period, filters, now
        )
        key = (
            choice.range,
            choice.first,
            choice.last,
            choice.measure,
            choice.group,
            choice.stack,
            tuple(sorted((d.value, tuple(v)) for d, v in filters.items())),
            today,
            facts.version,
            facts.stale,
            no_hours if grid is None else grid.read_at,
        )
        held = _HELD.get(key) if facts.version else None
        if held is None:

            def add_up() -> Worked:
                return (
                    _answer(choice, today, period, before, filters, facts, grid),
                    history.totals(facts, month, filters).usd,
                )

            async def work() -> Worked:
                # Off the event loop: half a year of days takes seconds to add up.
                worked = await asyncio.to_thread(add_up)
                # Held before the shared work is done, so no caller finds neither.
                if facts.version:
                    while len(_HELD) >= HELD_ANSWERS:
                        del _HELD[next(iter(_HELD))]
                    _HELD[key] = worked
                return worked

            held = await _WORKED.get(key, work)
        answer, month_usd = held
        old_hours = grid is not None and history.hours_overdue(grid, now)
        return answer.model_copy(
            update={
                "hour_week_note": no_hours,
                "stale": facts.stale or old_hours,
                "read_at": (
                    min(facts.read_at, grid.read_at)
                    if grid is not None and old_hours
                    else facts.read_at
                ),
                # The month's spend so far carried to its end, whatever the range.
                "run_rate": history.month_run_rate(month_usd, now),
            }
        )


def _shown(value: float | None) -> float | None:
    """A figure to a hundredth of a cent: a year of days stays inside what a display takes."""
    return None if value is None else round(value, 4)


# What a display draws at the most (firmware/d1001/common/d1001/fetch_trends.yaml): the newest bars
# and calendar days. Sending more only grows the answer with the history.
BARS_SENT = 400
CALENDAR_DAYS_SENT = 420


def _offered(
    found: Mapping[HistoryDimension, list[str]],
    filters: Mapping[HistoryDimension, tuple[str, ...]],
) -> dict[HistoryDimension, list[str]]:
    """The filter values a display can send back: one too long to answer whole is left out, and
    with it a dimension that then has nothing to choose between."""
    out: dict[HistoryDimension, list[str]] = {}
    for dimension, values in found.items():
        whole = [v for v in values if shown_name(v) == v]
        if len(whole) >= 2 or (whole and filters.get(dimension)):
            out[dimension] = whole
    return out


def _answer(
    choice: HistoryChoice,
    today: date,
    period: Period,
    before: Period,
    filters: Mapping[HistoryDimension, tuple[str, ...]],
    facts: HistoryFacts,
    grid: HourGrid | None,
) -> UsageTrends:
    """The answer for `choice` from one snapshot of the history, its run rate left to the
    caller (it runs on the clock)."""
    points, series, values = chart_parts(facts, period, choice)
    daily = choice.group is TrendGroup.DAY
    grouped = buckets(points, values, choice.group, today)
    # A series is found in every bar by its key: its own name, or a short one where that is long.
    named = dict.fromkeys(
        [*(s.key for s in series), *(k for b in grouped for k in b.values)]
    )
    spare = (key for n in itertools.count() if (key := f"…{n}") not in named)
    keys = {key: key if shown_name(key) == key else next(spare) for key in named}
    bars = []
    for bucket in grouped:
        total: float | None = 0.0
        for value in bucket.values.values():
            total = add(total, value)
        bars.append(
            TrendBar(
                start=bucket.start,
                total=_shown(total),
                parts={keys[k]: _shown(v) for k, v in bucket.values.items()},
                partial=bucket.partial,
            )
        )
    hours: dict[tuple[int, int], float | None] = (
        {} if grid is None else {(c.weekday, c.hour): c.usd for c in grid.cells}
    )
    return UsageTrends(
        read_at=facts.read_at,
        stale=facts.stale,
        range=TrendRange(
            start=period.first,
            end=period.last,
            days=(period.last - period.first).days + 1,
        ),
        period_label=span_label(period),
        measure=choice.measure,
        group=choice.group,
        stack=choice.stack,
        unit=USD if choice.measure is TrendMeasure.USD else COUNT,
        filters={d: list(v) for d, v in filters.items()},
        filter_values=_offered(
            history.filter_values(facts, period, filters, HistoryDimension), filters
        ),
        cards=_compared(facts, period, before, filters),
        pulse=[
            TrendPulse(
                label=label,
                start=current.first,
                end=current.last,
                previous_start=earlier.first,
                previous_end=earlier.last,
                cards=_compared(facts, current, earlier, filters),
            )
            for label, current, earlier in pulse_periods(today)
        ],
        run_rate=None,
        series=[
            TrendSeries(key=keys[s.key], label=shown_name(s.label), color=s.color)
            for s in series
        ],
        bars=bars[-BARS_SENT:],
        avg7=[_shown(v) for v in moving_average(points, values)][-BARS_SENT:]
        if daily
        else [],
        line_label=f"{AVERAGE_DAYS}-day average" if daily else "",
        hour_week=None
        if grid is None
        else HourWeek(
            values=[
                [_shown(hours.get((d, h), 0.0)) for h in range(24)] for d in range(7)
            ],
            clipped=grid.clipped,
        ),
        calendar=TrendCalendar(
            days=[
                CalendarDay(
                    date=p.day,
                    value=_shown(measure_value(p.measures, choice.measure)),
                    has_data=p.has_data,
                )
                for p in points[-CALENDAR_DAYS_SENT:]
            ]
        ),
    )
