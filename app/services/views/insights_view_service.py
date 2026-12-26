"""The Insights page: the agents' context over time with their compactions, and the events'
figures per hook, tool, model, agent type, permission decision, MCP transport, skill and slash
command, over today, the last day, week or month."""

from collections.abc import Callable
from datetime import datetime
from itertools import zip_longest
from urllib.parse import urlencode

from starlette.requests import Request

from app.core.config import settings
from app.models.enum_model import ErrorKind, InsightRange
from app.schemas.insights_schema import (
    Alert,
    CompactionRow,
    ErrorLine,
    Insights,
    ModelLatency,
    Tally,
)
from app.schemas.insights_view_schema import (
    AlertRow,
    CompactionLine,
    ErrorShown,
    InsightsUnavailable,
    InsightsView,
    LatencyLine,
)
from app.schemas.trends_schema import LinkOption
from app.services.core import thresholds_core_service as thresholds
from app.services.core.insights_core_service import (
    DAY_LONG,
    GAP_WINDOWS,
    InsightsCoreService,
    InsightsUnavailableError,
    span_days,
    window,
)
from app.services.core.usage_core_service import utc_now
from app.services.core.usage_order_core_service import model_color
from app.services.views.chart_view_service import CHART_HEIGHT, CHART_WIDTH
from app.services.views.context_chart_view_service import (
    LINES_SHOWN,
    ContextChartViewService,
    trigger_label,
)

DEFAULT_RANGE = InsightRange.DAY
RANGE_LABELS: dict[InsightRange, str] = {
    InsightRange.TODAY: "today",
    InsightRange.DAY: "24 hours",
    InsightRange.WEEK: "7 days",
    InsightRange.MONTH: "30 days",
}
# Rows per table: the most of each first. A hook or tool an alert names is in its table too,
# after them, and so is the last error an alert counts.
SHOWN = 12
COMPACTIONS_SHOWN = 25
# A time's day: its weekday tells the two days a day-long range touches apart, and only a date
# tells a longer one's.
DAY_FORMAT = "%a"
DATE_FORMAT = "%a %b %-d"
# A permission decision in words: Claude Code's tool_decision `decision` and `source` values.
DECISION_LABELS = {"accept": "allowed", "reject": "refused"}
DECIDED_BY_LABELS = {
    "config": "by your settings",
    "hook": "by a hook",
    "user_permanent": "by you, always",
    "user_temporary": "by you, once",
    "user_reject": "by you",
    "user_abort": "by you, stopping",
}
# How Claude Code reached an MCP server: its `transport_type` values.
TRANSPORT_LABELS = {
    "stdio": "local program",
    "http": "web",
    "sse": "web, streamed",
    "sdk": "built in",
}


def _words(value: str) -> str:
    return value.replace("_", " ")


def decision_label(item: str) -> str:
    """`accept:config` -> `allowed by your settings`; an unknown part with its underscores as
    spaces."""
    decision, _, source = item.partition(":")
    said = DECISION_LABELS.get(decision, _words(decision))
    by = DECIDED_BY_LABELS.get(source, _words(source))
    return f"{said} {by}" if by else said


ERROR_WORDS = {
    ErrorKind.API_ERROR: "API error",
    ErrorKind.API_REFUSAL: "refused",
    ErrorKind.INTERNAL_ERROR: "internal error",
}


def error_shown(e: ErrorLine) -> ErrorShown:
    """`API error 429: Rate limited…`: the kind in words, its status and its message."""
    said = ERROR_WORDS[e.kind]
    if e.http_status is not None:
        said += f" {e.http_status}"
    if e.message:
        said += f": {e.message}"
    return ErrorShown(said=said, count=e.count, last=e.last)


def _relabel(rows: list[Tally], label: Callable[[str], str]) -> list[Tally]:
    return [t.model_copy(update={"item": label(t.item)}) for t in rows]


def span_label(span: InsightRange) -> str:
    """`today`, or `last 24 hours`."""
    label = RANGE_LABELS[span]
    return label if span is InsightRange.TODAY else f"last {label}"


def page_url(request: Request, span: InsightRange) -> str:
    path = request.url_for("web.insights").path
    return path if span is DEFAULT_RANGE else f"{path}?{urlencode({'range': span})}"


def alert_rows(found: list[Alert], href: Callable[[str], str]) -> list[AlertRow]:
    """Each finding as a row; `href` gives the link to the Insights section showing it. Rows in
    a run with the same advice (three stalling hooks) say it once, under the last of them."""
    return [
        AlertRow(
            tone=a.tone,
            title=a.title,
            detail=a.detail,
            advice="" if after is not None and after.advice == a.advice else a.advice,
            last=a.last,
            url=href(a.section),
            key=a.title,
            mark=a.mark,
            said=a.advice,
            items=a.items,
        )
        for a, after in zip_longest(found, found[1:])
    ]


def _compaction(c: CompactionRow) -> CompactionLine:
    freed = c.before - c.after if c.before is not None and c.after is not None else None
    return CompactionLine(
        at=c.at,
        host_short=c.host.split(".", 1)[0],
        repo=c.repo,
        trigger=trigger_label(c.trigger),
        succeeded=c.succeeded,
        before=c.before,
        after=c.after,
        freed=freed,
    )


def _latency(m: ModelLatency) -> LatencyLine:
    return LatencyLine(
        model_name=m.model.removeprefix("claude-"),
        model_color=model_color(m.model),
        requests=m.requests,
        ttft_p50_ms=m.ttft_p50_ms,
        ttft_p90_ms=m.ttft_p90_ms,
        took_p50_ms=m.took_p50_ms,
        took_p90_ms=m.took_p90_ms,
    )


def _context_note(found: Insights) -> str:
    """What the chart draws, and how many agents and compactions it leaves out."""
    agents = (
        "each agent, subagents dashed"
        if found.range in DAY_LONG
        else "each session's main agent"
    )
    if len(found.series) > LINES_SHOWN:
        agents += f", {LINES_SHOWN} of {len(found.series):,}, main agents first"
    dots = "a dot is a compaction"
    if found.compactions_in_all > len(found.compactions):
        dots += (
            f", the latest {len(found.compactions):,} of {found.compactions_in_all:,}"
        )
    return f"{agents}; {dots}"


def _with_named[LineT](rows: list[LineT], named: list[LineT]) -> list[LineT]:
    """The first SHOWN of `rows`, then each of `named` that is not among them."""
    shown = rows[:SHOWN]
    return shown + [r for r in rows[SHOWN:] if r in named]


def _errors_named(errors: list[ErrorLine], alerts: list[Alert]) -> list[ErrorLine]:
    """The last error each alert about errors counts, the one its time is of: one of the rate
    limits and one of the others at most, however many share that instant."""
    lasts = {a.last for a in alerts if a.section == thresholds.ERRORS_SECTION}
    limited = [e for e in errors if e.http_status == thresholds.RATE_LIMITED]
    others = [e for e in errors if e.http_status != thresholds.RATE_LIMITED]
    newest = [max(kind, key=lambda e: e.last) for kind in (limited, others) if kind]
    return [e for e in newest if e.last in lasts]


def _mcp_named(tries: list[Tally]) -> list[Tally]:
    """The kind of connection that failed most, when the MCP alert says to look for it."""
    if not thresholds.mcp_hot(tries):
        return []
    return [max(tries, key=lambda t: t.failures)]


def view(request: Request, found: Insights) -> InsightsView:
    alerts = thresholds.findings(
        found.hooks,
        found.tools,
        found.mcp,
        found.errors,
        span_days(found.range),
        span=found.range,
    )
    return InsightsView(
        span_label=span_label(found.range),
        day_format=DAY_FORMAT if found.range in DAY_LONG else DATE_FORMAT,
        days_from=found.days_from,
        range_options=[
            LinkOption(
                label=label,
                url=page_url(request, span),
                selected=span is found.range,
            )
            for span, label in RANGE_LABELS.items()
        ],
        context=ContextChartViewService.chart(
            found.series,
            found.compactions,
            found.start,
            found.stop,
            CHART_WIDTH,
            CHART_HEIGHT,
            window(found.range) * GAP_WINDOWS,
        ),
        context_note=_context_note(found),
        compactions=[_compaction(c) for c in found.compactions[:COMPACTIONS_SHOWN]],
        hooks=_with_named(found.hooks, thresholds.hooks_named(found.hooks)),
        tools=_with_named(found.tools, thresholds.tools_named(found.tools)),
        latency=[_latency(m) for m in found.latency[:SHOWN]],
        subagents=found.subagents[:SHOWN],
        compaction_kinds=_relabel(found.compaction_kinds[:SHOWN], trigger_label),
        permissions=_relabel(found.permissions[:SHOWN], decision_label),
        mcp=_relabel(
            _with_named(found.mcp, _mcp_named(found.mcp)),
            lambda t: TRANSPORT_LABELS.get(t, _words(t)),
        ),
        skills=found.skills[:SHOWN],
        commands=found.commands[:SHOWN],
        errors=[
            error_shown(e)
            for e in _with_named(found.errors, _errors_named(found.errors, alerts))
        ],
        hot_hooks={h.hook for h in found.hooks if thresholds.hook_hot(h)},
        hot_tools={
            t.tool for t in found.tools if thresholds.failure_hot(t.runs, t.failed)
        },
        mcp_hot=thresholds.mcp_hot(found.mcp),
        slow_run_s=settings.thresholds.hook_run_s,
        alerts=alert_rows(alerts, lambda section: f"#{section}"),
    )


class InsightsViewService:
    @staticmethod
    async def page(
        request: Request, span: InsightRange, now: datetime | None = None
    ) -> InsightsView | InsightsUnavailable:
        try:
            found = await InsightsCoreService.read(span, now or utc_now())
        except InsightsUnavailableError as e:
            return InsightsUnavailable(reason=str(e))
        return view(request, found)
