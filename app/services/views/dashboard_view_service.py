"""The dashboard's web seam: read the usage snapshot and shape it for the template."""

import asyncio
from datetime import datetime
from typing import NamedTuple
from urllib.parse import urlencode

from starlette.requests import Request

from app.models.enum_model import (
    BreakdownDimension,
    DetailView,
    HostBand,
    HostSort,
    HostSpan,
    InsightRange,
)
from app.schemas.dashboard_schema import (
    ActiveRow,
    BandShape,
    BreakdownBar,
    CacheModelRow,
    CachePanel,
    ChartLayer,
    DashboardUnavailable,
    DashboardView,
    HostPanel,
    LatencyLine,
    ShareBar,
    SpendChart,
    SubagentRow,
    TickerRow,
    ToggleOption,
    ToolLine,
)
from app.schemas.insights_schema import AgentSeries, TodayChecks
from app.schemas.insights_view_schema import AlertRow
from app.schemas.usage_schema import (
    NONE_LABEL,
    ActiveSession,
    BandSeries,
    CacheRow,
    HostMetrics,
    Kept,
    LatencyRow,
    MetricPoint,
    RequestRow,
    SparkPoint,
    ToolRow,
    UsageSnapshot,
)
from app.services.core import thresholds_core_service as thresholds
from app.services.core.host_pins_core_service import HostPinsCoreService
from app.services.core.insights_core_service import (
    GAP_WINDOWS,
    LIVE_EVERY,
    LIVE_SPAN,
    LIVE_TTL,
    InsightsCoreService,
    checks_kept,
    tool_times,
)
from app.services.core.usage_core_service import (
    MAIN_SOURCE,
    MAX_COUNT,
    MAX_USD,
    SUBAGENT_PREFIX,
    UsageUnavailableError,
    bounded_sum,
    fresh_since,
    usage_core_service,
)
from app.services.core.usage_order_core_service import (
    MERGED_MODEL,
    MODEL_COLORS,
    OTHER_COLOR,
    band_points,
    host_names,
    latest_sum,
    merged_label,
    model_color,
    model_family,
    sorted_hosts,
)
from app.services.views import insights_view_service as insights_view
from app.services.views.chart_view_service import DONUT_RANKED, donut
from app.services.views.context_chart_view_service import (
    CONTEXT_RED,
    CONTEXT_WINDOW,
    ContextChartViewService,
)

HOST_WIDTH = 240
HOST_HEIGHT = 30

CHART_WIDTH = 240
CHART_HEIGHT = 44
# Bands beyond this many model families are summed into one "other" band. The merged band is kept
# apart from the families (no model tag can stand in for it), and its label is one no shown family
# has: a model named "other" keeps its own band and label.
MAX_LAYERS = 4
# Each toggle's words on the page, where the value in the URL is not a word a person says.
DETAIL_LABELS = {
    DetailView.CACHE: "cache",
    DetailView.LATENCY: "speed",
    DetailView.TOOLS: "tools",
    DetailView.CODE: "code",
}
# From this many servers up, Today draws two to a row, each chart with its percentage alone.
TWO_ACROSS_FROM = 5
SORT_LABELS = {HostSort.NAME: "name", HostSort.CPU: "processor", HostSort.MEM: "memory"}


def source_label(source: str) -> str:
    """Who made a request, as the main-vs-subagent bar names it: `main`, a subagent by its type
    (`agent:builtin:Explore` -> `Explore`), else the source with its underscores as spaces."""
    if source == MAIN_SOURCE:
        return "main"
    if source.startswith(SUBAGENT_PREFIX):
        return source.rsplit(":", 1)[-1] or "subagent"
    return source.replace("_", " ")


class _Band(NamedTuple):
    label: str
    color: int
    values: list[float]
    dirty: bool


def _percent(part: float | None, whole: float) -> float:
    """part as a percent of whole, held to 0-100 (a negative or over-large part never draws a bar
    past its track); 0 for an unknown part (None)."""
    if part is None or not whole > 0:
        return 0.0
    # Not rounded here: the display rounds once (pct, pct0), so 62.54% shows as 63%, never 62%.
    # + 0.0 turns a -0.0 (an underflowing negative part) into 0.0, never shown as "-0%".
    return min(max(100.0 * part / whole, 0.0), 100.0) + 0.0


def _shares(amounts: list[float | None]) -> list[float | None]:
    """Each amount as a percent of their bounded total; all None when the total is unknown (a
    part unknown, or the sum past MAX_USD), so no bar is a share of a figure the page hides."""
    total = bounded_sum(amounts, MAX_USD)
    return [None if total is None else _percent(a, total) for a in amounts]


def _family_series(
    points: list[SparkPoint],
) -> tuple[int, dict[str, list[float]], dict[str, set[int]]]:
    """Each model family's spend per bucket, over the buckets every series shares, and the
    buckets of each family that held a dirty point (drawn as 0; its totals are unknown)."""
    times = sorted({p.at for p in points})
    slot = {t: i for i, t in enumerate(times)}
    series: dict[str, list[float]] = {}
    dirty: dict[str, set[int]] = {}
    for p in points:
        family = model_family(p.model)
        buckets = series.setdefault(family, [0.0] * len(times))
        if p.usd is None:
            dirty.setdefault(family, set()).add(slot[p.at])
        else:
            buckets[slot[p.at]] += p.usd
    return len(times), series, dirty


def monotone_tangents(values: list[float]) -> list[float]:
    """Each bucket's slope (per bucket) for a monotone cubic through `values`, the D1001's rule
    (spark_chart.h): the harmonic mean of the slopes either side (Fritsch-Butland), 0 at a turn
    or a flat, each end its one slope. The harmonic mean is never more than twice the smaller
    slope, so the curve between two buckets runs from one to the other without passing either:
    a run of equal buckets stays level, a spike's neighbours never dip, nothing turns negative."""
    n = len(values)
    if n < 2:
        return [0.0] * n
    secants = [values[i + 1] - values[i] for i in range(n - 1)]
    slopes = [secants[0], *[0.0] * (n - 2), secants[-1]]
    for i in range(1, n - 1):
        before, after = secants[i - 1], secants[i]
        if before * after > 0:
            slopes[i] = 2 * before * after / (before + after)
    return slopes


def _curve(
    values: list[float], slopes: list[float]
) -> list[tuple[float, float, float]]:
    """Each segment's three Bezier values after its start (two controls, then the end), from the
    buckets' values and slopes, one bucket apart."""
    return [
        (
            values[i] + slopes[i] / 3,
            values[i + 1] - slopes[i + 1] / 3,
            values[i + 1],
        )
        for i in range(len(values) - 1)
    ]


def spend_chart(
    points: list[SparkPoint], rate_per_hour: float | None = None
) -> SpendChart:
    """Stacked bands, the biggest family at the bottom; one shared vertical scale. The "/h now"
    rate is the last hour as the store summed it (UsageSnapshot.rate_hour), never the buckets."""
    n, series, dirty = _family_series(points)
    # What the read already merged (MERGED_MODEL) stays in the merged band, whatever its size.
    order = sorted(series, key=lambda f: (f == MERGED_MODEL, -sum(series[f])))
    whole = len(order) <= MAX_LAYERS and MERGED_MODEL not in series
    shown = (
        order if whole else [f for f in order[: MAX_LAYERS - 1] if f != MERGED_MODEL]
    )
    bands = [
        _Band(
            label=f,
            color=MODEL_COLORS.get(f, OTHER_COLOR),
            values=series[f],
            dirty=bool(dirty.get(f)),
        )
        for f in shown
    ]
    rest = order[len(shown) :]
    if rest:
        bands.append(
            _Band(
                label=merged_label(shown, len(rest)),
                color=OTHER_COLOR,
                values=[sum(series[f][i] for f in rest) for i in range(n)],
                dirty=any(dirty.get(f) for f in rest),
            )
        )
    # Each band's thickness is its own monotone cubic, so it never turns negative; a band's top
    # edge is the sum of the thicknesses beneath and its own, a cubic too (values and slopes add),
    # so no edge ever crosses the one below it.
    tops: list[tuple[list[float], list[float]]] = []
    values, slopes = [0.0] * n, [0.0] * n
    for band in bands:
        own = monotone_tangents(band.values)
        values = [values[i] + band.values[i] for i in range(n)]
        slopes = [slopes[i] + own[i] for i in range(n)]
        tops.append((values, slopes))
    # The scale holds the top edge's controls as well as its buckets: a curve stays inside its
    # controls, so nothing is drawn past the box.
    peak = max(
        (v for v in [*values, *(c for seg in _curve(values, slopes) for c in seg)]),
        default=0.0,
    )
    step = CHART_WIDTH / max(n - 1, 1)

    def y(v: float) -> float:
        return CHART_HEIGHT - 1 - (v / peak * (CHART_HEIGHT - 2) if peak > 0 else 0.0)

    def forward(top: tuple[list[float], list[float]]) -> str:
        vals, slps = top
        path = [f"M0.0,{y(vals[0]):.1f}"]
        for i, (c1, c2, end) in enumerate(_curve(vals, slps)):
            x0, x1 = i * step, (i + 1) * step
            path.append(
                f"C{x0 + step / 3:.1f},{y(c1):.1f} {x1 - step / 3:.1f},{y(c2):.1f}"
                f" {x1:.1f},{y(end):.1f}"
            )
        return " ".join(path)

    def backward(top: tuple[list[float], list[float]]) -> str:
        vals, slps = top
        path = [f"L{(n - 1) * step:.1f},{y(vals[-1]):.1f}"]
        for i, (c1, c2, _) in reversed(list(enumerate(_curve(vals, slps)))):
            x0, x1 = i * step, (i + 1) * step
            path.append(
                f"C{x1 - step / 3:.1f},{y(c2):.1f} {x0 + step / 3:.1f},{y(c1):.1f}"
                f" {x0:.1f},{y(vals[i]):.1f}"
            )
        return " ".join(path)

    layers: list[ChartLayer] = []
    floor: tuple[list[float], list[float]] = ([0.0] * n, [0.0] * n)
    for i, (band, top) in enumerate(zip(bands, tops, strict=True)):
        line = forward(top)
        layers.append(
            ChartLayer(
                label=band.label,
                color=band.color,
                line=line,
                area=f"{line} {backward(floor)} Z",
                fade_id=f"spark-fade-{i + 1}",
                usd=None if band.dirty else bounded_sum(band.values, MAX_USD),
            )
        )
        floor = top
    return SpendChart(
        width=CHART_WIDTH,
        height=CHART_HEIGHT,
        layers=layers,
        rate_per_hour=rate_per_hour,
    )


def _model_name(model: str | None) -> str:
    """The model with its version, without the `claude-` every one starts with:
    `claude-opus-5-5` -> `opus-5-5`; empty when no model is known."""
    if not model or model == NONE_LABEL:
        return ""
    return model.removeprefix("claude-")


def _xy(at: datetime, value: float, end: datetime, reach: HostSpan) -> str:
    """One chart coordinate: x by time over the span ending at `end`, y on a fixed 0-100%
    scale (clamped to it)."""
    start = end - reach.span
    x = (at - start).total_seconds() / reach.span.total_seconds() * HOST_WIDTH
    v = min(max(value, 0.0), 100.0)
    y = HOST_HEIGHT - 1 - v / 100.0 * (HOST_HEIGHT - 2)
    return f"{min(max(x, 0.0), HOST_WIDTH):.1f},{y:.1f}"


def unbroken_runs(times: list[datetime], reach: HostSpan) -> list[list[datetime]]:
    """The times (in order) cut where a bucket or more had no point, so a chart is blank over
    the time a host was off. The last bucket ends early, at the read, never late."""
    runs: list[list[datetime]] = []
    for t in times:
        if runs and t - runs[-1][-1] <= reach.every:
            runs[-1].append(t)
        else:
            runs.append([t])
    return runs


def _percent_lines(
    points: list[MetricPoint], end: datetime, reach: HostSpan
) -> list[str]:
    """A polyline per unbroken run of points over the chart span ending at `end`, x by time, y
    on a fixed 0-100% scale."""
    value = {p.at: p.value for p in points}
    return [
        " ".join(_xy(t, value[t], end, reach) for t in run)
        for run in unbroken_runs(sorted(value), reach)
    ]


def _stack(bands: list[BandSeries], end: datetime, reach: HostSpan) -> list[BandShape]:
    """Each band as a polygon per unbroken run of points, stacked on the bands before it: its
    top edge left to right, then its bottom edge (the bands below it) back. A band with no point at a time adds nothing
    there, so a missing series never lifts or drops the ones above it."""
    times = sorted({p.at for b in bands for p in b.points})
    below = dict.fromkeys(times, 0.0)
    shapes = []
    for b in bands:
        value = {p.at: max(p.value, 0.0) for p in b.points}
        top = {t: below[t] + value.get(t, 0.0) for t in times}
        for run in unbroken_runs(times, reach):
            edge = [_xy(t, top[t], end, reach) for t in run]
            edge += [_xy(t, below[t], end, reach) for t in reversed(run)]
            shapes.append(BandShape(band=b.band, points=" ".join(edge)))
        below = top
    return shapes


NO_DATA = "–"
# In place of the figures of a host that is not reporting.
OFF = "off"


def _latest(points: list[MetricPoint], since: datetime) -> str:
    """The latest bucket's mean as a whole percent, or NO_DATA when the host sent none since
    `since`."""
    if not points or points[-1].at < since:
        return NO_DATA
    return f"{points[-1].value:.0f}%"


def _latest_total(bands: list[BandSeries], since: datetime) -> str:
    """The bands' sum at their latest time as a whole percent, or NO_DATA when the host sent
    none since `since`."""
    total = latest_sum(bands, since)
    return NO_DATA if total is None else f"{total:.0f}%"


GIB = 1024**3


def _cores(cores: int | None) -> str:
    """`of 32 cores`, or empty when the host did not report its core count."""
    return f"of {cores} cores" if cores else ""


def _gib(used: int | None, total: int | None) -> str:
    """`38.2 / 125 GB`, or empty when the host did not report both sizes."""
    if used is None or not total:
        return ""
    return f"{used / GIB:.1f} / {total / GIB:.0f} GB"


def host_panel(
    metrics: HostMetrics,
    end: datetime,
    reach: HostSpan = HostSpan.H6,
    name: str | None = None,
) -> HostPanel:
    """One host's CPU and memory chart over `reach`, with the latest bucket's mean of each and
    the sizes the percentages are of (cores; GiB used of total); OFF in place of both means for
    a host that is not reporting, and no figure for one measure that stopped while the rest go
    on. `name` is how the page names the host; without one, as if it were the only host."""
    on = metrics.reporting
    since = fresh_since(end, reach)
    return HostPanel(
        host_short=name or host_names([metrics.host])[metrics.host],
        cpu_label=_latest_total(metrics.cpu, since) if on else OFF,
        cpu_size=_cores(metrics.cores),
        mem_label=_latest(band_points(metrics.mem, HostBand.USED), since)
        if on
        else OFF,
        mem_size=_gib(metrics.mem_used_bytes, metrics.mem_total_bytes),
        cpu_bands=_stack(metrics.cpu, end, reach),
        mem_bands=_stack(metrics.mem, end, reach),
        swap_lines=_percent_lines(metrics.swap, end, reach),
        swap_label=_latest(metrics.swap, since) if on and metrics.swap else "",
        width=HOST_WIDTH,
        height=HOST_HEIGHT,
    )


def context_hot(tokens: int | None) -> bool:
    """Whether a context is at or past the fleet's warning: 85% of the window (850k), judged on
    the figure shown beside it (thousands to one place): 849,950 shows as 850.0k, so it is red."""
    return (
        tokens is not None
        and round(tokens / 1000, 1) >= CONTEXT_RED * CONTEXT_WINDOW / 1000
    )


def _prompt_tokens(c: CacheRow) -> float | None:
    return bounded_sum((c.input, c.read, c.write_5m, c.write_1h), MAX_COUNT)


def _hit(read: float | None, prompt: float | None) -> float | None:
    """Cache read as a percent of every prompt token; None when either count is unknown."""
    return None if read is None or prompt is None else _percent(read, prompt)


def cache_panel(rows: list[CacheRow]) -> CachePanel:
    """Hit rate = cache read / (input + cache read + cache writes), overall and per model."""
    # The header's saved total leaves out unpriced models, but an unknown priced figure makes the
    # whole total unknown, as a dirty part does every other total; so does a sum past MAX_USD, and
    # a day whose every model is unpriced.
    known = [c.saved_usd for c in rows if c.saved_usd is not None]
    unknown = any(c.priced and c.saved_usd is None for c in rows) or (
        bool(rows) and not known
    )
    total = bounded_sum(known, MAX_USD)
    return CachePanel(
        hit_percent=_hit(
            bounded_sum((c.read for c in rows), MAX_COUNT),
            bounded_sum(map(_prompt_tokens, rows), MAX_COUNT),
        ),
        saved_usd=None if unknown else total,
        models=[
            CacheModelRow(
                model_name=_model_name(c.model) or c.model,
                model_color=model_color(c.model),
                hit_percent=_hit(c.read, _prompt_tokens(c)),
                read_tokens=c.read,
                saved_usd=c.saved_usd,
            )
            for c in rows
        ],
    )


def latency_lines(rows: list[LatencyRow]) -> list[LatencyLine]:
    """Each model's typical and worst time to first token and request time."""
    return [
        LatencyLine(
            model_name=_model_name(r.model) or r.model,
            model_color=model_color(r.model),
            requests=r.requests,
            ttft_p50=r.ttft_ms.p50 if r.ttft_ms else None,
            ttft_p95=r.ttft_ms.p95 if r.ttft_ms else None,
            took_p50=r.took_ms.p50 if r.took_ms else None,
            took_p95=r.took_ms.p95 if r.took_ms else None,
        )
        for r in rows
    ]


# The tools with the most run time today; the rest are left off a page this small.
TOOLS_SHOWN = 6


def tool_lines(
    rows: list[ToolRow], checks: TodayChecks | None = None
) -> list[ToolLine]:
    """The TOOLS_SHOWN tools with the most run time: runs, rejections, failure rate (and
    whether it is past the threshold), and a typical (p50), slow (p90) and slowest run."""
    out = []
    for t in rows[:TOOLS_SHOWN]:
        ran = t.ran
        out.append(
            ToolLine(
                tool=t.tool,
                runs=ran,
                rejected=t.rejected,
                fail_percent=None
                if t.failed is None or not ran
                else _percent(t.failed, ran),
                failing=thresholds.failure_hot(ran, t.failed),
                p50_ms=(times := tool_times(checks, t.tool))[0],
                p90_ms=times[1],
                slowest_ms=t.slowest_ms,
            )
        )
    return out


def today_alerts(request: Request, checks: TodayChecks | None) -> list[AlertRow]:
    """What is past a threshold today, each linking to its section of Insights over today (the
    span the alert counted); nothing when today's checks could not be read."""
    if checks is None:
        return []
    insights = insights_view.page_url(request, InsightRange.TODAY)
    return insights_view.alert_rows(
        thresholds.today_findings(checks),
        lambda section: f"{insights}#{section}",
    )


# The repos with the most lines changed today.
CODE_SHOWN = 6


def _active(session: ActiveSession, host: str) -> ActiveRow:
    """One active session, its host as the page names it."""
    return ActiveRow(
        host_short=host,
        repo=session.repo,
        model_name=_model_name(session.model),
        model_color=model_color(session.model),
        last_seen=session.last_seen,
        usd=session.usd,
        context_tokens=session.context_tokens,
        main_seen=session.model is not None,
        context_hot=context_hot(session.context_tokens),
        hook_ms=session.hook_ms,
        subagents=[
            SubagentRow(
                label=a.label,
                model_name=_model_name(a.model),
                model_color=model_color(a.model),
                context_tokens=a.tokens,
                context_hot=context_hot(a.tokens),
            )
            for a in session.subagents
        ],
    )


# Enough requests to fill a tall window; the page shows as many as its height allows.
TICKER_ROWS = 60


def _ticker(row: RequestRow, host: str) -> TickerRow:
    return TickerRow(
        at=row.at,
        model_name=_model_name(row.model),
        model_color=model_color(row.model),
        host_short=host,
        repo=row.repo,
        usd=row.usd,
        context_tokens=row.context_tokens,
        output_tokens=row.output_tokens,
        seconds=None if row.duration_ms is None else round(row.duration_ms / 1000, 1),
    )


class PanelChoice(NamedTuple):
    """Everything the viewer chose on the panel: each button changes one and keeps the rest."""

    by: BreakdownDimension = BreakdownDimension.REPO
    detail: DetailView = DetailView.CACHE
    span: HostSpan = HostSpan.H6
    sort: HostSort = HostSort.NAME


def _panel_url(request: Request, choice: PanelChoice) -> str:
    """The panel partial's path for one set of choices, relative to the site (never
    absolute)."""
    path = request.url_for("web.dashboard.panel").path
    query = {
        "by": choice.by.value,
        "detail": choice.detail.value,
        "span": choice.span.value,
        "sort": choice.sort.value,
    }
    return f"{path}?{urlencode(query)}"


def _view(
    request: Request,
    snap: UsageSnapshot,
    stale: bool,
    asked: PanelChoice,
    live: Kept[list[AgentSeries]] | None = None,
    checks: TodayChecks | None = None,
    *,
    pinned: frozenset[str],
) -> DashboardView:
    """The panel; `live` is the active agents' context over the last hour, `checks` today's
    figures the thresholds judge (None: unread), `pinned` the servers Today draws. Each may be an earlier read's, and then the
    panel says of when."""
    shown = snap.requests[:TICKER_ROWS]
    # One name per host all over the panel.
    names = host_names(
        [
            *(h.host for h in snap.hosts),
            *(s.host for s in snap.active),
            *(r.host for r in shown),
        ]
    )
    hosts = [h for h in snap.hosts if h.host in pinned]
    share_pct = _shares([s.usd for s in snap.share])
    breakdown_pct = _shares([b.usd for b in snap.breakdown])
    # The snapshot's own breakdown and span: a stale fallback is the view it stands in for.
    choice = asked._replace(by=snap.breakdown_by, span=snap.host_span)
    detail = choice.detail
    return DashboardView(
        refresh_url=_panel_url(request, choice),
        page_url=request.url_for("web.dashboard").path,
        read_at=snap.read_at,
        stale=stale,
        spend=snap.spend,
        spark=spend_chart(snap.spark, snap.rate_hour),
        share=[
            ShareBar(
                source=source_label(s.source),
                usd=s.usd,
                percent=p,
                color=min(place, DONUT_RANKED + 1),
            )
            for place, (s, p) in enumerate(
                zip(snap.share, share_pct, strict=True), start=1
            )
        ],
        breakdown_options=[
            ToggleOption(
                label=d.value,
                url=_panel_url(request, choice._replace(by=d)),
                selected=d == snap.breakdown_by,
            )
            for d in BreakdownDimension
        ],
        detail=detail,
        detail_options=[
            ToggleOption(
                label=DETAIL_LABELS[v],
                url=_panel_url(request, choice._replace(detail=v)),
                selected=v == detail,
            )
            for v in DetailView
        ],
        breakdown=[
            BreakdownBar(
                label=b.label,
                usd=b.usd,
                percent=p,
                color=min(rank, DONUT_RANKED + 1),
            )
            for rank, (b, p) in enumerate(
                zip(snap.breakdown, breakdown_pct, strict=True), start=1
            )
        ],
        donut=donut([b.usd for b in snap.breakdown]),
        breakdown_total=bounded_sum([b.usd for b in snap.breakdown], MAX_USD),
        donut_label=f"today's spend by {snap.breakdown_by.value}",
        active=[_active(s, names[s.host]) for s in snap.active],
        active_more=snap.active_more,
        context=None
        if live is None
        else ContextChartViewService.chart(
            live.value,
            [],
            snap.read_at - LIVE_SPAN,
            snap.read_at,
            CHART_WIDTH,
            CHART_HEIGHT,
            LIVE_EVERY * GAP_WINDOWS,
        ),
        context_kept_at=live.read_at
        if live is not None and abs(snap.read_at - live.read_at) >= LIVE_TTL
        else None,
        requests=[_ticker(r, names[r.host]) for r in shown],
        tokens=snap.tokens,
        activity=snap.activity,
        hosts=[
            host_panel(h, snap.read_at, snap.host_span, names[h.host])
            for h in sorted_hosts(
                hosts, choice.sort, fresh_since(snap.read_at, snap.host_span)
            )
        ],
        hosts_read=bool(snap.hosts),
        hosts_more=len(snap.hosts) - len(hosts),
        hosts_two_across=len(hosts) >= TWO_ACROSS_FROM,
        servers_url=request.url_for("web.servers").path,
        host_span=snap.host_span,
        span_options=[
            ToggleOption(
                label=s.value,
                url=_panel_url(request, choice._replace(span=s)),
                selected=s == snap.host_span,
            )
            for s in HostSpan
        ],
        host_sort=choice.sort,
        sort_options=[
            ToggleOption(
                label=SORT_LABELS[s],
                url=_panel_url(request, choice._replace(sort=s)),
                selected=s == choice.sort,
            )
            for s in HostSort
        ],
        cache=None if snap.cache is None else cache_panel(snap.cache),
        latency=None if snap.latency is None else latency_lines(snap.latency),
        tools=None if snap.tools is None else tool_lines(snap.tools, checks),
        hooks=snap.hooks,
        alerts=today_alerts(request, checks),
        alerts_unread=checks is None,
        alerts_kept_at=checks.read_at
        if checks is not None and checks_kept(checks, snap.read_at)
        else None,
        code=snap.code[:CODE_SHOWN],
    )


class DashboardViewService:
    """Builds the panel the page shows and every 30 s refresh replaces."""

    @staticmethod
    async def panel(
        request: Request,
        breakdown_by: BreakdownDimension,
        detail: DetailView = DetailView.CACHE,
        span: HostSpan = HostSpan.H6,
        sort: HostSort = HostSort.NAME,
    ) -> DashboardView | DashboardUnavailable:
        choice = PanelChoice(breakdown_by, detail, span, sort)
        try:
            snap, stale = await usage_core_service.snapshot(breakdown_by, span=span)
        except UsageUnavailableError as e:
            return DashboardUnavailable(
                reason=str(e),
                refresh_url=_panel_url(request, choice),
                page_url=request.url_for("web.dashboard").path,
            )
        pinned = await HostPinsCoreService.pinned()
        live, checks = await asyncio.gather(
            InsightsCoreService.live_context(
                {s.session_id for s in snap.active}, snap.read_at
            ),
            InsightsCoreService.today(snap.read_at),
        )
        return _view(request, snap, stale, choice, live, checks, pinned=pinned)
