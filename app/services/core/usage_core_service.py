"""Claude Code usage from the telemetry store: spend windows, breakdowns, live sessions; and the
hosts' CPU and memory from InfluxDB (Telegraf, bucket `system`).

Every metric value is a per-60 s DELTA, so every figure is a sum over its window, never the
last value. Windows are the display zone's calendar boundaries (midnight, Monday, the 1st)
converted to UTC instants, and never start before DATA_FLOOR: points before it are the pipeline's
untagged test data.
"""

# file-size: one domain, the usage page's snapshot read from the store and InfluxDB and served from its one board; split-plan's clusters (read, day) are steps of that read with no entity of their own, and its size is in _cycle_read, _base_from and _run; its store reads come from usage_store_core_service, and an InfluxDB left unset is the read's own case (no host reads); the bounds on what one export can make it hold (the largest values, the rest as one) are the same read's; the hosts, whether each is reporting and when it last did, are one part of that read, with no lifecycle or actor of their own; what the day read keeps when a query fails (each query's rows with their own read time), and when it is made again, follow from the base read beside it, and readiness is a question about the same board: how long its cycle may take after its last read, a viewer's return or midnight — 1899

import asyncio
import contextlib
import itertools
import json
import logging
import math
import traceback
from collections.abc import Awaitable, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

import aiohttp
from influxdb_client.client.exceptions import InfluxDBError
from influxdb_client.client.flux_csv_parser import FluxQueryException
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import NOT_INFLUX, AnyOf, InfluxAnswerError, influx
from app.core.cache_prices import (
    CACHE_PRICES,
    LONG_PROMPT,
    cache_saved_usd,
)
from app.core.config import settings
from app.crud import usage_crud
from app.crud.usage_crud import Row
from app.models.enum_model import BreakdownDimension, HostBand, HostSpan
from app.schemas.usage_schema import (
    NONE_LABEL,
    ActiveSession,
    Activity,
    AgentContext,
    BandSeries,
    BreakdownRow,
    CacheRow,
    HookTotals,
    HostMetrics,
    Kept,
    LatencyRow,
    MetricPoint,
    RepoCode,
    RequestRow,
    ShareRow,
    SparkPoint,
    SpendTotals,
    SpendWindows,
    Spread,
    TokenTotals,
    ToolRow,
    UsageSnapshot,
)
from app.services.core._usage_shared_reads import SharedRead
from app.services.core.usage_order_core_service import merged_label
from app.services.core.usage_store_core_service import (
    STORE_ERRORS,
    Params,
    StoreRead,
    store,
)

logger = logging.getLogger(__name__)

DATA_FLOOR = datetime(2026, 11, 20, 20, 38, tzinfo=UTC)
ACTIVE_WINDOW = timedelta(minutes=5)
# How far back an active session's cost is summed.
SESSION_LOOKBACK = timedelta(days=30)
SPARK_SPAN = timedelta(hours=6)
RATE_WINDOW = timedelta(hours=1)
REQUESTS_LOOKBACK = timedelta(hours=1)
# The most the usage API answers (its `limit`); the page draws fewer.
REQUESTS_SHOWN = 100
# What one read keeps of a list: the largest models and sources, the rest summed into one row;
# the active sessions that cost the most; and, over every session, the subagents seen last.
VALUES_SHOWN = 18
SESSIONS_SHOWN = 40
SUBAGENTS_SHOWN = 100
# The agents whose latest request the context read takes, the main ones first.
AGENTS_READ = 2000

BREAKDOWN_TAGS: Mapping[BreakdownDimension, str] = {
    BreakdownDimension.REPO: "vcs.repository.name",
    BreakdownDimension.HOST: "host.name",
    BreakdownDimension.MODEL: "model",
    BreakdownDimension.SKILL: "skill.name",
    BreakdownDimension.MCP: "mcp_server.name",
    BreakdownDimension.EFFORT: "effort",
    BreakdownDimension.USER: usage_crud.USER_TAG,
}

# Numbers arrive from many machines' OTel senders. A total that comes back outside these bounds, or
# NaN / +Inf, is "no value" (shown as –), never a figure and never a 500.
MAX_USD = 1e9
MAX_COUNT = 10**15

COST = usage_crud.COST
# The spend chart's bucket.
SPARK_EVERY = timedelta(minutes=5)
# How many models the chart's read keeps apart, and how many values a breakdown lists: the largest,
# with the rest summed into one (the page draws 4 bands; a display takes an answer of 32 KB).
SPARK_MODELS = 20
BREAKDOWN_ROWS = 50
# How long the first board waits for the host charts (InfluxDB) once the spend is read.
HOSTS_WAIT_S = 2.0


def _span(p: Params) -> tuple[datetime, datetime]:
    """A read's range: [start, stop)."""
    return p.time("start"), p.time("stop")


def _total_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.metric_total(db, COST, *_span(p))


def _sums_read(
    names: tuple[str, ...], tags: tuple[str, ...], *, by_name: bool = False
) -> StoreRead:
    """A read of the sums of `names` per combination of `tags` over the range."""

    def run(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
        return usage_crud.metric_sums(db, names, tags, *_span(p), by_name=by_name)

    return StoreRead("sums " + " ".join((*names, *tags)), run)


def _breakdown_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.metric_sums(db, (COST,), (p.text("tag"),), *_span(p))


def _spark_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.metric_windows(
        db, COST, "model", *_span(p), SPARK_EVERY, keep=SPARK_MODELS
    )


def _seen_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.last_seen(db, COST, "session.id", *_span(p))


def _requests_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.latest_events(
        db, usage_crud.API_REQUEST, *_span(p), p.integer("limit")
    )


def _contexts_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.agents_latest(db, *_span(p), AGENTS_READ)


def _session_costs_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.session_costs(db, p.time("since"), *_span(p))


# Today's spend (and the week's, the month's, the last hour's): one sum.
Q_TOTAL = StoreRead("total", _total_read)
# One series per model, each over the same SPARK_EVERY windows from the range's start to its stop,
# each stamped with its window's end; a window with no point is present, its value None.
Q_SPARK = StoreRead("spark", _spark_read)
Q_SHARE = _sums_read((COST,), ("query_source",))
Q_BREAKDOWN = StoreRead("breakdown", _breakdown_read)
# Per session active since params.since: its cost over the range, per host and repo it sent from.
Q_SESSION_COST = StoreRead("session cost", _session_costs_read)
Q_SESSION_SEEN = StoreRead("session seen", _seen_read)
Q_TOKENS = _sums_read((usage_crud.TOKENS,), ("type",))
# Lines carry a `type` tag (added / removed): summed apart, never one "+" figure. By repo too: the
# footer adds the repos up, the code section lists them.
Q_ACTIVITY = _sums_read(
    (usage_crud.LINES, usage_crud.COMMITS, usage_crud.SESSIONS),
    ("type", "vcs.repository.name"),
    by_name=True,
)
# Q_REQUESTS' place among the base's reads (_base_queries).
REQUESTS_AT = 10
# The newest api_request events (what a row shows of them, never the prompt or response events).
Q_REQUESTS = StoreRead("requests", _requests_read)
# Each agent's context size: its latest api_request of the last CONTEXT_LOOKBACK. A main agent keeps its last size through a pause longer than ACTIVE_WINDOW.
CONTEXT_LOOKBACK = timedelta(minutes=15)
MAIN_SOURCE = "repl_main_thread"
SUBAGENT_PREFIX = "agent:"
Q_CONTEXTS = StoreRead("contexts", _contexts_read)

# Today's figures summed from event attributes by the store (usage_crud), so only small rows
# cross the wire:
# - Q_CACHE (api_request): per model and prompt-size tier, the token split (a request's prompt is
#   input + cache read + both cache writes; over params.long_prompt it is "long"), as "cache"
#   rows; and each request's model, time to first token and duration, as "latency" rows.
# - Q_TOOLS (tool_decision, tool_result): per tool, decisions, rejections, runs, failures and run
#   time.
# - Q_HOOKS (hook_execution_complete): per session, hook runs and the time they took.
# The day is read in DAY_SLICE pieces, at most DAY_PARALLEL reads at once, so no one read holds
# a whole busy day's events. Every viewer and every breakdown shares one read, made at most every
# DAY_TTL (one in flight at a time), and nothing is kept between reads: an event stored late is
# counted by the next read.
LONG_TIER = usage_crud.LONG_TIER
DAY_SLICE = timedelta(hours=1)
DAY_TTL = timedelta(minutes=5)
DAY_PARALLEL = 4
# With nothing held for today (a cold start, a new day), a snapshot waits this long for the day
# read, then shows the day figures as unavailable while the read runs on (they fill on a later
# refresh). So a snapshot, and the readiness answer built on it, never waits on today's slices.
DAY_WAIT_S = 2.0
# A duration in milliseconds past this (11.6 days) is not a sane one: the event is left out of
# the sums, so no sum of a day's durations can wrap.
MAX_MS = 10**9
LATENCY_YIELD = usage_crud.LATENCY_RESULT


def _cache_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.request_tokens(
        db,
        *_span(p),
        long_prompt=p.integer("long_prompt"),
        max_count=MAX_COUNT,
        max_ms=MAX_MS,
    )


def _tools_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.tool_use(db, *_span(p), max_ms=MAX_MS)


def _hooks_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.hook_runs(db, *_span(p), max_ms=MAX_MS)


Q_CACHE = StoreRead("cache", _cache_read)
Q_TOOLS = StoreRead("tools", _tools_read)
Q_HOOKS = StoreRead("hooks", _hooks_read)


# Host metrics from Telegraf (bucket `system`): means over the chosen span's bucket (HostSpan.every),
# in percent, per host. These are not Claude data, so DATA_FLOOR does not apply to them.
# One filter of equalities only (measurement, field, cpu, and the hosts as AnyOf), so storage
# applies all of it (pushdown) and reads only the configured hosts' series; the bucket holds every
# machine Telegraf watches. `contains()` is not pushed down: with it, a 24 h read scanned every
# machine's raw 10 s rows (21.6 s on the production InfluxDB, against 0.03 s pushed down). The
# chart then gets one mean per HostSpan.every bucket, about 72 points, and no more.
_HOSTS = (
    "from(bucket: params.bucket) |> range(start: params.start)"
    " |> filter(fn: (r) => ({measure}) and params.hosts)"
    " |> aggregateWindow(every: params.every, fn: mean, createEmpty: false)"
)
# CPU split by where the time went: one series per field, each a percent of all CPU time.
CPU_BANDS: Mapping[str, HostBand] = {
    "usage_user": HostBand.USER,
    "usage_system": HostBand.SYSTEM,
    "usage_iowait": HostBand.IOWAIT,
}
Q_HOST_CPU = _HOSTS.replace(
    "{measure}",
    'r._measurement == "cpu" and r.cpu == "cpu-total" and'
    ' (r._field == "usage_user" or r._field == "usage_system" or r._field == "usage_iowait")',
)
# Memory used (percent), the page cache and buffers (bytes: a percent of the latest total), and swap
# in use (percent of swap).
Q_HOST_MEM = _HOSTS.replace(
    "{measure}",
    '(r._measurement == "mem" and (r._field == "used_percent" or r._field == "cached"'
    ' or r._field == "buffered")) or (r._measurement == "swap" and r._field == "used_percent")',
)

# The latest absolute sizes beside the percentages: memory used and total (bytes) and the core
# count, so "21%" reads as "21% of 32 cores" and memory as GiB used of GiB total. Each comes with
# its time, over the chart's span: a host whose latest point (CPU included) is older than
# HOST_NOW_LOOKBACK is not reporting, and has no sizes now; its cache is still charted against the
# total it had.
HOST_NOW_LOOKBACK = timedelta(minutes=15)


def fresh_since(read_at: datetime, span: HostSpan) -> datetime:
    """The oldest a host's figure may be and still say how the host is at `read_at`:
    HOST_NOW_LOOKBACK, or one bucket of the span's chart where that is longer."""
    return read_at - max(HOST_NOW_LOOKBACK, span.every)


Q_HOST_NOW = (
    "from(bucket: params.bucket) |> range(start: params.start)"
    ' |> filter(fn: (r) => ((r._measurement == "mem" and (r._field == "used" or r._field == "total"))'
    ' or (r._measurement == "system" and r._field == "n_cpus")'
    ' or (r._measurement == "cpu" and r.cpu == "cpu-total" and r._field == "usage_user"))'
    " and params.hosts)"
    " |> last()"
)

# The page is served from one board: every view the page can show (each breakdown dimension with
# each host span), made by ONE read cycle from the same instant, with one read_at. One loop task,
# _run(), is the only reader: it runs one cycle at startup, then one at a time, never two, every
# KEEP_WARM_S while the page was viewed in the last VIEWED_WITHIN_S (never past the next Chicago
# midnight). Nobody viewing, it reads nothing (it waits for a viewer), except to retry while its
# last cycle failed as readiness sees it: after KEEP_WARM_S, doubling up to RETRY_MAX_S. A viewer after a quiet spell wakes it, and that
# request waits at most VIEWER_WAIT_S for the cycle it woke when the board is older than
# KEEP_WARM_S or there is none; otherwise a request never reads: it renders the board, and waits only
# for the first cycle after startup. The board is stale when its cycle's base
# could not be read (the last good board is kept, whole), when it is from another Chicago day or
# BOARD_MAX_S old; a view is stale when its breakdown or host set could not be read (that part is
# shown empty; nothing older is carried in). Readiness is the page's own board: what answers names
# itself InfluxDB (its /ping sends X-Influxdb-Version; the host charts read it) and the last
# cycle read the base and the
# REPO / 6 h view, however long ago while nobody views it (an idle page reads nothing, and stays
# ready); viewed in the last VIEWED_WITHIN_S, the board must be read in time too (_in_time). Today's
# event figures (cache, latency, tools, hooks) are not part of it: they degrade on their own.
READY_BREAKDOWN = BreakdownDimension.REPO
BOARD_MAX_S = 120.0
KEEP_WARM_S = 15.0
VIEWED_WITHIN_S = 600.0
# A viewer after a quiet spell waits at most this for the cycle it woke, then sees what is held.
VIEWER_WAIT_S = 2.0
# Nobody viewing, a failing cycle is retried after KEEP_WARM_S, then twice that, up to this.
RETRY_MAX_S = 60.0
READY_TTL_S = 5.0
# A probe asks for InfluxDB's /ping and, at startup, waits for the first board, both at once and
# each at most PROBE_S, or the page is not ready. The route pings the database beside them
# (READY_TIMEOUT_SECONDS, as long), so the whole answer stays inside the healthcheck's 2 s.
PROBE_S = 1.5

# What a read that could not be done raises: the store's errors, and InfluxDB's for the host
# charts. FluxQueryException (an error InfluxDB reports inside a 200 answer) is not an
# InfluxDBError. Anything else is a defect.
_READ_ERRORS = (
    *STORE_ERRORS,
    InfluxDBError,
    InfluxAnswerError,
    FluxQueryException,
    aiohttp.ClientError,
)


def utc_now() -> datetime:
    """The current instant, read once per request's snapshot."""
    return datetime.now(UTC)


class ReadCycleError(RuntimeError):
    """The loop's cycle failed with an error that is not a read failure (a defect), and no board is
    held: a request raises it, chained from that error (a 500, never "not answering")."""


class UsageUnavailableError(Exception):
    """The usage could not be read and no earlier snapshot exists to show."""


def windows_for(now: datetime, zone: ZoneInfo) -> SpendWindows:
    """Today, this week (Monday) and this month in `zone`, as UTC instants, floored at DATA_FLOOR."""
    local = now.astimezone(zone)
    # The first midnight, where clocks set back over it make a day hold two (Azores, Havana).
    day = local.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    week = day - timedelta(days=day.weekday())
    month = day.replace(day=1)
    return SpendWindows(
        today=_floored(day),
        week=_floored(week),
        month=_floored(month),
    )


def _floored(local_midnight: datetime) -> datetime:
    # Aware arithmetic on a ZoneInfo datetime is wall-clock arithmetic, and the offset is looked
    # up for the resulting wall time, so a Monday before a DST change converts with its own offset.
    return max(local_midnight.astimezone(UTC), DATA_FLOOR)


def _number(value: object, bound: float) -> float | None:
    """`value` as a finite float within +-bound; None for anything else (bool, NaN, inf, huge,
    not a number)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, int) and abs(value) > bound:
        return None  # before float(): a huge int overflows it
    f = float(value)
    return f if math.isfinite(f) and abs(f) <= bound else None


def _total(value: object, bound: float) -> float | None:
    """A summed total: 0 when absent (an empty window), None when present but not a sane number
    (a dirty point summed in: shown as –), else the number."""
    return 0.0 if value is None else _number(value, bound)


def _usd_total(row: Row) -> float | None:
    return _total(row.get("_value"), MAX_USD)


def _count_total(value: object) -> int | None:
    """A count: 0 when absent, None when not a sane count (a negative one included, as Q_CACHE
    treats it), else the count."""
    f = _total(value, MAX_COUNT)
    return None if f is None or f < 0 else int(f)


def bounded_sum(values: Iterable[float | None], bound: float) -> float | None:
    """The sum, or None (unknown, shown as –) when any part is unknown or the sum is past +-bound:
    every total the app adds up itself goes through here, so bounded parts never make an
    unbounded figure."""
    out = 0.0
    for v in values:
        if v is None:
            return None
        out += v
    return out if abs(out) <= bound else None


def _count_sum(values: Iterable[int | None]) -> int | None:
    total = bounded_sum(values, MAX_COUNT)
    return None if total is None else int(total)


def _by_amount(usd: float | None) -> tuple[bool, float]:
    """Sort key: the largest amount first, unknown (None) amounts last."""
    return usd is None, -(usd or 0.0)


def _label(row: Row, tag: str) -> str:
    value = row.get(tag)
    return value if isinstance(value, str) and value else NONE_LABEL


def _when(row: Row) -> datetime:
    value = row.get("_time")
    if isinstance(value, datetime):
        try:
            return value.astimezone(UTC)
        except OverflowError as e:
            raise InfluxAnswerError("a row's _time is outside the calendar") from e
    # A row without a usable time: the answer cannot be read, so the page shows the last
    # snapshot.
    raise InfluxAnswerError(f"row has no _time: {sorted(row)}")


class UsageCoreService:
    """Reads one usage snapshot; keeps the last good one for when a read fails."""

    def __init__(self) -> None:
        # Per breakdown and host span: a fallback is always the view it stands in for.
        self._last: dict[tuple[BreakdownDimension, HostSpan], UsageSnapshot] = {}
        # Each read's number, taken as it begins (never the wall clock, which NTP can step
        # back), and the number of the read held in _last.
        self._reads = itertools.count()
        self._last_read: dict[tuple[BreakdownDimension, HostSpan], int] = {}
        # The last read of today's event figures, and the read in flight (at most one).
        self._day: DayFigures | None = None
        self._day_read: tuple[datetime, asyncio.Task[DayRows]] | None = None
        # Whether the last base read failed, and the read that found the store back: a day read
        # that failed before it is made again at once. And the day whose empty event figures
        # were read again because the board listed a request of it.
        self._base_failed = False
        self._base_back: datetime | None = None
        self._day_reread: datetime | None = None
        # The board the page renders from, whether the last cycle's base failed, the loop that
        # reads it, its wake-up, and the end of each cycle (waited for by the first requests).
        self._board: Board | None = None
        self._board_stale = False
        # The last cycle's failure when it was not a read failure (a defect): with no board, a
        # request raises it (a 500), never "not answering".
        self._defect: Exception | None = None
        self._loop: asyncio.Task[None] | None = None
        self._wake: asyncio.Event | None = None
        self._cycled: asyncio.Event | None = None
        # Set once the loop's first cycle has ended (whatever it read), never cleared: the only
        # wait a request makes. And how many cycles have begun and ended (read_now's target).
        self._first_done: asyncio.Event | None = None
        # The Chicago day a request last woke the loop for (a board found from another day).
        self._woken_for: date | None = None
        # Nobody viewing, a failing cycle is retried after this (KEEP_WARM_S when None), doubled
        # each time up to RETRY_MAX_S; a good cycle or a viewer sets it back to None.
        self._retry_s: float | None = None
        # The last defect logged with its traceback, by its type and where it was raised (not its
        # message, which can name a new task or value each time): a repeat logs one line.
        self._defect_logged: tuple[str, str, int] | None = None
        self._begun = 0
        self._done = 0
        # Notified at each cycle's end: a waiter for a given cycle number waits on it.
        self._ended: asyncio.Condition | None = None
        self._closed = False
        self._readiness: SharedRead[str, bool] = SharedRead(READY_TTL_S)
        # When a viewer last asked, and last came back after a quiet spell (loop times).
        self._viewed: float | None = None
        self._back_at = -math.inf

    async def snapshot(
        self,
        breakdown_by: BreakdownDimension,
        now: datetime | None = None,
        span: HostSpan = HostSpan.H6,
        *,
        viewer: bool = True,
    ) -> tuple[UsageSnapshot, bool]:
        """The current snapshot and False, or the last good one and True when a read failed.

        Without `now` (a request), it is the board's view (see the comment above BOARD_MAX_S);
        `viewer` (a page, not a probe) keeps the board warm. A given `now` reads at that
        instant, unshared."""
        if now is None:
            woke = self._seen() if viewer else None
            if woke is not None and not self._closed:
                # Back after a quiet spell, with no board after the first cycle (the store was
                # down) or an old one: wait for the cycle this viewer woke, normally done in well
                # under a second, at most VIEWER_WAIT_S.
                self._ensure_loop()
                held = self._board
                if (held is None and self._done >= 1) or (
                    held is not None and self._age(held) >= KEEP_WARM_S
                ):
                    with contextlib.suppress(TimeoutError, UsageUnavailableError):
                        await self._await_cycle(woke, VIEWER_WAIT_S)
            board = await self._current_board(
                wait_s=None if viewer else PROBE_S, viewer=viewer
            )
            view = (breakdown_by, span)
            stale = self._board_stale or not self._is_current(board)
            return board.views[view], stale or view in board.stale_views
        view = (breakdown_by, span)
        try:
            number, snap = await self._numbered_read(breakdown_by, now, span)
        except _READ_ERRORS as e:
            last = self._last.get(view)
            logger.warning(
                "Usage read failed (%s); showing the last snapshot",
                type(e).__name__,
                extra={"error_type": type(e).__name__, "has_last": last is not None},
            )
            if last is None:
                raise UsageUnavailableError(type(e).__name__) from e
            return last, True
        # The read begun last is the last good one: a slower read that began earlier (one begun
        # before Chicago midnight, finishing after the new day's) never replaces it.
        if number >= self._last_read.get(view, -1):
            self._last[view] = snap
            self._last_read[view] = number
        return snap, False

    async def _current_board(
        self, *, wait_s: float | None = None, viewer: bool = True
    ) -> Board:
        """The board. A request never reads: with no board it waits only until the loop's first
        cycle has ended (a probe at most `wait_s`, so it stays inside the healthcheck's 2 s), and
        with none then the page is unavailable. A viewer finding a board from another day wakes
        the loop (once per day); a probe never does."""
        if self._closed:
            raise UsageUnavailableError("ConnectionError")
        first_done = self._ensure_loop()
        if self._board is None:
            try:
                async with asyncio.timeout(wait_s):
                    await first_done.wait()
            except TimeoutError:
                raise UsageUnavailableError("TimeoutError") from None
            except asyncio.CancelledError:
                me = asyncio.current_task()
                if me is not None and me.cancelling():
                    raise
                raise UsageUnavailableError("ConnectionError") from None
        board = self._board
        defect = self._defect
        if board is None and not self._closed and defect is not None:
            # A fresh error each time: the stored one is never re-raised (its traceback would
            # grow with every request).
            raise ReadCycleError(type(defect).__name__) from defect
        if self._closed or board is None:
            raise UsageUnavailableError("InfluxDBError")
        today = _chicago_today()
        if viewer and board.day != today and self._woken_for != today:
            # Once per new day: a board still yesterday's after that wake (the store down) is
            # read again at the loop's own pace, never at the rate requests arrive.
            self._woken_for = today
            self._wake_loop()
        return board

    def _age(self, board: Board) -> float:
        return asyncio.get_running_loop().time() - board.began

    def _is_current(self, board: Board) -> bool:
        """From today, and under BOARD_MAX_S old. A clock that stepped back (a negative age)
        counts as too old, never as fresh."""
        age = self._age(board)
        return board.day == _chicago_today() and 0 <= age < BOARD_MAX_S

    async def _await_cycle(self, target: int, timeout_s: float | None) -> None:
        """Until cycle number `target` has ended (at most `timeout_s`). Closed, it raises
        UsageUnavailableError."""
        ended = self._ended
        if ended is None:
            raise UsageUnavailableError("ConnectionError")
        async with asyncio.timeout(timeout_s), ended:
            await ended.wait_for(lambda: self._done >= target or self._closed)
        if self._closed:
            raise UsageUnavailableError("ConnectionError")

    def _ensure_loop(self) -> asyncio.Event:
        """The loop running on this event loop (started now if it is not), and the event its
        first cycle's end sets."""
        task, first_done = self._loop, self._first_done
        if (
            task is None
            or first_done is None
            or task.done()
            or task.get_loop() is not asyncio.get_running_loop()
        ):
            wake, cycled, first_done = asyncio.Event(), asyncio.Event(), asyncio.Event()
            self._wake, self._cycled, self._first_done = wake, cycled, first_done
            self._ended = asyncio.Condition()
            self._loop = asyncio.create_task(self._run(wake, cycled, first_done))
            # A loop that ends for any reason leaves no first viewer waiting for its first board.
            self._loop.add_done_callback(lambda _: first_done.set())
        return first_done

    def _wake_loop(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def read_now(self) -> None:
        """Wake the loop and wait for the end of a cycle begun after this call (a test that
        changes what a read answers; nothing in the app waits like this). Closed, it reads
        nothing and raises UsageUnavailableError."""
        if self._closed:
            raise UsageUnavailableError("ConnectionError")
        self._ensure_loop()
        target = self._begun + 1
        self._wake_loop()
        await self._await_cycle(target, None)

    async def _run(
        self, wake: asyncio.Event, cycled: asyncio.Event, first_done: asyncio.Event
    ) -> None:
        """The only reader: one cycle, then a wait, for as long as the service is open."""
        loop = asyncio.get_running_loop()
        while True:
            # A wake-up that comes while this cycle runs (midnight, a viewer back) is kept for
            # the wait after it, which then ends at once.
            wake.clear()
            self._begun += 1
            try:
                board = await self._cycle_read(loop.time())
                self._board, self._board_stale, self._defect = board, False, None
                self._defect_logged = None
            except _READ_ERRORS as e:
                self._board_stale, self._defect = True, None
                logger.warning(
                    "Usage read failed (%s); the board held is stale",
                    type(e).__name__,
                    extra={
                        "error_type": type(e).__name__,
                        "has_last": self._board is not None,
                    },
                )
            except Exception as e:
                self._board_stale, self._defect = True, e
                seen = _raised_at(e)
                if seen != self._defect_logged:
                    self._defect_logged = seen
                    logger.exception(
                        "Read cycle failed (%s)",
                        type(e).__name__,
                        extra={"error_type": type(e).__name__},
                    )
                else:
                    logger.warning(
                        "Read cycle failed again (%s); its traceback is logged above",
                        type(e).__name__,
                        extra={"error_type": type(e).__name__},
                    )
            self._done = self._begun
            cycled.set()
            first_done.set()
            ended = self._ended
            if ended is not None:
                async with ended:
                    ended.notify_all()
            # Viewed: the next cycle in KEEP_WARM_S. Nobody viewing and the last cycle failing (so
            # an idle page recovers on its own): after _retry_s, which doubles up to RETRY_MAX_S.
            # Nobody viewing and the last cycle good: no timer at all; a viewer's wake-up starts
            # the next cycle. Never past the next Chicago midnight.
            viewed_recently = self._viewed_lately()
            held = self._board
            # Failing as readiness sees it: no board, a failed base, or the REPO / 6 h view.
            failing = (
                held is None
                or self._board_stale
                or (READY_BREAKDOWN, HostSpan.H6) in held.stale_views
            )
            if viewed_recently or not failing:
                self._retry_s = None
            if viewed_recently:
                wait: float | None = KEEP_WARM_S
            elif failing:
                wait = self._retry_s if self._retry_s is not None else KEEP_WARM_S
                self._retry_s = min(wait * 2, RETRY_MAX_S)
            else:
                wait = None
            if wait is not None:
                wait = min(wait, until_midnight(utc_now()))
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(wait):
                    await wake.wait()
            cycled.clear()

    async def _cycle_read(self, began: float) -> Board:
        """Every view the page can show, from one read at one instant: the base figures, each
        dimension's breakdown and each span's host charts. The base must read, or the cycle
        fails. Each breakdown and each span's host set is a part of its own, so a query for a
        view nobody is looking at never takes the others down: a part that cannot be read is
        shown empty in its views, which are stale."""
        now = utc_now()
        today = windows_for(now, ZoneInfo(settings.default_timezone)).today
        dims, spans = list(BreakdownDimension), list(HostSpan)
        base_read = asyncio.ensure_future(self._base_rows(now))
        breakdown_parts = [
            asyncio.ensure_future(self._breakdown_part(d, now)) for d in dims
        ]
        host_parts = [asyncio.ensure_future(self._hosts_part(s, now)) for s in spans]
        try:
            rows, day = await base_read
            breakdown_rows = await asyncio.gather(
                *breakdown_parts, return_exceptions=True
            )
            host_rows = await self._host_rows(host_parts)
        except BaseException:
            # The base failed or the loop was stopped (close()): no part runs on after it.
            for t in (*breakdown_parts, *host_parts):
                t.cancel()
            await asyncio.gather(*breakdown_parts, *host_parts, return_exceptions=True)
            raise
        for r in (*breakdown_rows, *host_rows):
            if isinstance(r, BaseException) and not isinstance(r, _READ_ERRORS):
                raise r  # a defect, not a read failure: the cycle fails, and is logged
        failed = [
            (part, r)
            for part, r in (
                *(
                    ("breakdown " + d.value, r)
                    for d, r in zip(dims, breakdown_rows, strict=True)
                ),
                *(
                    ("hosts " + s.value, r)
                    for s, r in zip(spans, host_rows, strict=True)
                ),
            )
            if isinstance(r, BaseException)
        ]
        if failed:
            # One line per cycle, naming every part that failed (one cause, such as the system
            # bucket refused, fails several parts at once).
            names = ", ".join(f"{part} ({type(r).__name__})" for part, r in failed)
            logger.warning(
                "Usage part queries failed: %s; their views show empty, stale",
                names,
                extra={
                    "parts": [part for part, _ in failed],
                    "error_type": type(failed[0][1]).__name__,
                },
            )
        base = self._base_from(now, rows, day)
        breakdowns = {
            d: None if isinstance(r, BaseException) else r
            for d, r in zip(dims, breakdown_rows, strict=True)
        }
        hosts = {
            s: None if isinstance(r, BaseException) else r
            for s, r in zip(spans, host_rows, strict=True)
        }
        views = {
            (d, s): _compose(base, d, breakdowns[d] or [], s, hosts[s] or [])
            for d in dims
            for s in spans
        }
        stale = frozenset(
            (d, s)
            for d in dims
            for s in spans
            if breakdowns[d] is None or hosts[s] is None
        )
        return Board(day=today, began=began, views=views, stale_views=stale)

    async def _host_rows(
        self, parts: list[asyncio.Task[list[HostMetrics]]]
    ) -> list[list[HostMetrics] | BaseException]:
        """Each span's host charts, or what its read raised. They never hold back the first
        figures: past HOSTS_WAIT_S the first board goes without them (late, not failed), and the
        next cycle, KEEP_WARM_S later even with nobody viewing, waits for them."""
        first = self._board is None
        _, late = await asyncio.wait(parts, timeout=HOSTS_WAIT_S if first else None)
        for overdue in late:
            overdue.cancel()
        if late:
            asyncio.get_running_loop().call_later(KEEP_WARM_S, self._wake_loop)
        read = await asyncio.gather(*parts, return_exceptions=True)
        return [[] if p in late else r for p, r in zip(parts, read, strict=True)]

    async def _base_rows(self, now: datetime) -> tuple[list[list[Row]], DayRows]:
        """The base's rows and today's event rows. The queries are made here, inside the task,
        so a cycle stopped before the task starts leaves no query unawaited."""
        return await self._with_day(now, self._base_queries(now))

    async def _breakdown_part(
        self, breakdown_by: BreakdownDimension, now: datetime
    ) -> list[BreakdownRow]:
        """One dimension's breakdown, read and parsed (a dirty row fails this part only)."""
        return _breakdown_from(
            breakdown_by, await self._breakdown_query(breakdown_by, now)
        )

    async def _hosts_part(self, span: HostSpan, now: datetime) -> list[HostMetrics]:
        """One span's host charts, read and parsed (a dirty row fails this part only); none,
        and nothing read, with no InfluxDB configured."""
        queries = self._host_queries(span, now)
        return _hosts_from(await _all_or_stop(queries), now) if queries else []

    def _seen(self) -> int | None:
        """A viewer asked: the loop reads every KEEP_WARM_S for VIEWED_WITHIN_S. After a quiet
        spell it is woken at once, and the number of the cycle that wake starts is returned."""
        now = asyncio.get_running_loop().time()
        quiet = self._viewed is None or not 0 <= now - self._viewed < VIEWED_WITHIN_S
        self._viewed = now
        if not quiet:
            return None
        self._back_at = now
        target = self._begun + 1
        self._wake_loop()
        return target

    def start_keeping_warm(self) -> None:
        """Start the loop at app startup, so the first viewer finds a board."""
        if not self._closed:
            self._ensure_loop()

    async def _numbered_read(
        self, breakdown_by: BreakdownDimension, now: datetime, span: HostSpan
    ) -> tuple[int, UsageSnapshot]:
        """A read with its number, taken as it begins."""
        number = next(self._reads)
        return number, await self._read(breakdown_by, now, span)

    async def reachable(self) -> bool:
        """Whether the page serves live figures: what answers is InfluxDB, and the loop's last
        cycle read the base and the REPO / 6 h view (however long ago when nobody views it: an
        idle page reads nothing; viewed lately, the board is read in time too: _in_time). One
        answer is shared by every probe for READY_TTL_S. A probe is answered from the board, so
        it stays inside the healthcheck's 2 s."""
        try:
            return await self._readiness.get("ready", self._probe)
        except _READ_ERRORS:
            return False

    async def _names_itself_influx(self) -> bool:
        """What answers at INFLUX__URL is InfluxDB; True with none configured (there is nothing
        to ping: the board alone answers)."""
        return settings.influx is None or await influx.version() != NOT_INFLUX

    async def _probe(self) -> bool:
        is_influx, board = await asyncio.gather(
            asyncio.wait_for(self._names_itself_influx(), PROBE_S),
            self._current_board(wait_s=PROBE_S, viewer=False),
            return_exceptions=True,
        )
        if isinstance(is_influx, TimeoutError):
            logger.warning(
                "InfluxDB readiness: /ping did not answer within %s s", PROBE_S
            )
        elif isinstance(is_influx, _READ_ERRORS):
            logger.warning(
                "Readiness check failed (%s)",
                type(is_influx).__name__,
                extra={"error_type": type(is_influx).__name__},
            )
        elif isinstance(is_influx, BaseException):
            raise is_influx
        elif not is_influx:
            logger.warning(
                "InfluxDB readiness: the server at INFLUX__URL is not InfluxDB"
            )
        if isinstance(board, UsageUnavailableError | ReadCycleError):
            return False  # the read's failure is already logged by the loop
        if isinstance(board, BaseException):
            raise board
        return (
            is_influx is True
            and not self._board_stale
            and (READY_BREAKDOWN, HostSpan.H6) not in board.stale_views
            and (not self._viewed_lately() or self._in_time(board))
        )

    def _in_time(self, board: Board) -> bool:
        """Under BOARD_MAX_S since the latest of the board's read, the viewer's return and
        midnight: the cycle a return or a new day starts has that long to end."""
        now = asyncio.get_running_loop().time()
        midnight = now - (utc_now() - _chicago_today()).total_seconds()
        return 0 <= now - max(board.began, self._back_at, midnight) < BOARD_MAX_S

    def _viewed_lately(self) -> bool:
        """A viewer asked in the last VIEWED_WITHIN_S, so the loop keeps the board warm."""
        viewed = self._viewed
        now = asyncio.get_running_loop().time()
        return viewed is not None and 0 <= now - viewed < VIEWED_WITHIN_S

    async def _day_rows(self, day_start: datetime, now: datetime) -> DayRows:
        """Today's event rows (each query's None: unavailable), shared by every caller. Under
        DAY_TTL old, the last read is served. Older, a new read starts (or the one in flight is
        joined) and the last read is still served meanwhile. No query's rows are served once
        twice DAY_TTL old: a caller waits when any are, or when nothing is held for today, and
        then at most DAY_WAIT_S (what is recent after it, the read running on). A caller that
        goes away (a closed page) never cancels the shared read, and a caller whose shared read
        was cancelled by someone else (a new day, shutdown) is not cancelled with it: it gets what
        is recent for its day."""
        held = self._day
        today = held is not None and held.day_start == day_start
        recent = UNREAD if held is None or not today else _recent(held.rows, now)
        # A clock stepped back (a negative age) counts as expired, never as fresh.
        if held is not None and today and timedelta(0) <= now - held.read_at < DAY_TTL:
            return recent
        current = self._day_read
        running = (
            current is not None
            and not current[1].done()
            and current[1].get_loop() is asyncio.get_running_loop()
        )
        if current is not None and running and current[0] == day_start:
            task = current[1]
        else:
            # Another day's read still running (one begun just before midnight) is stopped: its
            # figures are not today's, and one day read runs at a time.
            if current is not None and running:
                current[1].cancel()
            task = asyncio.create_task(self._read_day(day_start, now))
            self._day_read = (day_start, task)
        young = held is not None and abs(now - held.read_at) < 2 * DAY_TTL
        if held is not None and today and young and recent == held.rows:
            return recent
        try:
            async with asyncio.timeout(DAY_WAIT_S):
                return await asyncio.shield(task)
        except TimeoutError:
            return recent  # the shared read runs on; a later refresh shows its figures
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if me is not None and me.cancelling():
                raise  # this caller itself is being cancelled
            return recent

    def open(self) -> None:
        """Start the shared reads (app startup; a lifespan that runs again reads again)."""
        self._closed = False
        self._readiness.open()

    async def close(self) -> None:
        """Stop the loop (and the cycle in it, with its parts) and start none after (app
        shutdown, before the InfluxDB client and the store's engine close); a request waiting
        for the first board gets
        UsageUnavailableError."""
        self._closed = True
        await self._readiness.close()
        loop_task, self._loop = self._loop, None
        cycled = self._cycled
        if loop_task is not None and not loop_task.done():
            loop_task.cancel()
            await asyncio.gather(loop_task, return_exceptions=True)
        if cycled is not None:
            cycled.set()
        if self._first_done is not None:
            self._first_done.set()  # release any request waiting for the first board
        self._board, self._board_stale, self._viewed = None, False, None
        self._defect = None
        ended = self._ended
        if ended is not None:
            async with ended:
                ended.notify_all()
        self._wake, self._cycled, self._first_done, self._ended = None, None, None, None
        self._woken_for = None
        self._retry_s = None
        self._defect_logged = None
        await self._readiness.close()
        current, self._day_read = self._day_read, None
        if current is not None and not current[1].done():
            current[1].cancel()
            await asyncio.gather(current[1], return_exceptions=True)

    async def _read_day(self, day_start: datetime, now: datetime) -> DayRows:
        """Read today slice by slice for each of Q_CACHE, Q_TOOLS and Q_HOOKS, at most
        DAY_PARALLEL queries at once in all (one read runs at a time, so this bounds what the
        store sees), and hold the result for DAY_TTL. A query fails when any of its slices does:
        it keeps the rows it last read for the same day while they are under twice DAY_TTL old,
        and is None past that, so a failure blanks only the sections that query feeds, never the
        spend, sessions, ticker or the other queries' sections; a failure that is not a read
        failure is logged with its traceback. A failure is held too, so it is retried once per
        DAY_TTL, not on every refresh (and once when the store is back: _with_day). An older
        day's result never replaces a newer one."""
        gate = asyncio.Semaphore(DAY_PARALLEL)
        slices = day_slices(day_start, now)
        params = {"long_prompt": LONG_PROMPT}
        held = self._day
        same_day = held is not None and held.day_start == day_start
        last = _recent(held.rows, now) if held is not None and same_day else UNREAD
        reads = [
            asyncio.create_task(
                _read_slices(query, name, slices, params, gate, now, kept)
            )
            for query, name, kept in (
                (Q_CACHE, "cache", last.requests),
                (Q_TOOLS, "tools", last.tools),
                (Q_HOOKS, "hooks", last.hooks),
            )
        ]
        try:
            parts = await asyncio.gather(*reads)
        finally:
            # Stopped (close(), a new day), it ends only once each query has.
            for t in reads:
                t.cancel()
            await asyncio.gather(*reads, return_exceptions=True)
        rows = DayRows(*parts)
        held = self._day
        if held is None or held.day_start <= day_start:
            # A query that failed answers what was kept for it, or None for none.
            failed = any(part is kept for part, kept in zip(rows, last, strict=True))
            self._day = DayFigures(
                day_start=day_start, read_at=now, rows=rows, failed=failed
            )
        return rows

    async def _read(
        self, breakdown_by: BreakdownDimension, now: datetime, span: HostSpan
    ) -> UsageSnapshot:
        """The whole snapshot at `now`: every part's queries read as one set, the first failure
        stopping the rest."""
        base_q = self._base_queries(now)
        host_q = self._host_queries(span, now)
        rows, day = await self._with_day(
            now, [*base_q, self._breakdown_query(breakdown_by, now), *host_q]
        )
        n = len(base_q)
        base = self._base_from(now, rows[:n], day)
        breakdown = _breakdown_from(breakdown_by, rows[n])
        hosts = _hosts_from(rows[n + 1 :], now)
        return _compose(base, breakdown_by, breakdown, span, hosts)

    async def _with_day(
        self, now: datetime, queries: list[Awaitable[list[Row]]]
    ) -> tuple[list[list[Row]], DayRows]:
        """The queries' rows and today's event rows. The day's event read runs beside the rest,
        not among them: its queries may answer None (a dirty row), and the others must not be
        typed or treated as optional because of it. The first failure stops every other query
        of this read (it already decides the answer) and this read's wait for the day rows; the
        shared day read runs on for its other callers.

        The held day rows are read again before DAY_TTL in two cases: the store is back since
        the day read that failed; and they hold no request while these rows list one of today
        (a new day's or a new install's first), once a day."""
        today = windows_for(now, ZoneInfo(settings.default_timezone)).today
        day_read = asyncio.ensure_future(self._day_rows(today, now))
        try:
            rows = await _all_or_stop(queries)
        except BaseException as e:
            self._base_failed = self._base_failed or isinstance(e, _READ_ERRORS)
            day_read.cancel()
            await asyncio.gather(day_read, return_exceptions=True)
            raise
        day = await day_read
        if self._base_failed:
            self._base_failed, self._base_back = False, now
        held = self._day
        if held is None or held.day_start != today:
            return rows, day
        back = self._base_back
        if held.failed and back is not None and held.read_at < back:
            # What it holds is served while the read runs.
            self._day = held._replace(read_at=now - DAY_TTL)
            return rows, await self._day_rows(today, now)
        if (
            held.rows.requests is not None
            and not held.rows.requests.value
            and self._day_reread != today
            and any(_when(r) >= today for r in rows[REQUESTS_AT])
        ):
            self._day_reread, self._day = today, None
            return rows, await self._day_rows(today, now)
        return rows, day

    def _breakdown_query(
        self, breakdown_by: BreakdownDimension, now: datetime
    ) -> Awaitable[list[Row]]:
        win = windows_for(now, ZoneInfo(settings.default_timezone))
        return store.query(
            Q_BREAKDOWN,
            {
                "start": max(win.today, DATA_FLOOR),
                "stop": now,
                "tag": BREAKDOWN_TAGS[breakdown_by],
            },
        )

    def _host_queries(
        self, span: HostSpan, now: datetime
    ) -> list[Awaitable[list[Row]]]:
        """The span's CPU, memory and latest-size reads; none with no InfluxDB or no host."""
        if (source := settings.influx) is None or not settings.metric_hosts:
            return []
        hosts_at = {
            "bucket": source.system_bucket,
            "start": now - span.span,
            "every": span.every,
            "hosts": AnyOf("host", tuple(settings.metric_hosts)),
        }
        return [
            influx.query(Q_HOST_CPU, hosts_at),
            influx.query(Q_HOST_MEM, hosts_at),
            influx.query(Q_HOST_NOW, hosts_at),
        ]

    def _base_queries(self, now: datetime) -> list[Awaitable[list[Row]]]:
        win = windows_for(now, ZoneInfo(settings.default_timezone))

        def at(start: datetime, **extra: object) -> dict[str, object]:
            """Params of a read from `start` (never before DATA_FLOOR) to `now`."""
            return {"start": max(start, DATA_FLOOR), "stop": now, **extra}

        return [
            store.query(Q_TOTAL, at(win.today)),
            store.query(Q_TOTAL, at(win.week)),
            store.query(Q_TOTAL, at(win.month)),
            store.query(Q_SPARK, at(now - SPARK_SPAN)),
            store.query(Q_SHARE, at(win.today)),
            store.query(
                Q_SESSION_COST, at(now - SESSION_LOOKBACK, since=now - ACTIVE_WINDOW)
            ),
            store.query(Q_SESSION_SEEN, at(now - ACTIVE_WINDOW)),
            store.query(Q_CONTEXTS, at(now - CONTEXT_LOOKBACK)),
            store.query(Q_TOKENS, at(win.today)),
            store.query(Q_ACTIVITY, at(win.today)),
            store.query(Q_REQUESTS, at(now - REQUESTS_LOOKBACK, limit=REQUESTS_SHOWN)),
            # The "/h now" rate: the last hour, summed whole (the chart's newest 5-minute
            # bucket is partial, so twelve of them cover 55 to 60 minutes).
            store.query(Q_TOTAL, at(now - RATE_WINDOW)),
        ]

    def _base_from(
        self, now: datetime, rows: list[list[Row]], day: DayRows
    ) -> UsageSnapshot:
        (
            today,
            week,
            month,
            spark,
            share,
            session_cost,
            session_seen,
            contexts,
            tokens,
            activity,
            requests,
            last_hour,
        ) = rows
        cache = latency = None
        if day.requests is not None:
            events = day.requests.value
            cache = [r for r in events if r.get("result") != LATENCY_YIELD]
            latency = [r for r in events if r.get("result") == LATENCY_YIELD]
        hooks = None if day.hooks is None else _hooks(day.hooks.value)
        active = _active_sessions(
            session_cost,
            session_seen,
            _contexts(contexts, now - ACTIVE_WINDOW),
            hooks,
            None if day.hooks is None else day.hooks.read_at,
        )
        return UsageSnapshot(
            read_at=now,
            rate_hour=bounded_sum(map(_usd_total, last_hour), MAX_USD),
            spend=SpendTotals(
                today=bounded_sum(map(_usd_total, today), MAX_USD),
                week=bounded_sum(map(_usd_total, week), MAX_USD),
                month=bounded_sum(map(_usd_total, month), MAX_USD),
            ),
            spark=[
                SparkPoint(at=_when(r), model=_label(r, "model"), usd=_usd_total(r))
                for r in spark
            ],
            share=_share(share),
            breakdown_by=READY_BREAKDOWN,
            breakdown=[],
            active=active[:SESSIONS_SHOWN],
            active_more=max(len(active) - SESSIONS_SHOWN, 0),
            requests=[req for r in requests if (req := _request(r)) is not None],
            tokens=_tokens(tokens),
            cache=None if cache is None else _cache(cache),
            latency=None if latency is None else _latency(latency),
            tools=None if day.tools is None else _tools(day.tools.value),
            hooks=hooks,
            activity=_activity(activity),
            code=_code(activity),
            hosts=[],
        )


def _share(rows: list[Row]) -> list[ShareRow]:
    """Today's spend per source, the most first; past VALUES_SHOWN the rest are one row, last,
    holding their sum."""
    ordered = sorted(
        (ShareRow(source=_label(r, "query_source"), usd=_usd_total(r)) for r in rows),
        key=lambda s: _by_amount(s.usd),
    )
    if len(ordered) <= VALUES_SHOWN:
        return ordered
    shown, rest = ordered[: VALUES_SHOWN - 1], ordered[VALUES_SHOWN - 1 :]
    return [
        *shown,
        ShareRow(
            source=merged_label({s.source for s in shown}, len(rest)),
            usd=bounded_sum((s.usd for s in rest), MAX_USD),
        ),
    ]


def _breakdown_from(
    breakdown_by: BreakdownDimension, rows: list[Row]
) -> list[BreakdownRow]:
    """Today's spend per value of the dimension's tag, the most first; past BREAKDOWN_ROWS the
    rest are one row, last, holding their sum."""
    tag = BREAKDOWN_TAGS[breakdown_by]
    ordered = sorted(
        (BreakdownRow(label=_label(r, tag), usd=_usd_total(r)) for r in rows),
        key=lambda b: _by_amount(b.usd),
    )
    if len(ordered) <= BREAKDOWN_ROWS:
        return ordered
    shown, rest = ordered[: BREAKDOWN_ROWS - 1], ordered[BREAKDOWN_ROWS - 1 :]
    label = merged_label({b.label for b in shown}, len(rest))
    return [
        *shown,
        BreakdownRow(
            label=label,
            usd=bounded_sum((b.usd for b in rest), MAX_USD),
            merged=len(rest),
        ),
    ]


def _hosts_from(rows: list[list[Row]], now: datetime) -> list[HostMetrics]:
    """The host charts from the cpu, mem and latest-size queries' rows (in that order); none when
    no host query ran (no InfluxDB configured)."""
    if not rows:
        return []
    host_cpu, host_mem, host_now = rows
    return _host_metrics(settings.metric_hosts, host_cpu, host_mem, host_now, now)


def _compose(
    base: UsageSnapshot,
    breakdown_by: BreakdownDimension,
    breakdown: list[BreakdownRow],
    span: HostSpan,
    hosts: list[HostMetrics],
) -> UsageSnapshot:
    """The page's snapshot: the base figures with one dimension's breakdown and one span's host
    charts."""
    return base.model_copy(
        update={
            "breakdown_by": breakdown_by,
            "breakdown": breakdown,
            "host_span": span,
            "hosts": hosts,
        }
    )


async def _all_or_stop(reads: list[Awaitable[list[Row]]]) -> list[list[Row]]:
    """Every read's rows, in order; or, at the first failure, every other read stopped (none is
    left reading with nobody waiting for it) and that failure raised."""
    tasks = [asyncio.ensure_future(r) for r in reads]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    for t in tasks:
        if not t.cancelled() and (e := t.exception()) is not None:
            raise e
    return [t.result() for t in tasks]


async def _read_slices(
    query: StoreRead,
    name: str,
    slices: list[tuple[datetime, datetime]],
    params: Mapping[str, object],
    gate: asyncio.Semaphore,
    now: datetime,
    kept: Kept[list[Row]] | None,
) -> Kept[list[Row]] | None:
    """Every slice's rows of one query, read at `now`; when any slice fails (logged), `kept`
    itself: what the query last read, None with nothing recent. Each slice is its own task, so
    the first failure (which already decides that) stops the rest instead of waiting for every
    remaining slice's query."""
    stopped = False

    async def read(start: datetime, stop: datetime) -> list[Row]:
        nonlocal stopped
        async with gate:
            if stopped:  # a slice already failed: the answer is `kept`
                return []
            try:
                return await store.query(
                    query, {**params, "start": start, "stop": stop}
                )
            except Exception:
                stopped = True
                raise

    reads = [asyncio.create_task(read(a, b)) for a, b in slices]
    try:
        if reads:
            await asyncio.wait(reads, return_when=asyncio.FIRST_EXCEPTION)
    finally:
        for t in reads:
            t.cancel()
        await asyncio.gather(*reads, return_exceptions=True)
    failed = next(
        (e for t in reads if not t.cancelled() and (e := t.exception()) is not None),
        None,
    )
    if failed is None:
        return Kept(now, [r for t in reads for r in t.result()])
    expected = isinstance(failed, _READ_ERRORS)
    logger.log(
        logging.WARNING if expected else logging.ERROR,
        "%s query failed (%s); its sections show %s",
        name,
        type(failed).__name__,
        "unavailable" if kept is None else "what it last read",
        extra={"query": name, "error_type": type(failed).__name__},
        exc_info=None if expected else failed,
    )
    return kept


def day_slices(day_start: datetime, now: datetime) -> list[tuple[datetime, datetime]]:
    """[day_start, now) cut into DAY_SLICE pieces, the last one ending at `now`. Empty when `now`
    is not after day_start: a range whose start is its stop holds nothing."""
    out = []
    start = day_start
    while start < now:
        stop = min(start + DAY_SLICE, now)
        out.append((start, stop))
        start = stop
    return out


class DayRows(NamedTuple):
    """Today's event rows, per query, each with when it was read; None for one with nothing
    recent. `requests` is Q_CACHE's, its "cache" and "latency" yields together."""

    requests: Kept[list[Row]] | None
    tools: Kept[list[Row]] | None
    hooks: Kept[list[Row]] | None


UNREAD = DayRows(requests=None, tools=None, hooks=None)


def _recent(rows: DayRows, now: datetime) -> DayRows:
    """`rows` without each query's that are twice DAY_TTL old at `now`."""
    return DayRows(
        *(None if r is None or abs(now - r.read_at) >= 2 * DAY_TTL else r for r in rows)
    )


class Board(NamedTuple):
    """Every view the page can show, from one read cycle: its Chicago day, when the cycle began
    (loop time), and each (dimension, span) snapshot."""

    day: datetime
    began: float
    views: Mapping[tuple[BreakdownDimension, HostSpan], UsageSnapshot]
    # The views whose breakdown or host set could not be read this cycle: shown with that part
    # empty, marked stale.
    stale_views: frozenset[tuple[BreakdownDimension, HostSpan]] = frozenset()


def _raised_at(e: BaseException) -> tuple[str, str, int]:
    """A defect's type and the file and line it was raised at."""
    frames = traceback.extract_tb(e.__traceback__)
    last = frames[-1] if frames else None
    return (
        type(e).__name__,
        last.filename if last else "",
        (last.lineno or 0) if last else 0,
    )


def _chicago_today() -> datetime:
    return windows_for(utc_now(), ZoneInfo(settings.default_timezone)).today


def until_midnight(now: datetime) -> float:
    """Seconds from `now` to the next Chicago midnight (at least 1, so the loop never spins)."""
    win = windows_for(now, ZoneInfo(settings.default_timezone))
    nxt = windows_for(
        win.today + timedelta(days=1, hours=2), ZoneInfo(settings.default_timezone)
    )
    return max((nxt.today - now).total_seconds(), 1.0)


class DayFigures(NamedTuple):
    """One read of today's event rows: which day, when, the rows, and whether a query of it
    failed (its rows then an earlier read's, or None)."""

    day_start: datetime
    read_at: datetime
    rows: DayRows
    failed: bool = False


def _active_sessions(
    cost_rows: list[Row],
    seen_rows: list[Row],
    contexts: dict[str, tuple[AgentContext | None, list[AgentContext]]] | None = None,
    hooks: HookTotals | None = None,
    hooks_at: datetime | None = None,
) -> list[ActiveSession]:
    """Sessions with a cost point inside ACTIVE_WINDOW, each with its cost so far, its agents'
    context sizes and the time its hooks took today: None when hooks could not be read, or when
    they were read (`hooks_at`) before the session's first cost point.

    A session's points can arrive from more than one host or repo, and without repo tags (a
    folder given an origin mid-session), so its rows merge: costs add, and it is shown where it
    last sent from, a real name winning over NONE_LABEL.
    """
    contexts = contexts or {}

    def sent_at(row: Row) -> datetime:
        at = row.get("_time")
        return at if isinstance(at, datetime) else DATA_FLOOR

    seen = {
        sid: _when(r)
        for r in seen_rows
        if isinstance(sid := r.get("session.id"), str) and sid
    }
    began: dict[str, datetime] = {}
    for r in cost_rows:
        sid, first = r.get("session.id"), r.get("first")
        if isinstance(sid, str) and isinstance(first, datetime):
            began[sid] = min(first, began.get(sid, first))

    def hook_ms(sid: str) -> int | None:
        if hooks is None:
            return None
        unseen = hooks_at is not None and sid in began and began[sid] > hooks_at
        return hooks.by_session.get(sid, None if unseen else 0)

    merged: dict[str, ActiveSession] = {}
    for r in sorted(cost_rows, key=sent_at):
        sid = r.get("session.id")
        if not isinstance(sid, str) or sid not in seen:
            continue
        host, repo = _label(r, "host.name"), _label(r, "vcs.repository.name")
        prior = merged.get(sid)
        if prior is None:
            main, subagents = contexts.get(sid, (None, []))
            merged[sid] = ActiveSession(
                session_id=sid,
                host=host,
                repo=repo,
                usd=_usd_total(r),
                last_seen=seen[sid],
                context_tokens=main.tokens if main else None,
                model=main.model if main else None,
                subagents=subagents,
                hook_ms=hook_ms(sid),
            )
        else:
            merged[sid] = prior.model_copy(
                update={
                    "usd": bounded_sum((prior.usd, _usd_total(r)), MAX_USD),
                    "repo": repo if repo != NONE_LABEL else prior.repo,
                    "host": host if host != NONE_LABEL else prior.host,
                }
            )
    return sorted(merged.values(), key=lambda s: _by_amount(s.usd))


def _attrs(row: Row) -> dict[str, object] | None:
    """An api_request event's attributes; None when they are not a JSON object."""
    raw = row.get("_value")
    if not isinstance(raw, str):
        return None
    try:
        attrs = json.loads(raw)
        # A lone surrogate escape ("\\ud83d") is valid JSON but cannot be written as UTF-8:
        # the page would fail to encode. UnicodeEncodeError is a ValueError.
        json.dumps(attrs, ensure_ascii=False).encode("utf-8")
    except ValueError, RecursionError:
        # Not JSON, or JSON Python will not hold: a number past 4,300 digits, nesting past the
        # recursion limit. (NaN / Infinity parse, and _number reads them as 0.)
        logger.warning(
            "api_request attributes are not readable JSON", extra={"chars": len(raw)}
        )
        return None
    return attrs if isinstance(attrs, dict) else None


def _thread(attrs: dict[str, object]) -> tuple[str, str] | None:
    """(thread key, label) for an agent's request: the session's main agent, or one subagent
    (by its agent_id). None for a request no agent made (summaries, session titles)."""
    source = attrs.get("query_source")
    if source == MAIN_SOURCE:
        return MAIN_SOURCE, "main"
    if isinstance(source, str) and source.startswith(SUBAGENT_PREFIX):
        agent_id = attrs.get("agent_id")
        name = attrs.get("agent.name")
        label = name if isinstance(name, str) and name else source.rsplit(":", 1)[-1]
        return (agent_id if isinstance(agent_id, str) and agent_id else source), label
    return None


def _spelled(value: object) -> object:
    """An event attribute that spells a number as that number, by the store reads' own rule, so
    the ticker and the cache table read one request alike; anything else as it is."""
    return usage_crud.spelled_number(value) if isinstance(value, str) else value


def _context_tokens(attrs: dict[str, object]) -> int | None:
    """What one request sent the model: input + cache read + cache creation tokens; None when a
    part is not a sane count (never a small figure that hides it)."""
    return _count_sum(
        _count_total(_spelled(attrs.get(f)))
        for f in ("input_tokens", "cache_read_tokens", "cache_creation_tokens")
    )


def _model(attrs: dict[str, object]) -> str:
    model = attrs.get("model")
    return model if isinstance(model, str) and model else NONE_LABEL


def _contexts(
    rows: list[Row], subagent_since: datetime
) -> dict[str, tuple[AgentContext | None, list[AgentContext]]]:
    """Per session: its main agent's context and each subagent's, from each thread's latest
    request (context = input + cache read + cache creation tokens), the newest subagent first. A
    subagent counts only when its latest request is at or after `subagent_since`, and is one of
    the SUBAGENTS_SHOWN newest of them all."""
    latest: dict[tuple[str, str], AgentContext] = {}
    for r in rows:
        sid = r.get("session.id")
        attrs = _attrs(r)
        thread = _thread(attrs) if attrs is not None else None
        if not isinstance(sid, str) or attrs is None or thread is None:
            continue
        key, label = thread
        seen = AgentContext(
            label=label,
            main=key == MAIN_SOURCE,
            tokens=_context_tokens(attrs),
            at=_when(r),
            model=_model(attrs),
        )
        prior = latest.get((sid, key))
        if prior is None or seen.at > prior.at:
            latest[(sid, key)] = seen
    mains = {sid: ctx for (sid, _), ctx in latest.items() if ctx.main}
    subs: dict[str, list[AgentContext]] = {sid: [] for sid, _ in latest}
    live = [
        (sid, ctx)
        for (sid, _), ctx in latest.items()
        if not ctx.main and ctx.at >= subagent_since
    ]
    live.sort(key=lambda found: found[1].at, reverse=True)
    for sid, ctx in live[:SUBAGENTS_SHOWN]:
        subs[sid].append(ctx)
    return {sid: (mains.get(sid), agents) for sid, agents in subs.items()}


def _request(row: Row) -> RequestRow | None:
    """One ticker row from an api_request event's attributes; None when they are not JSON."""
    attrs = _attrs(row)
    if attrs is None:
        return None
    cost = _spelled(attrs.get("cost_usd"))
    return RequestRow(
        at=_when(row),
        model=_model(attrs),
        host=_label(row, "host.name"),
        repo=_label(row, "vcs.repository.name"),
        usd=_total(cost, MAX_USD),
        output_tokens=_count_total(_spelled(attrs.get("output_tokens"))),
        duration_ms=_count_total(_spelled(attrs.get("duration_ms"))),
        context_tokens=_context_tokens(attrs),
    )


def _tokens(rows: list[Row]) -> TokenTotals:
    by_type = {_label(r, "type"): _count_total(r.get("_value")) for r in rows}
    return TokenTotals(
        input=by_type.pop("input", 0),
        output=by_type.pop("output", 0),
        cache_read=by_type.pop("cacheRead", 0),
        cache_creation=by_type.pop("cacheCreation", 0),
        other=_count_sum(by_type.values()),
    )


def _cache(rows: list[Row]) -> list[CacheRow]:
    """Today's cache use per model (its prompt-size tiers and hour slices summed), the most-read
    first. Dollars saved are priced per tier and summed per model, then bounded: a model's total
    past MAX_USD is not a sane amount (None, shown as –). None too for a model CACHE_PRICES does
    not list (`priced` tells the two apart). Past VALUES_SHOWN models the rest are one row, last,
    holding their sums."""
    merged: dict[str, CacheRow] = {}
    saved: dict[str, list[float | None]] = {}
    for r in rows:
        model = _label(r, "model")
        row = CacheRow(
            model=model,
            input=_count_total(r.get("input")),
            read=_count_total(r.get("read")),
            write_5m=_count_total(r.get("w5")),
            write_1h=_count_total(r.get("w1")),
            saved_usd=None,
            priced=model in CACHE_PRICES,
        )
        if prices := CACHE_PRICES.get(model):
            price = prices[1] if r.get("tier") == LONG_TIER else prices[0]
            read, w5, w1 = row.read, row.write_5m, row.write_1h
            saved.setdefault(model, []).append(
                cache_saved_usd(price, read, w5, w1)
                if read is not None and w5 is not None and w1 is not None
                else None  # a dirty count: what caching saved is unknown
            )
        if (prior := merged.get(model)) is not None:
            row = row.model_copy(
                update={
                    f: _count_sum((getattr(prior, f), getattr(row, f)))
                    for f in ("input", "read", "write_5m", "write_1h")
                }
            )
        merged[model] = row
    for model, parts in saved.items():
        merged[model].saved_usd = bounded_sum(parts, MAX_USD)
    ordered = sorted(merged.values(), key=lambda c: (c.read is None, -(c.read or 0)))
    if len(ordered) <= VALUES_SHOWN:
        return ordered
    shown, rest = ordered[: VALUES_SHOWN - 1], ordered[VALUES_SHOWN - 1 :]
    priced = [c for c in rest if c.priced]
    return [
        *shown,
        CacheRow(
            model=merged_label({c.model for c in shown}, len(rest)),
            input=_count_sum(c.input for c in rest),
            read=_count_sum(c.read for c in rest),
            write_5m=_count_sum(c.write_5m for c in rest),
            write_1h=_count_sum(c.write_1h for c in rest),
            saved_usd=bounded_sum((c.saved_usd for c in priced), MAX_USD)
            if priced
            else None,
            priced=bool(priced),
        ),
    ]


def _host_metrics(
    hosts: list[str],
    cpu_rows: list[Row],
    mem_rows: list[Row],
    latest_rows: list[Row],
    now: datetime,
) -> list[HostMetrics]:
    """Each configured host, in the configured order, with its CPU and memory bands in time
    order, whether it is reporting, when it last did, and its latest sizes while it is. A host with no points
    still appears, with empty series."""
    now_rows = [r for r in latest_rows if _when(r) >= now - HOST_NOW_LOOKBACK]
    reporting = {r.get("host") for r in now_rows}
    last_at = {r.get("host"): _when(r) for r in sorted(latest_rows, key=_when)}

    def latest(rows: list[Row], host: str, measurement: str, field: str) -> int | None:
        for r in rows:
            if (
                r.get("host") == host
                and r.get("_measurement") == measurement
                and r.get("_field") == field
                and (value := _number(r.get("_value"), MAX_COUNT)) is not None
            ):
                return int(value)
        return None

    def values(
        rows: list[Row], host: str, measurement: str, field: str
    ) -> dict[datetime, float]:
        return {
            _when(r): value
            for r in rows
            if r.get("host") == host
            and r.get("_measurement") == measurement
            and r.get("_field") == field
            and (value := _number(r.get("_value"), MAX_COUNT)) is not None
        }

    def points(by_time: Mapping[datetime, float]) -> list[MetricPoint]:
        return [MetricPoint(at=t, value=by_time[t]) for t in sorted(by_time)]

    def cache(host: str, total: int | None) -> dict[datetime, float]:
        """Cached + buffered bytes as a percent of the latest total (none without a total)."""
        if not total:
            return {}
        cached = values(mem_rows, host, "mem", "cached")
        buffered = values(mem_rows, host, "mem", "buffered")
        return {
            t: (cached.get(t, 0.0) + buffered.get(t, 0.0)) / total * 100.0
            for t in cached.keys() | buffered.keys()
        }

    result = []
    for h in hosts:
        total = latest(latest_rows, h, "mem", "total")
        cpu = [
            BandSeries(band=band, points=points(values(cpu_rows, h, "cpu", field)))
            for field, band in CPU_BANDS.items()
        ]
        mem = [
            BandSeries(
                band=HostBand.USED,
                points=points(values(mem_rows, h, "mem", "used_percent")),
            ),
            BandSeries(band=HostBand.CACHE, points=points(cache(h, total))),
        ]
        result.append(
            HostMetrics(
                host=h,
                reporting=h in reporting,
                last_at=last_at.get(h),
                cpu=[b for b in cpu if b.points],
                mem=[b for b in mem if b.points],
                swap=points(values(mem_rows, h, "swap", "used_percent")),
                cores=latest(now_rows, h, "system", "n_cpus"),
                mem_used_bytes=latest(now_rows, h, "mem", "used"),
                mem_total_bytes=latest(now_rows, h, "mem", "total"),
            )
        )
    return result


LINES = usage_crud.LINES
LINES_REMOVED = LINES + ":removed"
COMMITS = usage_crud.COMMITS
SESSIONS = usage_crud.SESSIONS


def _counter(row: Row) -> str:
    """Which counter a Q_ACTIVITY row adds to. Lines are split by their `type` tag; a line count
    with no type counts as added (never dropped), and removed lines are never shown as added."""
    name = _label(row, "_measurement")
    return LINES_REMOVED if name == LINES and _label(row, "type") == "removed" else name


def _activity(rows: list[Row]) -> Activity:
    """Today's counters, every repo's added up."""
    parts: dict[str, list[int | None]] = {}
    for r in rows:
        parts.setdefault(_counter(r), []).append(_count_total(r.get("_value")))
    return Activity(
        lines_added=_count_sum(parts.get(LINES, [])),
        lines_removed=_count_sum(parts.get(LINES_REMOVED, [])),
        commits=_count_sum(parts.get(COMMITS, [])),
        sessions=_count_sum(parts.get(SESSIONS, [])),
    )


def _code(rows: list[Row]) -> list[RepoCode]:
    """Today's code output per repo (lines added and removed, commits), the most lines first;
    a repo with an unknown figure last."""
    parts: dict[str, dict[str, list[int | None]]] = {}
    for r in rows:
        counter = _counter(r)
        if counter in (LINES, LINES_REMOVED, COMMITS):
            repo = parts.setdefault(_label(r, "vcs.repository.name"), {})
            repo.setdefault(counter, []).append(_count_total(r.get("_value")))
    out = [
        RepoCode(
            repo=repo,
            lines_added=_count_sum(p.get(LINES, [])),
            lines_removed=_count_sum(p.get(LINES_REMOVED, [])),
            commits=_count_sum(p.get(COMMITS, [])),
        )
        for repo, p in parts.items()
    ]

    def lines(c: RepoCode) -> tuple[bool, int]:
        total = _count_sum((c.lines_added, c.lines_removed))
        return total is None, -(total or 0)

    return sorted(out, key=lines)


def _percentile(values: list[float], p: int) -> int:
    """The nearest-rank p-th percentile of `values` (sorted, not empty), in whole units."""
    return round(values[max(math.ceil(p / 100 * len(values)) - 1, 0)])


def _times(values: list[float]) -> Spread | None:
    """The typical (p50) and worst (p95) of `values`; None when there are none."""
    if not values:
        return None
    values = sorted(values)
    return Spread(p50=_percentile(values, 50), p95=_percentile(values, 95))


def _ms(value: object) -> float | None:
    """A reported time in ms; None when unreported (Q_CACHE's -1) or not a sane duration."""
    ms = _number(value, MAX_MS)
    return None if ms is None or ms < 0 else ms


def _latency(rows: list[Row]) -> list[LatencyRow]:
    """Today's time to first token and request duration per model: typical (p50) and worst
    (p95), the busiest model first. A time a request did not report is left out of its spread,
    never counted as 0. Past VALUES_SHOWN models the rest are one row, last, over all their
    requests."""
    ttft: dict[str, list[float]] = {}
    took: dict[str, list[float]] = {}
    for r in rows:
        model = _label(r, "model")
        firsts, totals = ttft.setdefault(model, []), took.setdefault(model, [])
        if (t := _ms(r.get("ttft"))) is not None:
            firsts.append(t)
        if (d := _ms(r.get("took"))) is not None:
            totals.append(d)

    def requests(model: str) -> int:
        return max(len(ttft[model]), len(took[model]))

    def row(label: str, models: Sequence[str]) -> LatencyRow:
        return LatencyRow(
            model=label,
            requests=sum(map(requests, models)),
            ttft_ms=_times([t for m in models for t in ttft[m]]),
            took_ms=_times([t for m in models for t in took[m]]),
        )

    ordered = sorted(ttft, key=lambda m: -requests(m))
    if len(ordered) <= VALUES_SHOWN:
        return [row(m, [m]) for m in ordered]
    shown, rest = ordered[: VALUES_SHOWN - 1], ordered[VALUES_SHOWN - 1 :]
    return [
        *(row(m, [m]) for m in shown),
        row(merged_label(shown, len(rest)), rest),
    ]


TOOL_FIELDS = ("decided", "rejected", "ran", "failed", "ms")


def _tools(rows: list[Row]) -> list[ToolRow]:
    """Today's use of each tool (its slices summed; the slowest run is the slowest of them):
    the most run time first, a tool with an unknown time last."""
    parts: dict[str, dict[str, list[int | None]]] = {}
    for r in rows:
        tool = parts.setdefault(_label(r, "tool"), {})
        for f in (*TOOL_FIELDS, "slowest"):
            tool.setdefault(f, []).append(_count_total(r.get(f)))
    out = []
    for name, p in parts.items():
        slowest = p["slowest"]
        out.append(
            ToolRow(
                tool=name,
                **{f: _count_sum(p[f]) for f in TOOL_FIELDS},
                slowest_ms=None
                if any(v is None for v in slowest)
                else max(v for v in slowest if v is not None),
            )
        )
    return sorted(out, key=lambda t: (t.ms is None, -(t.ms or 0)))


def _hooks(rows: list[Row]) -> HookTotals:
    """Today's hook runs and the time they took, overall and per session (its slices summed)."""
    runs: list[int | None] = []
    ms: dict[str, list[int | None]] = {}
    for r in rows:
        runs.append(_count_total(r.get("runs")))
        ms.setdefault(_label(r, "session"), []).append(_count_total(r.get("ms")))
    by_session = {sid: _count_sum(parts) for sid, parts in ms.items()}
    return HookTotals(
        runs=_count_sum(runs),
        ms=_count_sum(by_session.values()),
        by_session=by_session,
    )


usage_core_service = UsageCoreService()
