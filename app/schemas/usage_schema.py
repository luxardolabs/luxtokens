"""The usage snapshot: what the core service reads from the store (and the host charts from
InfluxDB), as typed DTOs."""

from datetime import datetime
from typing import NamedTuple

from pydantic import BaseModel

from app.models.enum_model import BreakdownDimension, HostBand, HostSpan

NONE_LABEL = "(none)"


class Kept[V](NamedTuple):
    """An answer and the instant it was read at."""

    read_at: datetime
    value: V


class SpendWindows(BaseModel):
    """The UTC start instant of each spend window."""

    today: datetime
    week: datetime
    month: datetime


class SpendTotals(BaseModel):
    """API-equivalent USD summed over each window (Chicago calendar boundaries)."""

    today: (
        float | None
    )  # None: the sum came back out of range (a dirty point); shown as –
    week: float | None
    month: float | None


class SparkPoint(BaseModel):
    """One chart bucket for one model: the window's end and the USD that model spent in it."""

    at: datetime
    model: str
    usd: float | None  # None: a dirty point summed into the bucket


class MetricPoint(BaseModel):
    """One bucket's mean of a host metric, in percent (the bucket is the span's HostSpan.every)."""

    at: datetime
    value: float


class BandSeries(BaseModel):
    """One band of a host chart over the span, in time order, in percent of the whole."""

    band: HostBand
    points: list[MetricPoint]


class HostMetrics(BaseModel):
    """One host's CPU and memory use over the chart span (Telegraf, bucket `system`)."""

    host: str
    # False once it has sent nothing for 15 minutes: switched off, or its agent stopped.
    reporting: bool = True
    # When it last sent a figure, None when it sent none over the span.
    last_at: datetime | None = None
    # Stacked from the bottom, in this order: user, system, iowait (percent of all CPU time).
    cpu: list[BandSeries] = []
    # Stacked from the bottom: used, then cache (cached + buffered), in percent of total memory.
    mem: list[BandSeries] = []
    # Swap in use, in percent of swap (a line over the memory bands).
    swap: list[MetricPoint] = []
    # The latest absolute sizes (None when the host sent none in the last 15 minutes).
    cores: int | None = None
    mem_used_bytes: int | None = None
    mem_total_bytes: int | None = None


class ShareRow(BaseModel):
    """Today's spend for one `query_source` (main, subagent, auxiliary, ...)."""

    source: str
    usd: (
        float | None
    )  # None: the sum came back out of range (a dirty point); shown as –


class BreakdownRow(BaseModel):
    """Today's spend for one value of the breakdown tag; a missing tag is NONE_LABEL."""

    label: str
    usd: (
        float | None
    )  # None: the sum came back out of range (a dirty point); shown as –
    # How many values this row sums: 0 for a value's own row, more for the last row of a long list.
    merged: int = 0


class AgentContext(BaseModel):
    """One agent's context size: the tokens its latest request sent (input + cache read +
    cache creation). `main` is the session's main agent; otherwise a subagent."""

    label: str
    main: bool
    tokens: int | None  # None: a part of it was not a sane count; shown as –
    at: datetime
    model: str = NONE_LABEL


class ActiveSession(BaseModel):
    """A session with metric points in the last few minutes, its cost so far, and its agents'
    context sizes."""

    session_id: str
    host: str
    repo: str
    usd: (
        float | None
    )  # None: the sum came back out of range (a dirty point); shown as –
    last_seen: datetime
    context_tokens: int | None = None
    # The model of the main agent's latest request (None when none was seen).
    model: str | None = None
    subagents: list[AgentContext] = []
    # The time its hooks took today (ms); None when hooks could not be read, or a dirty count.
    hook_ms: int | None = None


class RequestRow(BaseModel):
    """One `api_request` event, reduced to the fields the ticker shows."""

    at: datetime
    model: str
    host: str
    repo: str
    usd: float | None  # None: not a sane amount; shown as –
    # None: not a sane count; shown as –.
    output_tokens: int | None
    duration_ms: int | None
    # What the request sent: input + cache read + cache creation tokens.
    context_tokens: int | None = 0


class TokenTotals(BaseModel):
    """Today's tokens by type."""

    input: (
        int | None
    )  # None: the sum came back out of range (a dirty point); shown as –
    output: int | None
    cache_read: int | None
    cache_creation: int | None
    # Tokens of any other type, or of none.
    other: int | None = 0

    @property
    def total(self) -> int | None:
        """Every token, whatever its type; None when any part is unknown."""
        parts = (
            self.input,
            self.output,
            self.cache_read,
            self.cache_creation,
            self.other,
        )
        return None if any(p is None for p in parts) else sum(p or 0 for p in parts)


class CacheRow(BaseModel):
    """Today's prompt tokens for one model by how they were sent, and the API-equivalent USD
    caching saved against plain input (None when the model's prices are not known)."""

    model: str
    # None: a dirty count, or a sum past MAX_COUNT; shown as –.
    input: int | None
    read: int | None
    write_5m: int | None
    write_1h: int | None
    saved_usd: float | None
    # Whether CACHE_PRICES lists the model: an unpriced model's saved is None by design, a priced
    # one's None means its figure was not a sane amount.
    priced: bool = False


class Spread(BaseModel):
    """A time's typical (p50) and worst (p95) value, in milliseconds."""

    p50: int
    p95: int


class LatencyRow(BaseModel):
    """Today's request times for one model: time to first token and whole request (None when
    no request reported that time)."""

    model: str
    requests: int
    ttft_ms: Spread | None
    took_ms: Spread | None


class ToolRow(BaseModel):
    """Today's use of one tool: permission decisions and rejections, runs, failed runs, the time
    its runs took in all, and its slowest run (ms)."""

    tool: str
    # None: a dirty count, or a sum past MAX_COUNT; shown as –.
    decided: int | None
    rejected: int | None
    ran: int | None
    failed: int | None
    ms: int | None
    slowest_ms: int | None


class HookTotals(BaseModel):
    """Today's hook runs and the time they took, in all and per session id (ms)."""

    # None: a dirty count, or a sum past MAX_COUNT; shown as –.
    runs: int | None
    ms: int | None
    by_session: dict[str, int | None]


class RepoCode(BaseModel):
    """Today's code output in one repo (NONE_LABEL: sessions outside a repo)."""

    repo: str
    # None: the sum came back out of range (a dirty point); shown as –.
    lines_added: int | None
    lines_removed: int | None
    commits: int | None


class Activity(BaseModel):
    """Today's other counters."""

    # None: the sum came back out of range (a dirty point); shown as –.
    lines_added: int | None
    lines_removed: int | None
    commits: int | None
    sessions: int | None


class UsageSnapshot(BaseModel):
    """Everything the page shows, read at one instant."""

    read_at: datetime
    spend: SpendTotals
    # USD spent in the last hour (None: a dirty point summed in; shown as –).
    rate_hour: float | None = 0.0
    spark: list[SparkPoint]
    share: list[ShareRow]
    breakdown_by: BreakdownDimension
    breakdown: list[BreakdownRow]
    # How far back `hosts` reaches, and so the span its charts are drawn over.
    host_span: HostSpan = HostSpan.H6
    active: list[ActiveSession]
    # How many more sessions are active than `active` lists.
    active_more: int = 0
    requests: list[RequestRow]
    tokens: TokenTotals
    activity: Activity
    hosts: list[HostMetrics]
    # Each None when its query failed:
    # Q_CACHE feeds cache and latency, Q_TOOLS tools, Q_HOOKS hooks.
    cache: list[CacheRow] | None = None
    latency: list[LatencyRow] | None = None
    tools: list[ToolRow] | None = None
    hooks: HookTotals | None = None
    code: list[RepoCode] = []
