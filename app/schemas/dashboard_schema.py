"""What the dashboard template renders: the usage snapshot shaped for display."""

from datetime import datetime

from pydantic import BaseModel

from app.models.enum_model import DetailView, HostBand, HostSort, HostSpan
from app.schemas.context_chart_schema import ContextChart
from app.schemas.insights_view_schema import AlertRow
from app.schemas.usage_schema import (
    Activity,
    HookTotals,
    RepoCode,
    SpendTotals,
    TokenTotals,
)


class ShareBar(BaseModel):
    """One segment of the main/subagent bar. `color` is its colour index: its place for the first
    four, 5 for every one after them."""

    source: str
    usd: float | None
    percent: float | None  # None: the total it is a share of is unknown; shown as –
    color: int


class BreakdownBar(BaseModel):
    """One breakdown row with its share of today's total. `color` is its slice's colour index in
    the donut: its rank for the four largest, 5 (the "other" slice) for every row after them."""

    label: str
    usd: float | None
    percent: float | None  # None: the total it is a share of is unknown; shown as –
    color: int


class DonutSlice(BaseModel):
    """One slice of a donut, on a ring of length 100 that starts at twelve o'clock and runs
    clockwise: where it starts and how long it is (the gap after it already taken off), and its
    colour index (1 to 4 by rank, 5 for "other")."""

    rank: int
    start: float
    length: float


class Donut(BaseModel):
    """A whole divided into its parts; no slices draws the bare track (nothing, or an unknown
    amount)."""

    slices: list[DonutSlice]


class ChartLayer(BaseModel):
    """One model family's band in the stacked spend chart, its 6 h total, and its SVG paths: the
    top edge (`line`, a smooth curve), the band under it down to the band beneath (`area`), and
    the id of the gradient that fills the area (full color at the chart's top, fading down)."""

    label: str
    color: int
    line: str
    area: str
    fade_id: str
    usd: (
        float | None
    )  # None: a dirty bucket in this band (drawn as 0, its total shown as –)


class SpendChart(BaseModel):
    """Spend per 5 minutes over 6 h, stacked by model, over a fixed viewBox."""

    width: int
    height: int
    layers: list[ChartLayer]
    rate_per_hour: float | None  # the last hour's USD; None: a dirty point in it


class SubagentRow(BaseModel):
    """One subagent under its session: its name, model and context size in tokens."""

    label: str
    model_name: str
    model_color: int
    context_tokens: int | None  # None: not a sane count; shown as –
    # At or past the fleet's context warning (85% of the model's window): drawn red.
    context_hot: bool = False


class ActiveRow(BaseModel):
    """One live session: host, repo, the session id's first characters, the main agent's model
    and context size (empty / None when no main-agent request was seen), when it was last seen,
    its cost so far, and its subagents."""

    host_short: str
    repo: str
    model_name: str
    model_color: int
    last_seen: datetime
    usd: float | None
    context_tokens: int | None
    # A main-agent request was seen: its context is shown (– when unknown); otherwise empty.
    main_seen: bool = False
    subagents: list[SubagentRow]
    # At or past the fleet's context warning (85% of the model's window): drawn red.
    context_hot: bool = False
    # The time its hooks took today (ms); None when unknown (shown as –).
    hook_ms: int | None = None


class TickerRow(BaseModel):
    """One request in the ticker: when, model, host, repo, cost, context sent, output, time."""

    at: datetime
    model_name: str
    model_color: int
    host_short: str
    repo: str
    usd: float | None
    context_tokens: int | None  # None: not a sane count; shown as –
    output_tokens: int | None
    seconds: float | None


class ToggleOption(BaseModel):
    """One toggle button (a breakdown, or a detail table): its label, the panel URL it loads, and
    whether it is the shown one."""

    label: str
    url: str
    selected: bool


class BandShape(BaseModel):
    """One unbroken run of a stacked band of a host chart: an SVG polygon on the chart's 0-100%
    scale."""

    band: HostBand
    points: str


class HostPanel(BaseModel):
    """One host's CPU and memory over the chart span: stacked bands on a 0-100% scale (CPU:
    user, system, iowait; memory: used, cache) and a swap line over the memory bands, each blank
    where the host sent nothing."""

    host_short: str
    cpu_label: str
    # What the CPU percentage is of: "of 32 cores" (empty when unknown).
    cpu_size: str
    mem_label: str
    # Memory in absolute terms: "38.2 / 125 GiB" (empty when unknown).
    mem_size: str
    cpu_bands: list[BandShape]
    mem_bands: list[BandShape]
    # A polyline per unbroken run of points.
    swap_lines: list[str]
    # Swap in use as a whole percent (empty when the host sent none).
    swap_label: str = ""
    width: int
    height: int


class CacheModelRow(BaseModel):
    """One model's cache use today: how much of its prompt came from cache, and what that saved
    (None when its prices are not known)."""

    model_name: str
    model_color: int
    hit_percent: float | None  # None: a count is unknown; shown as –
    read_tokens: int | None
    saved_usd: float | None


class CachePanel(BaseModel):
    """Today's cache hit rate (cache read over every prompt token) and dollars saved, overall
    and per model. `saved_usd` sums the models whose prices are known."""

    hit_percent: float | None
    saved_usd: (
        float | None
    )  # None: a priced model's figure is unknown, or the sum is not sane
    models: list[CacheModelRow]


class LatencyLine(BaseModel):
    """One model's request times today, in ms: time to first token and whole request, typical
    (p50) and worst (p95); None when no request reported that time."""

    model_name: str
    model_color: int
    requests: int
    ttft_p50: int | None
    ttft_p95: int | None
    took_p50: int | None
    took_p95: int | None


class ToolLine(BaseModel):
    """One tool today: runs, rejected permission decisions, the share of runs that failed (and
    whether that is past the threshold), and a typical (p50), slow (p90) and slowest run (ms).
    None: unknown (a dirty count, or not read), or no run to divide by."""

    tool: str
    runs: int | None
    rejected: int | None
    fail_percent: float | None
    failing: bool = False
    p50_ms: float | None
    p90_ms: float | None
    slowest_ms: int | None


class DashboardView(BaseModel):
    """The whole panel."""

    available: bool = True
    refresh_url: str
    # The page itself, for the pop-out button (opened in a window of its own).
    page_url: str
    read_at: datetime
    stale: bool
    spend: SpendTotals
    spark: SpendChart
    share: list[ShareBar]
    breakdown_options: list[ToggleOption]
    # Which of today's detail tables is shown, and the toggle between them.
    detail: DetailView = DetailView.CACHE
    detail_options: list[ToggleOption] = []
    breakdown: list[BreakdownBar]
    # The breakdown's donut, its total, shown in its middle (None: unknown), and what it says it is.
    donut: Donut = Donut(slices=[])
    breakdown_total: float | None = None
    donut_label: str = "today's spend"
    active: list[ActiveRow]
    active_more: int = 0
    # The active sessions' agents' context over the last hour; None when it could not be read, and
    # when an earlier read's stands in for one that failed, the time of that read.
    context: ContextChart | None = None
    context_kept_at: datetime | None = None
    requests: list[TickerRow]
    tokens: TokenTotals
    activity: Activity
    # The pinned servers.
    hosts: list[HostPanel]
    # Whether any server's figures were read: without, the section is left out.
    hosts_read: bool = False
    # How many servers are not pinned, and the page that lists every one.
    hosts_more: int = 0
    servers_url: str = ""
    # Two servers to a row, each chart with its percentage alone.
    hosts_two_across: bool = False
    # How far back the host charts reach, and the buttons that choose it.
    host_span: HostSpan = HostSpan.H6
    span_options: list[ToggleOption] = []
    # The order of `hosts`, and the buttons that choose it.
    host_sort: HostSort = HostSort.NAME
    sort_options: list[ToggleOption] = []
    # None when today's cache figures could not be read.
    cache: CachePanel | None
    # Each None when its figures could not be read today.
    latency: list[LatencyLine] | None = None
    tools: list[ToolLine] | None = None
    hooks: HookTotals | None = None
    # Each thing past a threshold today (settings.thresholds), drawn as its own section; empty
    # when nothing is, or when today's checks could not be read (`alerts_unread`). When an earlier
    # read's stand in for one that failed, the time of that read.
    alerts: list[AlertRow] = []
    alerts_unread: bool = False
    alerts_kept_at: datetime | None = None
    # Today's code output per repo, the most lines first.
    code: list[RepoCode] = []


class DashboardUnavailable(BaseModel):
    """The usage could not be read and there is nothing earlier to show."""

    available: bool = False
    refresh_url: str
    # The page itself, for the pop-out button in the top bar.
    page_url: str
    reason: str
