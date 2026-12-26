"""The Breakdowns page's web seam: the history's figures per value of one dimension (or pair of
values of two) over the viewer's range and filters, against the period before.

Every choice lives in the URL: Trends' `range`, `from`, `to` and filter parameters, then `by` (the
dimension, repo by default), `then` (a second one to split each value by) and `sort` (the column).
A row's name drills in: its value becomes a filter and the page splits by the next dimension."""

import asyncio
from collections.abc import Sequence
from datetime import date, datetime
from typing import NamedTuple
from urllib.parse import urlencode

from starlette.requests import Request

from app.models.enum_model import BreakdownSort, HistoryDimension
from app.schemas.breakdowns_schema import BreakdownRow, RequestCounts
from app.schemas.breakdowns_view_schema import (
    BreakdownsView,
    BreakdownViewRow,
    ShareRow,
    SortHead,
)
from app.schemas.history_schema import HistoryChoice, HistoryFacts, Measures, Period
from app.schemas.trends_schema import COUNT, LinkOption, StatCard, TrendsUnavailable
from app.services.core import breakdowns_core_service as breakdowns
from app.services.core import history_core_service as history
from app.services.core.history_core_service import HistoryUnavailableError
from app.services.core.trends_core_service import (
    clean_filters,
    earlier_period,
    resolve,
    span_label,
)
from app.services.core.usage_core_service import utc_now
from app.services.views import trends_view_service as trends
from app.services.views.chart_view_service import ChartViewService

DEFAULT_BY = HistoryDimension.REPO
DEFAULT_SORT = BreakdownSort.USD

# The table's columns: label, the sort it sets (None: it does not sort), and whether it holds
# figures.
COLUMNS: tuple[tuple[str, BreakdownSort | None, bool], ...] = (
    ("name", BreakdownSort.NAME, False),
    ("spend", BreakdownSort.USD, True),
    ("change", BreakdownSort.CHANGE, True),
    ("tokens", BreakdownSort.TOKENS, True),
    ("input", None, True),
    ("output", None, True),
    ("cache read", None, True),
    ("cache write", None, True),
    ("sessions", BreakdownSort.SESSIONS, True),
    ("requests", BreakdownSort.REQUESTS, True),
    ("lines added", BreakdownSort.LINES, True),
    ("lines removed", None, True),
    ("commits", BreakdownSort.COMMITS, True),
    ("by day", None, False),
)


class BreakdownChoice(NamedTuple):
    """Everything the viewer chose on the Breakdowns page."""

    history: HistoryChoice = HistoryChoice()
    by: HistoryDimension = DEFAULT_BY
    then: HistoryDimension | None = None
    sort: BreakdownSort = DEFAULT_SORT


def query(choice: BreakdownChoice) -> list[tuple[str, str]]:
    """The choice as URL query parameters, defaults left out."""
    # The page charts spend only: the history choice's measure, group and stack stay defaults.
    params = trends.query(
        HistoryChoice(
            range=choice.history.range,
            first=choice.history.first,
            last=choice.history.last,
            filters=choice.history.filters,
        )
    )
    if choice.by is not DEFAULT_BY:
        params.append(("by", choice.by.value))
    if choice.then is not None:
        params.append(("then", choice.then.value))
    if choice.sort is not DEFAULT_SORT:
        params.append(("sort", choice.sort.value))
    return params


def page_url(request: Request, choice: BreakdownChoice) -> str:
    path = request.url_for("web.breakdowns").path
    params = query(choice)
    return f"{path}?{urlencode(params)}" if params else path


def _link(request: Request, choice: BreakdownChoice) -> trends.Link:
    """The page for another history choice, keeping the split and the sort."""
    return lambda h: page_url(request, choice._replace(history=h))


def _drill(request: Request, choice: BreakdownChoice, row: BreakdownRow) -> str:
    """The page filtered to the row's value (and pair), split by the next dimension; empty when
    a name is too long to be a filter."""
    if not all(history.filterable(n) for n in (row.value, row.then or "")):
        return ""
    filters = {**choice.history.filters, choice.by: (row.value,)}
    if choice.then is not None and row.then is not None:
        filters[choice.then] = (row.then,)
    by = breakdowns.next_dimension(choice.by, filters) or choice.by
    return page_url(
        request,
        choice._replace(
            history=choice.history._replace(filters=filters), by=by, then=None
        ),
    )


def _options(
    request: Request, choice: BreakdownChoice
) -> tuple[list[LinkOption], list[LinkOption]]:
    """The dimension choices, and the second-dimension choices ("none" first; never the first
    one)."""
    by = [
        LinkOption(
            label=d.value,
            url=page_url(
                request,
                choice._replace(by=d, then=None if choice.then is d else choice.then),
            ),
            selected=choice.by is d,
        )
        for d in HistoryDimension
    ]
    then = [
        LinkOption(
            label="none",
            url=page_url(request, choice._replace(then=None)),
            selected=choice.then is None,
        ),
        *(
            LinkOption(
                label=d.value,
                url=page_url(request, choice._replace(then=d)),
                selected=choice.then is d,
            )
            for d in HistoryDimension
            if d is not choice.by
        ),
    ]
    return by, then


def _heads(request: Request, choice: BreakdownChoice) -> list[SortHead]:
    return [
        SortHead(
            label=label,
            url="" if sort is None else page_url(request, choice._replace(sort=sort)),
            selected=sort is choice.sort,
            num=num,
        )
        for label, sort, num in COLUMNS
    ]


def _row(
    row: BreakdownRow, drill_url: str = "", daily_usd: Sequence[float | None] = ()
) -> BreakdownViewRow:
    m = row.measures
    change = (
        None
        if row.previous is None
        else history.change(m.usd, row.previous.usd).percent
    )
    return BreakdownViewRow(
        value=row.value,
        then=row.then,
        drill_url=drill_url,
        usd=m.usd,
        change=change,
        trend=trends.trend(change, "spend"),
        tokens=m.tokens,
        input_tokens=m.input_tokens,
        output_tokens=m.output_tokens,
        cache_read_tokens=m.cache_read_tokens,
        cache_write_tokens=m.cache_write_tokens,
        sessions=m.sessions,
        requests=row.requests,
        lines_added=m.lines_added,
        lines_removed=m.lines_removed,
        commits=m.commits,
        spark=ChartViewService.spark(daily_usd),
    )


def _rows(
    request: Request,
    choice: BreakdownChoice,
    facts: HistoryFacts,
    period: Period,
    rows: list[BreakdownRow],
) -> list[BreakdownViewRow]:
    """The table's rows, by the chosen sort: the first TABLE_ROWS, each with its link and its
    line, then one that sums the rest, however many names the range holds."""
    ranked = breakdowns.sort_rows(rows, choice.sort)
    shown, rest = ranked[: breakdowns.TABLE_ROWS], ranked[breakdowns.TABLE_ROWS :]
    daily = breakdowns.daily_usd(
        facts, period, choice.history.filters, choice.by, choice.then, shown
    )
    drawn = [_row(r, _drill(request, choice, r), daily[r.value, r.then]) for r in shown]
    return [*drawn, _row(breakdowns.rest_row(rest))] if rest else drawn


def _share(rows: list[BreakdownRow]) -> list[ShareRow]:
    parts = breakdowns.share(rows)
    whole = history.spend(r.measures for r in rows)
    return [
        ShareRow(
            label=label,
            usd=usd,
            percent=None if usd is None or not whole else usd / whole * 100,
        )
        for label, usd in parts
    ]


def _requests_card(
    requests: RequestCounts | None,
    choice: BreakdownChoice,
    period: Period,
    previous: Period,
) -> StatCard | None:
    """The requests under the filters against the period before; None when they could not be
    read."""
    filters = choice.history.filters
    if requests is None:
        return None
    now = sum(
        breakdowns.request_counts(
            requests.facts, period, filters, HistoryDimension.HOST, None
        ).values()
    )
    compared = history.comparable(previous)
    before = (
        sum(
            breakdowns.request_counts(
                requests.facts, previous, filters, HistoryDimension.HOST, None
            ).values()
        )
        if compared
        else None
    )
    return trends.figure_card(
        "sessions",
        "requests",
        COUNT,
        float(now),
        None if before is None else float(before),
        compared,
    )


def _requests_note(requests: RequestCounts | None) -> str:
    if requests is None:
        return "Requests could not be read from the usage database just now."
    return ""


def _view(
    request: Request,
    choice: BreakdownChoice,
    today: date,
    period: Period,
    previous: Period,
    facts: HistoryFacts,
    requests: RequestCounts | None,
) -> BreakdownsView:
    """The page over `period` against `previous`, from the figures read."""
    facts, requests = breakdowns.same_names(facts, requests)
    filters = dict(choice.history.filters)
    totals = history.totals(facts, period, filters)
    previous_totals: Measures | None = (
        history.totals(facts, previous, filters)
        if history.comparable(previous)
        else None
    )
    rows = breakdowns.rows(
        facts,
        period,
        previous,
        filters,
        choice.by,
        choice.then,
        None if requests is None else requests.facts,
    )
    link = _link(request, choice)
    by_options, then_options = _options(request, choice)
    cards = trends.stats(totals, previous_totals)
    requests_card = _requests_card(requests, choice, period, previous)
    if requests_card is not None:
        cards.insert(3, requests_card)
    pair = "" if choice.then is None else f", then {choice.then.value}"
    return BreakdownsView(
        period_label=span_label(period),
        compare_label=trends.compare_label(previous),
        coverage_note=trends.coverage_note(history.coverage(period)),
        range_options=trends.range_options(link, choice.history),
        custom=trends.custom_range(
            request.url_for("web.breakdowns").path,
            choice.history,
            period,
            today,
            [p for p in query(choice) if p[0] in {"by", "then", "sort"}],
        ),
        chips=trends.chips(link, choice.history),
        clear_url=page_url(
            request, choice._replace(history=choice.history._replace(filters={}))
        ),
        repo_filter=trends.repo_filter(link, choice.history, facts, period),
        filter_groups=trends.filter_groups(link, choice.history, facts, period),
        filters_open=any(d in filters for d in trends.MENU_DIMENSIONS),
        stats=cards,
        by_options=by_options,
        then_options=then_options,
        title=f"by {choice.by.value}{pair}",
        heads=_heads(request, choice),
        rows=_rows(request, choice, facts, period, rows),
        share=_share(rows),
        requests_note=_requests_note(requests),
        read_at=breakdowns.oldest_read(facts, requests),
        stale=breakdowns.any_stale(facts, requests),
    )


class BreakdownsViewService:
    @staticmethod
    async def page(
        request: Request, choice: BreakdownChoice, now: datetime | None = None
    ) -> BreakdownsView | TrendsUnavailable:
        choice = choice._replace(
            history=choice.history._replace(
                filters=clean_filters(choice.history.filters)
            ),
            then=None if choice.then is choice.by else choice.then,
        )
        now = now or utc_now()
        today = history.today(now)
        period = resolve(choice.history, today)
        previous = earlier_period(choice.history, period)
        span = Period(first=previous.first, last=period.last)
        try:
            facts = await history.history_core_service.facts(span, now)
        except HistoryUnavailableError as e:
            return TrendsUnavailable(reason=str(e))
        requests = await breakdowns.breakdowns_core_service.requests(
            span, now, read=not facts.stale
        )
        # Off the event loop: a crowded range's figures take seconds to add up.
        return await asyncio.to_thread(
            _view, request, choice, today, period, previous, facts, requests
        )
