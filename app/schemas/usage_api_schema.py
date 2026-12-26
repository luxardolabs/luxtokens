"""The usage reads' answers (docs/API.md, "Usage reads"): what the web page shows, as raw values."""

from datetime import date, datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel

from app.models.enum_model import (
    BreakdownDimension,
    HistoryDimension,
    HostSort,
    HostSpan,
    RangePreset,
    StackBy,
    TrendGroup,
    TrendMeasure,
)
from app.schemas.usage_schema import (
    Activity,
    BreakdownRow,
    LatencyRow,
    RepoCode,
    RequestRow,
    ShareRow,
    SpendWindows,
    TokenTotals,
)


def _preset(value: RangePreset) -> RangePreset:
    if value is RangePreset.CUSTOM:
        raise ValueError("range is one of 7d, 30d, 90d, mtd, last-month or all")
    return value


# A trends read's range: a preset the page offers (a custom range is the page's own form).
TrendPreset = Annotated[RangePreset, AfterValidator(_preset)]


class UsageRead(BaseModel):
    """When the board an answer comes from was read, and whether it is the last good one kept
    while the source fails; and the version of the reading display's settings (its config
    call's `config_version`): a display reads its config again when the two differ, so a
    changed setting reaches it at its next data read."""

    read_at: datetime
    stale: bool
    config_version: str = ""


class SpendNow(BaseModel):
    """USD spent in each Chicago calendar window, and in the last hour."""

    today: float | None
    week: float | None
    month: float | None
    rate_hour: float | None


class SparkModel(BaseModel):
    """One model family's spend in each bucket (null: a dirty point summed into it)."""

    model: str
    usd: list[float | None]


class Spark(BaseModel):
    """The last 6 h of spend, by model family, over equal buckets from `start`."""

    start: datetime | None
    bucket_seconds: int
    models: list[SparkModel]


class UsageOverview(UsageRead):
    spend: SpendNow
    windows: SpendWindows
    tokens: TokenTotals
    activity: Activity
    share: list[ShareRow]
    spark: Spark


# How many minutes a context strip holds (the last hour); the most agents a session sends (its
# main agent and its subagents with the latest requests); and the most points the whole answer
# sends, every session's main agent before any subagent, so the answer stays well within the
# display's read (32 sessions with a full hour each come to about 30 KB).
CONTEXT_POINTS = 60
CONTEXT_AGENTS_MAX = 4
CONTEXT_POINTS_MAX = 900


class SessionAgent(BaseModel):
    """A subagent of a session: its context size at its latest request."""

    label: str
    model: str
    tokens: int | None
    at: datetime


class AgentStrip(BaseModel):
    """One agent's context over the last hour, as web Today's strip draws it: for each minute it
    made a request, [the minute's index from UsageSessions.context_start, its largest context in
    thousands of tokens, rounded], oldest first. A minute with no request is not sent. `model`
    is the agent's model (its line's colour), null when the store has not named one."""

    label: str
    main: bool
    model: str | None
    points: list[tuple[int, int]]


class UsageSession(BaseModel):
    session_id: str
    host: str
    repo: str
    model: str | None
    usd: float | None
    last_seen: datetime
    context_tokens: int | None
    hook_ms: int | None
    subagents: list[SessionAgent]
    # The main agent first, then each subagent; empty when none made a request in the hour, or
    # the hour could not be read.
    context: list[AgentStrip] = []


class UsageSessions(UsageRead):
    # The strips' first minute (index 0) and their step: CONTEXT_POINTS minutes, the last the
    # minute read_at falls in. None when the hour could not be read.
    context_start: datetime | None = None
    context_step_seconds: int = 60
    sessions: list[UsageSession]
    # How many more sessions are active than `sessions` lists.
    more: int = 0


class InsightHook(BaseModel):
    """A hook over the last day: its runs, their time in all, a typical (p50) and slow (p90) run,
    and whether it is past a threshold (settings.thresholds)."""

    name: str
    runs: int
    total_ms: float
    p50_ms: float | None
    p90_ms: float | None
    hot: bool


class InsightTool(BaseModel):
    """A tool over the last day: its runs and failures, a typical and slow run, and whether it
    fails past the threshold."""

    name: str
    runs: int
    failed: int
    p50_ms: float | None
    p90_ms: float | None
    hot: bool


class InsightAgent(BaseModel):
    """A subagent type over the last day: its runs, and a typical and slow run."""

    name: str
    runs: int
    p50_ms: float | None
    p90_ms: float | None


class InsightCount(BaseModel):
    """How often something was used."""

    name: str
    count: int


# The most rows each list of the insights answer sends.
INSIGHT_ROWS = 8
# What an answer lists at most, so it fits the display that reads it: each of /today's tables;
# the sessions, the subagents under all of them, and the agents with a strip.
TODAY_ROWS = 18
SESSION_ROWS = 32
SESSION_AGENTS = 48


class UsageInsights(UsageRead):
    """The last day of the agents' work, as the web's Insights shows it: the hooks with the most
    time, the tools, subagent types and skills used most, the compactions, and one line for each
    thing past a threshold (as Today says it)."""

    hooks: list[InsightHook]
    tools: list[InsightTool]
    agent_types: list[InsightAgent]
    skills: list[InsightCount]
    compactions: int
    alerts: list[str]


class UsageRequests(UsageRead):
    requests: list[RequestRow]


class UsageBreakdown(UsageRead):
    by: BreakdownDimension
    rows: list[BreakdownRow]


class Band(BaseModel):
    """One band of a host chart: the mean percent in each bucket from `start` (null: no point)."""

    start: datetime
    bucket_seconds: int
    values: list[float | None]


class CpuBands(BaseModel):
    user: Band
    system: Band
    iowait: Band


class MemBands(BaseModel):
    used: Band
    cache: Band


class UsageHost(BaseModel):
    host: str
    # False once it has sent nothing for 15 minutes; its cores and sizes are then null.
    reporting: bool
    cores: int | None
    mem_used_bytes: int | None
    mem_total_bytes: int | None
    cpu: CpuBands
    mem: MemBands
    swap: Band


class UsageHosts(UsageRead):
    span: HostSpan
    sort: HostSort
    hosts: list[UsageHost]


class CacheFigures(BaseModel):
    """Prompt tokens by how they were sent, the share read from cache (0-100), and the USD
    caching saved."""

    input: int | None
    read: int | None
    write_5m: int | None
    write_1h: int | None
    hit_percent: float | None
    saved_usd: float | None


class CacheModel(CacheFigures):
    model: str


class UsageTool(BaseModel):
    tool: str
    ran: int | None
    rejected: int | None
    failed: int | None
    ms: int | None
    slowest_ms: int | None


class UsageHooks(BaseModel):
    runs: int | None
    ms: int | None


class UsageToday(UsageRead):
    cache: list[CacheModel] | None
    cache_total: CacheFigures | None
    latency: list[LatencyRow] | None
    tools: list[UsageTool] | None
    hooks: UsageHooks | None
    code: list[RepoCode]


class TrendRange(BaseModel):
    """The days the answer covers (Chicago days, both ends included)."""

    start: date
    end: date
    days: int


class TrendCard(BaseModel):
    """One total over the range, the same total over the period before it (null: nothing to
    compare), and the change in percent (null: no change can be stated)."""

    value: float | None
    previous: float | None
    change_percent: float | None


class TrendCards(BaseModel):
    spend: TrendCard
    tokens: TrendCard
    sessions: TrendCard
    lines_added: TrendCard
    commits: TrendCard
    # The share of the prompt the cache served, in percent, and what caching saved at the least,
    # in USD (as web Trends shows them with the tokens measure), whatever the measure asked.
    cache_hit_percent: TrendCard
    cache_saved_usd: TrendCard


class TrendPulse(BaseModel):
    """A fixed comparison: this week against the same days last week, or this month so far
    against the same days last month."""

    label: str
    start: date
    end: date
    previous_start: date
    previous_end: date
    cards: TrendCards


class TrendSeries(BaseModel):
    """One stacked part of every bar: the key its values are found by in `parts`, its label, and
    its color as a palette key (`m-1`, `seg-2`, ...)."""

    key: str
    label: str
    color: str


class TrendBar(BaseModel):
    """One day, week or month: its first day, its total, each part, and whether only a part of it
    is in the range (today is in it, or the range starts or ends inside it)."""

    start: date
    total: float | None
    parts: dict[str, float | None]
    partial: bool


class HourWeek(BaseModel):
    """Spend by weekday (Monday first) and hour of the display zone, summed over the range's
    last days (`clipped`: the range was longer than that)."""

    values: list[list[float | None]]
    clipped: bool


class CalendarDay(BaseModel):
    """One day's figure of the measure; `has_data` is false before the first day with data."""

    date: date
    value: float | None
    has_data: bool


class TrendCalendar(BaseModel):
    days: list[CalendarDay]


class UsageTrends(UsageRead):
    range: TrendRange
    period_label: str
    measure: TrendMeasure
    group: TrendGroup
    stack: StackBy
    unit: str
    filters: dict[HistoryDimension, list[str]]
    # Each dimension's values a client can offer as filters, as the Trends page's menu offers
    # them (history_core_service.filter_values); a dimension with nothing to choose is absent.
    filter_values: dict[HistoryDimension, list[str]]
    cards: TrendCards
    pulse: list[TrendPulse]
    run_rate: float | None
    series: list[TrendSeries]
    bars: list[TrendBar]
    avg7: list[float | None]
    line_label: str
    hour_week: HourWeek | None
    # Why `hour_week` is null (history_core_service.hours_beside); empty when it is not.
    hour_week_note: str = ""
    calendar: TrendCalendar
