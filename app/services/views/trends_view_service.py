"""The Trends page's web seam: resolve the viewer's range and filters, read the history, and
shape the figures, the comparison with the previous period and the daily chart.

Every choice lives in the URL (`range`, `from`, `to`, `measure`, `group`, `stack` and one
parameter per filter dimension, repeated per value), so a view can be bookmarked, shared and gone
back to. Each link on the page is the current URL with one choice changed."""

import asyncio
import calendar
from collections.abc import Callable, Mapping
from datetime import date, datetime
from urllib.parse import urlencode

from starlette.requests import Request

from app.core.config import settings
from app.models.enum_model import (
    Coverage,
    HistoryDimension,
    RangePreset,
    StackBy,
    TrendGroup,
    TrendMeasure,
)
from app.schemas.history_schema import (
    DEFAULT_RANGE,
    DayPoint,
    HistoryChoice,
    HistoryFacts,
    HourGrid,
    Measures,
    Period,
    Series,
)
from app.schemas.trends_schema import (
    COUNT,
    PERCENT,
    USD,
    CustomRange,
    FilterChip,
    FilterGroup,
    Heatmap,
    HiddenField,
    LinkOption,
    PulseRow,
    StatCard,
    TokensView,
    TokenTable,
    TokenTableRow,
    TrendsUnavailable,
    TrendsView,
)
from app.services.core import history_core_service as history
from app.services.core import token_figures_core_service as tokens
from app.services.core.history_core_service import (
    HOURLY_REACH_DAYS,
    HistoryUnavailableError,
)
from app.services.core.trends_core_service import (
    AVERAGE_DAYS,
    buckets,
    chart_parts,
    clean_filters,
    day_label,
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
from app.services.views.chart_view_service import ChartViewService, Column, Day

# What the Trends router takes from this seam.
__all__ = ["DEFAULT_RANGE", "HistoryChoice", "TrendsViewService"]

RANGE_LABELS: Mapping[RangePreset, str] = {
    RangePreset.D7: "7d",
    RangePreset.D30: "30d",
    RangePreset.D90: "90d",
    RangePreset.MTD: "month",
    RangePreset.LAST_MONTH: "last month",
    RangePreset.ALL: "all",
}
MEASURE_LABELS: Mapping[TrendMeasure, str] = {
    TrendMeasure.USD: "spend",
    TrendMeasure.TOKENS: "tokens",
    TrendMeasure.SESSIONS: "sessions",
}
# The URL parameter of each filter dimension is its value (`repo`, `host`, ...).
FILTER_DIMENSIONS = tuple(HistoryDimension)
# The dimensions in the filter menu; repo, the one filtered most, has its own row on the page.
MENU_DIMENSIONS = tuple(d for d in HistoryDimension if d is not HistoryDimension.REPO)


GROUP_LABELS: Mapping[TrendGroup, str] = {
    TrendGroup.DAY: "day",
    TrendGroup.WEEK: "week",
    TrendGroup.MONTH: "month",
}
STACK_LABELS: Mapping[StackBy, str] = {
    StackBy.PARTS: "type",
    StackBy.MODEL: "model",
    StackBy.REPO: "repo",
    StackBy.HOST: "host",
    StackBy.USER: "user",
}


def query(choice: HistoryChoice) -> list[tuple[str, str]]:
    """The choice as URL query parameters (defaults left out, filters in dimension order)."""
    params: list[tuple[str, str]] = []
    if choice.range is not DEFAULT_RANGE:
        params.append(("range", choice.range.value))
    if choice.range is RangePreset.CUSTOM:
        if choice.first is not None:
            params.append(("from", choice.first.isoformat()))
        if choice.last is not None:
            params.append(("to", choice.last.isoformat()))
    if choice.measure is not TrendMeasure.USD:
        params.append(("measure", choice.measure.value))
    if choice.group is not TrendGroup.DAY:
        params.append(("group", choice.group.value))
    if choice.stack is not StackBy.PARTS:
        params.append(("stack", choice.stack.value))
    for dimension in FILTER_DIMENSIONS:
        params.extend((dimension.value, v) for v in choice.filters.get(dimension, ()))
    return params


def page_url(request: Request, choice: HistoryChoice) -> str:
    path = request.url_for("web.trends").path
    params = query(choice)
    return f"{path}?{urlencode(params)}" if params else path


# A history page's URL for a choice: each control links to the page it sits on.
Link = Callable[[HistoryChoice], str]


def trends_link(request: Request) -> Link:
    return lambda choice: page_url(request, choice)


def _with_filter(
    choice: HistoryChoice, dimension: HistoryDimension, value: str, on: bool
) -> HistoryChoice:
    current = choice.filters.get(dimension, ())
    values = (*current, value) if on else tuple(v for v in current if v != value)
    filters = {d: v for d, v in choice.filters.items() if d is not dimension}
    if values:
        filters[dimension] = values
    return choice._replace(filters=filters)


# The metrics where more is worse: what usage costs. More sessions, lines or commits is more
# work done.
COSTS = frozenset({"spend", "tokens"})


def trend(change: float | None, metric: str) -> str:
    """Whether a change is good, bad or too small to call (under half a percent)."""
    if change is None or abs(change) < 0.5:
        return "flat"
    worse = change > 0 if metric in COSTS else change < 0
    return "bad" if worse else "good"


def _card(
    metric: str,
    label: str,
    unit: str,
    current: float | None,
    previous: Measures | None,
    field: str,
) -> StatCard:
    before = None if previous is None else figure(previous, field)
    delta = history.change(current, before)
    note = "nothing to compare" if previous is None else ""
    return StatCard(
        metric=metric,
        label=label,
        value=current,
        unit=unit,
        previous=before,
        change=delta.percent,
        trend=trend(delta.percent, metric),
        note=note,
    )


def stats(totals: Measures, previous: Measures | None) -> list[StatCard]:
    return [
        _card("spend", "spend", USD, figure(totals, "usd"), previous, "usd"),
        _card("tokens", "tokens", COUNT, figure(totals, "tokens"), previous, "tokens"),
        _card(
            "sessions",
            "sessions",
            COUNT,
            figure(totals, "sessions"),
            previous,
            "sessions",
        ),
        _card(
            "lines",
            "lines added",
            COUNT,
            figure(totals, "lines_added"),
            previous,
            "lines_added",
        ),
        _card(
            "commits", "commits", COUNT, figure(totals, "commits"), previous, "commits"
        ),
    ]


def _bucket_labels(start: date, group: TrendGroup) -> tuple[str, str]:
    """A bar's axis label and its tooltip label."""
    match group:
        case TrendGroup.WEEK:
            return day_label(start), f"week of {day_label(start)}"
        case TrendGroup.MONTH:
            name = calendar.month_name[start.month]
            return calendar.month_abbr[start.month], f"{name} {start.year}"
        case _:
            return day_label(
                start
            ), f"{calendar.day_abbr[start.weekday()]} {day_label(start)}"


def bar_columns(
    points: list[DayPoint],
    values: list[dict[str, float | None]],
    group: TrendGroup,
    today: date,
) -> list[Column]:
    """One column per day, week or month: each part summed over its days."""
    columns = []
    for bucket in buckets(points, values, group, today):
        label, title = _bucket_labels(bucket.start, group)
        columns.append(
            Column(
                label=label, title=title, values=bucket.values, partial=bucket.partial
            )
        )
    return columns


def compare_label(previous: Period) -> str:
    """What the figures are compared with, or why with nothing."""
    if history.comparable(previous):
        return f"vs {span_label(previous)}"
    start = history.first_day()
    return f"nothing to compare: the data starts {day_label(start)}, {start.year}"


def _pulse(
    facts: HistoryFacts,
    filters: Mapping[HistoryDimension, tuple[str, ...]],
    today: date,
) -> list[PulseRow]:
    """This week (Monday to today) against the same days last week, and this month so far
    against the same days last month."""
    rows = pulse_periods(today)
    out = []
    for label, current, before in rows:
        compared = history.comparable(before)
        previous = history.totals(facts, before, filters) if compared else None
        out.append(
            PulseRow(
                label=label,
                span=(
                    f"{span_label(current)}{' ' if compared else ' · '}"
                    f"{compare_label(before)}"
                ),
                figures=stats(history.totals(facts, current, filters), previous),
            )
        )
    return out


def _calendar(
    request: Request,
    choice: HistoryChoice,
    points: list[DayPoint],
) -> Heatmap:
    """The period's days as a calendar, shaded by the measure; a day opens the page on that day
    alone."""
    days = [
        Day(
            day=p.day,
            value=measure_value(p.measures, choice.measure),
            title=f"{calendar.day_abbr[p.day.weekday()]} {day_label(p.day)}",
            url=page_url(
                request,
                choice._replace(
                    range=RangePreset.CUSTOM,
                    first=p.day,
                    last=p.day,
                    group=TrendGroup.DAY,
                ),
            ),
            has_data=p.has_data,
        )
        for p in points
    ]
    unit = USD if choice.measure is TrendMeasure.USD else COUNT
    return ChartViewService.calendar(days, unit)


def repo_filter(
    link: Link, choice: HistoryChoice, facts: HistoryFacts, period: Period
) -> FilterGroup | None:
    """The repo filter, shown on the page itself: "all" (no repo filter) first, then each repo
    as in `filter_groups`, each a link that adds it to the chosen repos or takes it out."""
    groups = filter_groups(link, choice, facts, period, (HistoryDimension.REPO,))
    if not groups:
        return None
    every = LinkOption(
        label="all",
        url=link(_without(choice, HistoryDimension.REPO)),
        selected=HistoryDimension.REPO not in choice.filters,
    )
    return groups[0].model_copy(update={"values": [every, *groups[0].values]})


def _without(choice: HistoryChoice, dimension: HistoryDimension) -> HistoryChoice:
    return choice._replace(
        filters={d: v for d, v in choice.filters.items() if d is not dimension}
    )


def filter_groups(
    link: Link,
    choice: HistoryChoice,
    facts: HistoryFacts,
    period: Period,
    dimensions: tuple[HistoryDimension, ...] = MENU_DIMENSIONS,
) -> list[FilterGroup]:
    """Each dimension's menu: its values as history.filter_values offers them, each a link that
    adds it to the chosen ones or takes it out."""
    groups = []
    offered = history.filter_values(facts, period, choice.filters, dimensions)
    for dimension, shown in offered.items():
        chosen = choice.filters.get(dimension, ())
        groups.append(
            FilterGroup(
                dimension=dimension.value,
                values=[
                    LinkOption(
                        label=value,
                        url=link(
                            _with_filter(choice, dimension, value, value not in chosen)
                        ),
                        selected=value in chosen,
                    )
                    for value in shown
                ],
            )
        )
    return groups


def custom_range(
    action: str,
    choice: HistoryChoice,
    period: Period,
    today: date,
    keep: list[tuple[str, str]] | None = None,
) -> CustomRange:
    """The custom-range form posting to `action`, carrying the measure, the filters and `keep`
    (the page's own other choices)."""
    kept = HistoryChoice(measure=choice.measure, filters=choice.filters)
    return CustomRange(
        action=action,
        first=period.first,
        last=period.last,
        earliest=history.first_day(),
        latest=today,
        hidden=[
            HiddenField(name=name, value=value)
            for name, value in [
                ("range", RangePreset.CUSTOM.value),
                *query(kept),
                *(keep or []),
            ]
        ],
    )


def range_options(link: Link, choice: HistoryChoice) -> list[LinkOption]:
    """The range presets, each a link to the page with it chosen."""
    return [
        LinkOption(
            label=label,
            url=link(choice._replace(range=preset, first=None, last=None)),
            selected=choice.range is preset,
        )
        for preset, label in RANGE_LABELS.items()
    ]


def chips(link: Link, choice: HistoryChoice) -> list[FilterChip]:
    """Each chosen filter value, with the link that removes it."""
    return [
        FilterChip(
            dimension=dimension.value,
            value=value,
            remove_url=link(_with_filter(choice, dimension, value, False)),
        )
        for dimension in FILTER_DIMENSIONS
        for value in choice.filters.get(dimension, ())
    ]


def coverage_note(coverage: Coverage) -> str:
    start = day_label(history.first_day())
    if coverage is Coverage.NONE:
        return f"No data in this range: it starts {start}, {history.first_day().year}."
    if coverage is Coverage.PARTIAL:
        return f"Data starts {start}; earlier days are empty."
    return ""


def _options(
    request: Request, choice: HistoryChoice
) -> tuple[list[LinkOption], list[LinkOption], list[LinkOption], list[LinkOption]]:
    """The range, measure, group and stack choices, each a link to the page with it chosen."""
    ranges = range_options(trends_link(request), choice)
    measures = [
        LinkOption(
            label=label,
            url=page_url(request, choice._replace(measure=measure)),
            selected=choice.measure is measure,
        )
        for measure, label in MEASURE_LABELS.items()
    ]
    groups = [
        LinkOption(
            label=label,
            url=page_url(request, choice._replace(group=group)),
            selected=choice.group is group,
        )
        for group, label in GROUP_LABELS.items()
    ]
    stacks = [
        LinkOption(
            label=label,
            url=page_url(request, choice._replace(stack=stack)),
            selected=choice.stack is stack,
        )
        for stack, label in STACK_LABELS.items()
    ]
    return ranges, measures, groups, stacks


def _hours_note(grid: HourGrid | None) -> str:
    if grid is None:
        return "The hours could not be read from the usage database just now."
    reach = f", last {HOURLY_REACH_DAYS} days" if grid.clipped else ""
    city = settings.default_timezone.rsplit("/", 1)[-1].replace("_", " ")
    return f"Spend by hour of the week, {city} time{reach}."


def _hours_held_at(grid: HourGrid | None, now: datetime) -> datetime | None:
    """When the hours shown were read, when they are an earlier read's because a new one failed."""
    if grid is None or not history.hours_overdue(grid, now):
        return None
    return grid.read_at


# The tokens view's tables: one per dimension, in this order.
TOKEN_TABLES = (
    (HistoryDimension.REPO, "tokens by repo"),
    (HistoryDimension.MODEL, "tokens by model"),
    (HistoryDimension.HOST, "tokens by host"),
)
TOKEN_CARDS = (
    ("input_tokens", "input"),
    ("output_tokens", "output"),
    ("cache_read_tokens", "cache read"),
    ("cache_write_tokens", "cache write"),
)
SAVED_SERIES = Series("saved", "saved by caching, at least", "seg-1")
PER_DOLLAR_SERIES = Series("per_dollar", "tokens per $", "seg-3")


def figure_card(
    metric: str,
    label: str,
    unit: str,
    current: float | None,
    previous: float | None,
    compared: bool,
) -> StatCard:
    """A card for a figure computed from the totals (not a field of them)."""
    delta = history.change(current, previous)
    return StatCard(
        metric=metric,
        label=label,
        value=current,
        unit=unit,
        previous=previous,
        change=delta.percent,
        trend=trend(delta.percent, metric),
        note="" if compared else "nothing to compare",
    )


def _token_cards(
    totals: Measures,
    previous: Measures | None,
    saved: float | None,
    saved_before: float | None,
) -> list[StatCard]:
    def before(f: Callable[[Measures], float | None]) -> float | None:
        return None if previous is None else f(previous)

    compared = previous is not None
    cards = [
        _card("tokens", label, COUNT, figure(totals, field), previous, field)
        for field, label in TOKEN_CARDS
    ]
    cards += [
        figure_card(
            "cache",
            "cache hit rate",
            PERCENT,
            tokens.hit_rate(totals),
            before(tokens.hit_rate),
            compared,
        ),
        figure_card(
            "cache",
            "saved by caching, at least",
            USD,
            saved,
            saved_before if compared else None,
            compared,
        ),
        figure_card(
            "value",
            "tokens per $",
            COUNT,
            tokens.per_dollar(totals),
            before(tokens.per_dollar),
            compared,
        ),
        figure_card(
            "value",
            "output per session",
            COUNT,
            tokens.output_per_session(totals),
            before(tokens.output_per_session),
            compared,
        ),
    ]
    return cards


def _tokens_view(
    request: Request,
    choice: HistoryChoice,
    facts: HistoryFacts,
    period: Period,
    previous: Period,
    totals: Measures,
    previous_totals: Measures | None,
    today: date,
) -> TokensView:
    filters = dict(choice.filters)
    token_bars = tokens.bars(facts, period, filters, choice.group, today)
    columns = [(bar, *_bucket_labels(bar.start, choice.group)) for bar in token_bars]
    return TokensView(
        cards=_token_cards(
            totals,
            previous_totals,
            tokens.saved_at_least(tokens.models(facts, period, filters)),
            None
            if previous_totals is None
            else tokens.saved_at_least(tokens.models(facts, previous, filters)),
        ),
        saved_chart=ChartViewService.bar_chart(
            [
                Column(label, title, {SAVED_SERIES.key: bar.saved}, bar.partial)
                for bar, label, title in columns
            ],
            [SAVED_SERIES],
            USD,
        ),
        per_dollar_chart=ChartViewService.bar_chart(
            [
                Column(
                    label,
                    title,
                    {PER_DOLLAR_SERIES.key: tokens.per_dollar(bar.totals)},
                    bar.partial,
                )
                for bar, label, title in columns
            ],
            [PER_DOLLAR_SERIES],
            COUNT,
        ).model_copy(update={"empty": True} if totals.tokens == 0 else {}),
        table_rows=tokens.TABLE_ROWS,
        tables=[
            TokenTable(
                title=title,
                rows=[
                    TokenTableRow(
                        value=row.value,
                        filter_url=(
                            page_url(
                                request,
                                choice._replace(
                                    filters={**choice.filters, dimension: (row.value,)}
                                ),
                            )
                            if history.filterable(row.value)
                            else ""
                        ),
                        tokens=tokens.all_tokens(row.totals),
                        input_tokens=row.totals.input_tokens,
                        output_tokens=row.totals.output_tokens,
                        cache_read_tokens=row.totals.cache_read_tokens,
                        cache_write_tokens=row.totals.cache_write_tokens,
                        hit_rate=tokens.hit_rate(row.totals),
                        usd=row.totals.usd,
                        spark=ChartViewService.spark(row.daily),
                    )
                    for row in tokens.table(facts, period, filters, dimension)
                ],
            )
            for dimension, title in TOKEN_TABLES
        ],
    )


class TrendsViewService:
    @staticmethod
    async def page(
        request: Request, choice: HistoryChoice, now: datetime | None = None
    ) -> TrendsView | TrendsUnavailable:
        # The filters as the URL gave them: each value once, blanks and over-long ones dropped.
        choice = choice._replace(filters=clean_filters(choice.filters))
        now = now or utc_now()
        today = history.today(now)
        period = resolve(choice, today)
        previous = earlier_period(choice, period)
        pulse = pulse_span(today)
        span = Period(
            first=min(previous.first, pulse.first), last=max(period.last, pulse.last)
        )
        filters = dict(choice.filters)
        try:
            facts = await history.history_core_service.facts(span, now)
        except HistoryUnavailableError as e:
            return TrendsUnavailable(reason=str(e))
        try:
            grid: HourGrid | None = await history.history_core_service.hourly(
                period, filters, now, read=not facts.stale
            )
        except HistoryUnavailableError:
            grid = None
        # Off the event loop: half a year of days takes seconds to add up.
        return await asyncio.to_thread(
            _view, request, choice, period, previous, facts, grid, now
        )


def _view(
    request: Request,
    choice: HistoryChoice,
    period: Period,
    previous: Period,
    facts: HistoryFacts,
    grid: HourGrid | None,
    now: datetime,
) -> TrendsView:
    """The page for `choice` from what was read."""
    today = history.today(now)
    filters = dict(choice.filters)
    previous_totals = (
        history.totals(facts, previous, filters)
        if history.comparable(previous)
        else None
    )
    totals = history.totals(facts, period, filters)
    points, series, values = chart_parts(facts, period, choice)
    unit = USD if choice.measure is TrendMeasure.USD else COUNT
    daily_bars = choice.group is TrendGroup.DAY
    ranges, measures, groups, stacks = _options(request, choice)
    link = trends_link(request)
    hour_values = (
        {} if grid is None else {(c.weekday, c.hour): c.usd for c in grid.cells}
    )
    return TrendsView(
        period_label=span_label(period),
        compare_label=compare_label(previous),
        coverage_note=coverage_note(history.coverage(period)),
        range_options=ranges,
        custom=custom_range(request.url_for("web.trends").path, choice, period, today),
        chips=chips(link, choice),
        clear_url=page_url(request, choice._replace(filters={})),
        repo_filter=repo_filter(link, choice, facts, period),
        filter_groups=filter_groups(link, choice, facts, period),
        filters_open=any(d in choice.filters for d in MENU_DIMENSIONS),
        stats=stats(totals, previous_totals),
        run_rate=(
            history.month_run_rate(totals.usd, now)
            if choice.range is RangePreset.MTD
            else None
        ),
        measure_options=measures,
        group_options=groups,
        stack_options=stacks,
        chart_title=(
            f"{MEASURE_LABELS[choice.measure]} per {GROUP_LABELS[choice.group]}"
        ),
        chart=ChartViewService.bar_chart(
            bar_columns(points, values, choice.group, today),
            series,
            unit,
            line=moving_average(points, values) if daily_bars else (),
            line_label=f"{AVERAGE_DAYS}-day average" if daily_bars else "",
        ),
        pulse=_pulse(facts, filters, today),
        calendar_title=f"{MEASURE_LABELS[choice.measure]} by day",
        calendar=_calendar(request, choice, points),
        hours=ChartViewService.hour_grid(hour_values, USD),
        hours_note=_hours_note(grid),
        hours_held_at=_hours_held_at(grid, now),
        tokens=(
            _tokens_view(
                request,
                choice,
                facts,
                period,
                previous,
                totals,
                previous_totals,
                today,
            )
            if choice.measure is TrendMeasure.TOKENS
            else None
        ),
        read_at=facts.read_at,
        stale=facts.stale,
    )
