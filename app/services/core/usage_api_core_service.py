"""The usage reads' answers, built from the board the web page renders (docs/API.md, "Usage reads").

A read takes the page's snapshot for the view it names, exactly as a page view does, and
reshapes it into raw values; the sessions read adds the active agents' context over the last
hour, read as web Today reads it (InsightsCoreService.live_series).
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.crud import usage_crud
from app.models.enum_model import (
    BreakdownDimension,
    HostBand,
    HostSort,
    HostSpan,
    InsightRange,
)
from app.schemas.insights_schema import AgentSeries
from app.schemas.usage_api_schema import (
    CONTEXT_AGENTS_MAX,
    CONTEXT_POINTS,
    CONTEXT_POINTS_MAX,
    INSIGHT_ROWS,
    SESSION_AGENTS,
    SESSION_ROWS,
    TODAY_ROWS,
    AgentStrip,
    Band,
    CacheFigures,
    CacheModel,
    CpuBands,
    InsightAgent,
    InsightCount,
    InsightHook,
    InsightTool,
    MemBands,
    SessionAgent,
    Spark,
    SparkModel,
    SpendNow,
    UsageBreakdown,
    UsageHooks,
    UsageHost,
    UsageHosts,
    UsageInsights,
    UsageOverview,
    UsageRequests,
    UsageSession,
    UsageSessions,
    UsageToday,
    UsageTool,
)
from app.schemas.usage_schema import (
    NONE_LABEL,
    AgentContext,
    CacheRow,
    HostMetrics,
    MetricPoint,
    SparkPoint,
    UsageSnapshot,
)
from app.services.core import thresholds_core_service as thresholds
from app.services.core.host_pins_core_service import HostPinsCoreService
from app.services.core.insights_core_service import (
    LIVE_EVERY,
    InsightsCoreService,
    InsightsUnavailableError,
    checks_kept,
)
from app.services.core.usage_core_service import (
    MAX_COUNT,
    MAX_USD,
    SPARK_EVERY,
    bounded_sum,
    fresh_since,
    usage_core_service,
    windows_for,
)
from app.services.core.usage_order_core_service import (
    band_points,
    merged_label,
    model_family,
    shown_name,
    sorted_hosts,
)

# The spark's bucket: Q_SPARK's window.
SPARK_BUCKET = SPARK_EVERY


def context_start(read_at: datetime) -> datetime:
    """The first minute of the strips: CONTEXT_POINTS minutes ending with read_at's own."""
    step = int(LIVE_EVERY.total_seconds())
    minute = datetime.fromtimestamp(
        int(read_at.timestamp()) // step * step, tz=read_at.tzinfo
    )
    return minute - LIVE_EVERY * (CONTEXT_POINTS - 1)


def _minutes(agent: AgentSeries, start: datetime) -> list[tuple[int, int]]:
    """The agent's largest context in each of the CONTEXT_POINTS minutes from `start` it made a
    request in, as (minute index, thousands of tokens), oldest first."""
    largest: dict[int, int] = {}
    for p in agent.points:
        slot = (p.at - start) // LIVE_EVERY
        if 0 <= slot < CONTEXT_POINTS:
            largest[slot] = max(largest.get(slot, 0), p.tokens)
    return [(slot, round(tokens / 1000)) for slot, tokens in sorted(largest.items())]


def strips(
    series: list[AgentSeries], start: datetime, sessions: list[str]
) -> dict[str, list[AgentStrip]]:
    """The agents of `sessions` (in that order) with a request in the strips' hour: each
    session's main agent first, then its subagents whose latest request is newest,
    CONTEXT_AGENTS_MAX a session; every main agent before any subagent, until the answer holds
    SESSION_AGENTS agents or CONTEXT_POINTS_MAX points."""
    order = {sid: i for i, sid in enumerate(sessions)}
    ranked = sorted(
        (a for a in series if a.session_id in order),
        key=lambda a: (
            not a.main,
            order[a.session_id],
            -max(p.at.timestamp() for p in a.points),
        ),
    )
    found: dict[str, list[AgentStrip]] = {}
    sent = drawn = 0
    for agent in ranked:
        points = _minutes(agent, start)
        kept = found.setdefault(agent.session_id, [])
        if not points or len(kept) >= CONTEXT_AGENTS_MAX:
            continue
        if drawn >= SESSION_AGENTS or sent + len(points) > CONTEXT_POINTS_MAX:
            break
        kept.append(
            AgentStrip(
                label=shown_name(agent.label),
                main=agent.main,
                model=shown_name(agent.model)
                if agent.model and agent.model != NONE_LABEL
                else None,
                points=points,
            )
        )
        sent += len(points)
        drawn += 1
    return {sid: kept for sid, kept in found.items() if kept}


async def _snapshot(
    by: BreakdownDimension = BreakdownDimension.REPO, span: HostSpan = HostSpan.H6
) -> tuple[UsageSnapshot, bool]:
    """The page's view for `by` and `span`; UsageUnavailableError when there is none yet."""
    return await usage_core_service.snapshot(by, span=span)


# The families a display's chart gets: the largest, with any more as one (it takes 16 KB).
SPARK_FAMILIES = 5
# An alert's line is cut as a name is (shown_name), to these.
LINE_SHOWN = 160
LINE_BYTES = 240
# The failing tools an answer's alerts name, so that with the rest they are the eight lines a
# display keeps (insights_view.h, INSIGHT_ALERTS_MAX).
TOOLS_NAMED = 3


def _spark(points: list[SparkPoint]) -> Spark:
    """Each model family's spend per bucket, as the page's chart sums it, the smallest past
    SPARK_FAMILIES as one; a bucket holding a dirty point is null for that family."""
    times = sorted({p.at for p in points})
    slot = {t: i for i, t in enumerate(times)}
    spent: dict[str, float] = {}
    for p in points:
        family = model_family(p.model)
        spent[family] = spent.get(family, 0.0) + (p.usd or 0.0)
    order = sorted(spent, key=lambda f: (f == usage_crud.MERGED, -spent[f]))
    whole = len(order) <= SPARK_FAMILIES and usage_crud.MERGED not in spent
    shown = [
        f
        for f in (order if whole else order[: SPARK_FAMILIES - 1])
        if f != usage_crud.MERGED
    ]
    rest = merged_label(shown, len(order) - len(shown))
    series: dict[str, list[float | None]] = {}
    for p in points:
        family = model_family(p.model)
        family = family if family in shown else rest
        buckets = series.setdefault(family, [0.0] * len(times))
        i = slot[p.at]
        held = buckets[i]
        buckets[i] = None if p.usd is None or held is None else held + p.usd
    # Each bucket is labelled by its window's end: the series starts one bucket before the first.
    start = times[0] - SPARK_BUCKET if times else None
    return Spark(
        start=start,
        bucket_seconds=int(SPARK_BUCKET.total_seconds()),
        models=[SparkModel(model=shown_name(m), usd=u) for m, u in series.items()],
    )


def _band(points: list[MetricPoint], end: datetime, span: HostSpan) -> Band:
    """The span's buckets ending with the one that holds `end`, each its point's value or null.
    A point is labelled by its bucket's end (aggregateWindow; the last one by the read's instant,
    inside its bucket), so bucket i holds the point at (start + i*every, start + (i+1)*every]."""
    every = span.every
    count = int(span.span / every)
    epoch = datetime(1970, 1, 1, tzinfo=end.tzinfo)
    last_end = epoch + every * -(-(end - epoch) // every)
    start = last_end - every * count
    values: list[float | None] = [None] * count
    for p in points:
        i = -(-(p.at - start) // every) - 1
        if 0 <= i < count:
            values[i] = round(p.value, 1)
    return Band(start=start, bucket_seconds=int(every.total_seconds()), values=values)


def _host(h: HostMetrics, end: datetime, span: HostSpan) -> UsageHost:
    return UsageHost(
        host=h.host,
        reporting=h.reporting,
        cores=h.cores,
        mem_used_bytes=h.mem_used_bytes,
        mem_total_bytes=h.mem_total_bytes,
        cpu=CpuBands(
            user=_band(band_points(h.cpu, HostBand.USER), end, span),
            system=_band(band_points(h.cpu, HostBand.SYSTEM), end, span),
            iowait=_band(band_points(h.cpu, HostBand.IOWAIT), end, span),
        ),
        mem=MemBands(
            used=_band(band_points(h.mem, HostBand.USED), end, span),
            cache=_band(band_points(h.mem, HostBand.CACHE), end, span),
        ),
        swap=_band(h.swap, end, span),
    )


def _hit_percent(read: int | None, prompt: float | None) -> float | None:
    """read / prompt x 100, held to 0-100; null when either is unknown or nothing was sent."""
    if read is None or prompt is None or not prompt > 0:
        return None
    return min(max(100.0 * read / prompt, 0.0), 100.0) + 0.0


def _prompt(c: CacheRow) -> float | None:
    return bounded_sum((c.input, c.read, c.write_5m, c.write_1h), MAX_COUNT)


def _count(values: list[int | None]) -> int | None:
    total = bounded_sum(values, MAX_COUNT)
    return None if total is None else int(total)


def _cache_total(rows: list[CacheRow]) -> CacheFigures:
    """Every model together; saved leaves out unpriced models, and is unknown when a priced
    model's figure is or no model has a price (as the page's header shows it)."""
    known = [c.saved_usd for c in rows if c.saved_usd is not None]
    unknown = any(c.priced and c.saved_usd is None for c in rows) or (
        bool(rows) and not known
    )
    saved = bounded_sum(known, MAX_USD)
    read = _count([c.read for c in rows])
    return CacheFigures(
        input=_count([c.input for c in rows]),
        read=read,
        write_5m=_count([c.write_5m for c in rows]),
        write_1h=_count([c.write_1h for c in rows]),
        hit_percent=_hit_percent(read, bounded_sum(map(_prompt, rows), MAX_COUNT)),
        saved_usd=None if unknown else saved,
    )


class UsageApiCoreService:
    """The six usage reads."""

    @staticmethod
    async def overview() -> UsageOverview:
        snap, stale = await _snapshot()
        return UsageOverview(
            read_at=snap.read_at,
            stale=stale,
            spend=SpendNow(
                today=snap.spend.today,
                week=snap.spend.week,
                month=snap.spend.month,
                rate_hour=snap.rate_hour,
            ),
            windows=windows_for(snap.read_at, ZoneInfo(settings.default_timezone)),
            tokens=snap.tokens,
            activity=snap.activity,
            share=[
                s.model_copy(update={"source": shown_name(s.source)})
                for s in snap.share
            ],
            spark=_spark(snap.spark),
        )

    @staticmethod
    async def sessions() -> UsageSessions:
        snap, stale = await _snapshot()
        active = snap.active[:SESSION_ROWS]
        live = await InsightsCoreService.live_series(
            {s.session_id for s in active}, snap.read_at
        )
        start = context_start(snap.read_at)
        by_session = (
            {} if live is None else strips(live, start, [s.session_id for s in active])
        )
        # The subagents seen last, over every session listed.
        newest = sorted((a.at for s in active for a in s.subagents), reverse=True)
        since = newest[SESSION_AGENTS - 1] if len(newest) >= SESSION_AGENTS else None
        left = SESSION_AGENTS

        def listed(agents: list[AgentContext]) -> list[SessionAgent]:
            nonlocal left
            kept = [a for a in agents if since is None or a.at >= since][:left]
            left -= len(kept)
            return [
                SessionAgent(
                    label=shown_name(a.label),
                    model=shown_name(a.model),
                    tokens=a.tokens,
                    at=a.at,
                )
                for a in kept
            ]

        return UsageSessions(
            read_at=snap.read_at,
            stale=stale,
            context_start=None if live is None else start,
            sessions=[
                UsageSession(
                    session_id=shown_name(s.session_id),
                    host=shown_name(s.host),
                    repo=shown_name(s.repo),
                    model=shown_name(s.model) if s.model else s.model,
                    usd=s.usd,
                    last_seen=s.last_seen,
                    context_tokens=s.context_tokens,
                    hook_ms=s.hook_ms,
                    subagents=listed(s.subagents),
                    context=by_session.get(s.session_id, []),
                )
                for s in active
            ],
            more=snap.active_more + len(snap.active) - len(active),
        )

    @staticmethod
    async def insights(now: datetime) -> UsageInsights:
        """The last day's insights, and what Today says is past a threshold: stale when today's
        checks are an earlier read's. InsightsUnavailableError when the store cannot be read."""
        found = await InsightsCoreService.figures(InsightRange.DAY, now)
        checks = await InsightsCoreService.today(now)
        if checks is None:
            raise InsightsUnavailableError("today's checks")
        by_runs = sorted(found.tools, key=lambda t: -t.runs)
        return UsageInsights(
            read_at=now,
            stale=checks_kept(checks, now),
            hooks=[
                InsightHook(
                    name=shown_name(h.hook),
                    runs=h.runs,
                    total_ms=h.total_ms,
                    p50_ms=h.p50_ms,
                    p90_ms=h.p90_ms,
                    hot=thresholds.hook_hot(h),
                )
                for h in found.hooks[:INSIGHT_ROWS]
            ],
            tools=[
                InsightTool(
                    name=shown_name(t.tool),
                    runs=t.runs,
                    failed=t.failed,
                    p50_ms=t.p50_ms,
                    p90_ms=t.p90_ms,
                    hot=thresholds.failure_hot(t.runs, t.failed),
                )
                for t in by_runs[:INSIGHT_ROWS]
            ],
            agent_types=[
                InsightAgent(
                    name=shown_name(s.agent_type),
                    runs=s.runs,
                    p50_ms=s.p50_ms,
                    p90_ms=s.p90_ms,
                )
                for s in found.subagents[:INSIGHT_ROWS]
            ],
            skills=[
                InsightCount(name=shown_name(s.item), count=s.count)
                for s in found.skills[:INSIGHT_ROWS]
            ],
            compactions=sum(k.count for k in found.compaction_kinds),
            alerts=[
                shown_name(a.line, LINE_SHOWN, LINE_BYTES)
                for a in thresholds.today_findings(checks, named=TOOLS_NAMED)
            ],
        )

    @staticmethod
    async def requests(limit: int) -> UsageRequests:
        snap, stale = await _snapshot()
        return UsageRequests(
            read_at=snap.read_at,
            stale=stale,
            requests=[
                r.model_copy(
                    update={
                        "host": shown_name(r.host),
                        "repo": shown_name(r.repo),
                        "model": shown_name(r.model),
                    }
                )
                for r in snap.requests[:limit]
            ],
        )

    @staticmethod
    async def breakdown(by: BreakdownDimension) -> UsageBreakdown:
        snap, stale = await _snapshot(by)
        return UsageBreakdown(
            read_at=snap.read_at,
            stale=stale,
            by=snap.breakdown_by,
            rows=[
                r.model_copy(update={"label": shown_name(r.label)})
                for r in snap.breakdown
            ],
        )

    @staticmethod
    async def hosts(span: HostSpan, sort: HostSort) -> UsageHosts:
        """The pinned servers, as web Today draws them."""
        snap, stale = await _snapshot(span=span)
        pinned = await HostPinsCoreService.pinned()
        return UsageHosts(
            read_at=snap.read_at,
            stale=stale,
            span=snap.host_span,
            sort=sort,
            hosts=[
                _host(h, snap.read_at, snap.host_span)
                for h in sorted_hosts(
                    [h for h in snap.hosts if h.host in pinned],
                    sort,
                    fresh_since(snap.read_at, snap.host_span),
                )
            ],
        )

    @staticmethod
    async def today() -> UsageToday:
        snap, stale = await _snapshot()
        cache = snap.cache
        return UsageToday(
            read_at=snap.read_at,
            stale=stale,
            cache=None
            if cache is None
            else [
                CacheModel(
                    model=shown_name(c.model),
                    input=c.input,
                    read=c.read,
                    write_5m=c.write_5m,
                    write_1h=c.write_1h,
                    hit_percent=_hit_percent(c.read, _prompt(c)),
                    saved_usd=c.saved_usd,
                )
                for c in cache
            ],
            cache_total=None if cache is None else _cache_total(cache),
            latency=None
            if snap.latency is None
            else [
                r.model_copy(update={"model": shown_name(r.model)})
                for r in snap.latency
            ],
            tools=None
            if snap.tools is None
            else [
                UsageTool(
                    tool=shown_name(t.tool),
                    ran=t.ran,
                    rejected=t.rejected,
                    failed=t.failed,
                    ms=t.ms,
                    slowest_ms=t.slowest_ms,
                )
                for t in snap.tools[:TODAY_ROWS]
            ],
            hooks=None
            if snap.hooks is None
            else UsageHooks(runs=snap.hooks.runs, ms=snap.hooks.ms),
            code=[
                r.model_copy(update={"repo": shown_name(r.repo)})
                for r in snap.code[:TODAY_ROWS]
            ],
        )
