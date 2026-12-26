"""The monthly report's web seam: one calendar month (Chicago), linkable as /report/YYYY-MM, against
the month before: its figures, its largest repos, models and hosts, its busiest days on a calendar,
and links to the month on Trends and Breakdowns. A month before the data starts says so and shows
no figures; the current month runs to today."""

import calendar
from datetime import date, datetime, timedelta

from starlette.requests import Request

from app.models.enum_model import Coverage, HistoryDimension, RangePreset
from app.schemas.breakdowns_schema import ReportFigures
from app.schemas.breakdowns_view_schema import ReportLine, ReportTop, ReportView
from app.schemas.history_schema import HistoryChoice, Measures, Period
from app.schemas.trends_schema import (
    COUNT,
    PERCENT,
    USD,
    Heatmap,
    StatCard,
    TrendsUnavailable,
)
from app.services.core import breakdowns_core_service as breakdowns
from app.services.core import history_core_service as history
from app.services.core import token_figures_core_service as tokens
from app.services.core.history_core_service import HistoryUnavailableError
from app.services.core.trends_core_service import day_label, figure, span_label
from app.services.core.usage_core_service import utc_now
from app.services.views import breakdowns_view_service as breakdowns_view
from app.services.views import trends_view_service as trends
from app.services.views.chart_view_service import ChartViewService, Day

TOP_TITLES = {
    HistoryDimension.REPO: "top repos",
    HistoryDimension.MODEL: "top models",
    HistoryDimension.HOST: "top hosts",
}


def month_slug(month: date) -> str:
    return f"{month.year:04d}-{month.month:02d}"


def month_url(request: Request, month: date) -> str:
    return request.url_for("web.report", month=month_slug(month)).path


def answered_month(text: str, now: datetime | None = None) -> date | None:
    """The month a `YYYY-MM` path segment names, when a report answers it: from January of the
    year the data starts in to the current month. None otherwise (the router answers 404)."""
    month = breakdowns.parse_month(text)
    today = history.today(now or utc_now())
    earliest = breakdowns.first_month().replace(month=1)
    if month is None or month > today or month < earliest:
        return None
    return month


def current_month_url(request: Request, now: datetime | None = None) -> str:
    """This month's report."""
    return month_url(request, history.today(now or utc_now()).replace(day=1))


def month_title(month: date) -> str:
    return f"{calendar.month_name[month.month]} {month.year}"


def _days_choice(first: date, last: date, **filters: tuple[str, ...]) -> HistoryChoice:
    return HistoryChoice(
        range=RangePreset.CUSTOM,
        first=first,
        last=last,
        filters={HistoryDimension(d): v for d, v in filters.items()},
    )


def _month_choice(
    period: Period, today: date, **filters: tuple[str, ...]
) -> HistoryChoice:
    """The report's month on another history page. The month `today` is in is that page's "this
    month", which is compared as the report compares it from its first day on; days picked by
    hand would set the 1st alone against the day before."""
    choice = _days_choice(period.first, period.last, **filters)
    if period.first == today.replace(day=1):
        return choice._replace(range=RangePreset.MTD, first=None, last=None)
    return choice


def _per_session(m: Measures) -> float | None:
    if m.usd is None or not m.sessions:
        return None
    return m.usd / m.sessions


def _cards(r: ReportFigures) -> list[StatCard]:
    """The month's figures against the month before."""
    now, before = r.totals, r.previous_totals
    compared = before is not None

    def card(metric: str, label: str, unit: str, field: str) -> StatCard:
        return trends.figure_card(
            metric,
            label,
            unit,
            figure(now, field),
            None if before is None else figure(before, field),
            compared,
        )

    requests = trends.figure_card(
        "sessions",
        "requests",
        COUNT,
        None if r.requests is None else float(r.requests),
        None if r.previous_requests is None else float(r.previous_requests),
        compared,
    )
    if r.requests is None:
        requests.note = "could not be read just now"
    return [
        card("spend", "spend", USD, "usd"),
        card("tokens", "tokens", COUNT, "tokens"),
        requests,
        card("sessions", "sessions", COUNT, "sessions"),
        trends.figure_card(
            "spend",
            "per session",
            USD,
            _per_session(now),
            None if before is None else _per_session(before),
            compared,
        ),
        trends.figure_card(
            "cache",
            "saved by caching, at least",
            USD,
            r.saved,
            r.previous_saved,
            compared,
        ),
        trends.figure_card(
            "cache",
            "cache hit rate",
            PERCENT,
            tokens.hit_rate(now),
            None if before is None else tokens.hit_rate(before),
            compared,
        ),
        card("lines", "lines added", COUNT, "lines_added"),
        card("lines", "lines removed", COUNT, "lines_removed"),
        card("commits", "commits", COUNT, "commits"),
    ]


def _share(usd: float | None, whole: float | None) -> float | None:
    return None if usd is None or not whole else usd / whole * 100


def _tops(request: Request, r: ReportFigures, today: date) -> list[ReportTop]:
    return [
        ReportTop(
            title=TOP_TITLES[dimension],
            lines=[
                ReportLine(
                    label=line.value,
                    url=(
                        trends.page_url(
                            request,
                            _month_choice(
                                r.period, today, **{dimension.value: (line.value,)}
                            ),
                        )
                        if history.filterable(line.value)
                        else ""
                    ),
                    usd=line.measures.usd,
                    percent=_share(line.measures.usd, r.totals.usd),
                )
                for line in lines
            ],
        )
        for dimension, lines in r.top.items()
    ]


def _day_title(day: date) -> str:
    return f"{calendar.day_abbr[day.weekday()]} {day_label(day)}"


def _busiest(request: Request, r: ReportFigures) -> list[ReportLine]:
    return [
        ReportLine(
            label=_day_title(day),
            url=trends.page_url(request, _days_choice(day, day)),
            usd=r.days[day].usd,
            percent=_share(r.days[day].usd, r.totals.usd),
        )
        for day in breakdowns.busiest(r.days)
    ]


def _calendar(request: Request, r: ReportFigures) -> Heatmap:
    """The month's days on Trends' calendar (a year of weeks ending with the month's, the days
    before it blank), shaded by spend; a day opens Trends on it."""
    start = history.first_day()
    p = r.period
    days = [
        Day(
            day=d,
            value=r.days[d].usd if d in r.days else 0.0,
            title=_day_title(d),
            url=trends.page_url(request, _days_choice(d, d)),
            has_data=d >= start,
        )
        for d in (
            p.first + timedelta(days=n) for n in range((p.last - p.first).days + 1)
        )
    ]
    return ChartViewService.calendar(days, USD)


def _compare_label(r: ReportFigures) -> str:
    if r.month == breakdowns.first_month():
        return "nothing to compare: the data starts this month"
    return trends.compare_label(r.previous)


def _note(r: ReportFigures, today: date) -> str:
    parts = []
    if r.coverage is Coverage.PARTIAL:
        start = history.first_day()
        parts.append(
            f"Data starts {day_label(start)}, {start.year}; earlier days are empty."
        )
    if r.period.last < breakdowns.month_end(r.month):
        parts.append(f"To date: through {day_label(min(r.period.last, today))}.")
    return " ".join(parts)


class ReportViewService:
    @staticmethod
    async def page(
        request: Request, month: date, now: datetime | None = None
    ) -> ReportView | TrendsUnavailable:
        """The month's report. Only for a month that has started (the router answers 404 for a
        later one)."""
        now = now or utc_now()
        today = history.today(now)
        period = breakdowns.month_period(month, today)
        this_month = today.replace(day=1)
        after = breakdowns.month_after(month)
        # The month's page with nothing read: what a month before the data shows, and the frame
        # the figures fill in.
        frame = ReportView(
            title=month_title(month),
            period_label=span_label(period),
            previous_url=(
                month_url(request, breakdowns.month_before(month))
                if month > breakdowns.first_month()
                else ""
            ),
            next_url=month_url(request, after) if after <= this_month else "",
            note="",
            before_data=True,
            compare_label="",
            stats=[],
            tops=[],
            busiest=[],
            calendar=None,
            breakdowns_url=breakdowns_view.page_url(
                request,
                breakdowns_view.BreakdownChoice(history=_month_choice(period, today)),
            ),
            trends_url=trends.page_url(request, _month_choice(period, today)),
            read_at=None,
            stale=False,
        )
        if history.coverage(period) is Coverage.NONE:
            start = history.first_day()
            note = f"No data this month: it starts {day_label(start)}, {start.year}."
            return frame.model_copy(update={"note": note})
        try:
            r = await breakdowns.breakdowns_core_service.report(month, now)
        except HistoryUnavailableError as e:
            return TrendsUnavailable(reason=str(e))
        return frame.model_copy(
            update={
                "note": _note(r, today),
                "before_data": False,
                "compare_label": _compare_label(r),
                "stats": _cards(r),
                "tops": _tops(request, r, today),
                "busiest": _busiest(request, r),
                "calendar": _calendar(request, r),
                "read_at": r.read_at,
                "stale": r.stale,
            }
        )
