"""The agents' insights over a range: each agent's context over time and the compactions, read
from the raw events (kept 30 days), and the daily figures per hook, tool, model, agent type,
permission decision, MCP transport, skill and slash command, read from the events' daily rollup
(claude_event_daily, kept for good).

Context is what one request sent the model: input + cache read + cache creation tokens. A chart
needs no more than a few hundred points an agent, so the store answers each agent's largest
context per window (the range over SERIES_POINTS); over a week or a month only the sessions'
main agents are read, subagents too over a day.
"""

from collections.abc import Awaitable, Callable, Collection
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_logging import masked
from app.core.config import settings
from app.crud import usage_crud
from app.crud.usage_crud import Row
from app.models.enum_model import ErrorKind, InsightRange
from app.schemas.insights_schema import (
    AgentSeries,
    CompactionRow,
    ContextPoint,
    ErrorLine,
    HookLine,
    InsightFigures,
    Insights,
    ModelLatency,
    RepoTime,
    SubagentUse,
    Tally,
    Timings,
    TodayChecks,
    ToolUse,
)
from app.schemas.usage_schema import NONE_LABEL
from app.services.core.history_core_service import day_start, today
from app.services.core.usage_store_core_service import (
    STORE_ERRORS,
    Params,
    StoreRead,
    store,
)

# Each range's length; today's is at most a day, and its series is windowed as a day's.
SPANS: dict[InsightRange, timedelta] = {
    InsightRange.TODAY: timedelta(days=1),
    InsightRange.DAY: timedelta(days=1),
    InsightRange.WEEK: timedelta(days=7),
    InsightRange.MONTH: timedelta(days=30),
}
# Windows per range for the context series: 8 minutes over a day, 56 over a week, 4 h over 30 days.
SERIES_POINTS = 180
# The newest compactions a range reads: each a dot on its chart.
COMPACTIONS_READ = 500
# Today's chart: the active agents over the last hour, a point a minute.
LIVE_SPAN = timedelta(hours=1)
LIVE_EVERY = timedelta(minutes=1)
MAX_COUNT = 10**15

HOOK_DONE = usage_crud.HOOK_DONE
TOOL_RESULT = usage_crud.TOOL_RESULT
TOOL_DECISION = "tool_decision"
SUBAGENT_DONE = usage_crud.SUBAGENT_DONE
# A duration in ms past this (11.6 days) is not a sane one: it is left out of the percentiles.
MAX_MS = 10**9
SKILL = "skill_activated"
PROMPT = "user_prompt"
MCP = usage_crud.MCP_CONNECTION
DAILY_NAMES = (
    HOOK_DONE,
    TOOL_RESULT,
    TOOL_DECISION,
    usage_crud.API_REQUEST,
    SUBAGENT_DONE,
    usage_crud.COMPACTION,
    SKILL,
    PROMPT,
    MCP,
)


# The ranges a day long at most: their context chart draws subagents too.
DAY_LONG = frozenset({InsightRange.TODAY, InsightRange.DAY})

# A line breaks where its agent made no request for this many windows.
GAP_WINDOWS = 4


def range_start(span: InsightRange, now: datetime) -> datetime:
    """Where `span` ending at `now` starts: today's midnight in the display zone for TODAY,
    else `now` less its length."""
    if span is InsightRange.TODAY:
        return day_start(today(now))
    return now - SPANS[span]


def span_days(span: InsightRange) -> float:
    """The days `span` holds, as the thresholds count a day's rate limits and errors over it."""
    return SPANS[span] / timedelta(days=1)


def window(span: InsightRange) -> timedelta:
    """The context series' window over `span`: the span over SERIES_POINTS, a minute at least."""
    return max(SPANS[span] / SERIES_POINTS, timedelta(minutes=1))


class InsightsUnavailableError(Exception):
    """The store could not be read just now."""


def _contexts_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.context_points(
        db,
        p.time("start"),
        p.time("stop"),
        timedelta(seconds=p.integer("every_s")),
        max_count=MAX_COUNT,
        mains_only=bool(p.integer("mains_only")),
    )


def _compactions_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.compactions(
        db, p.time("start"), p.time("stop"), COMPACTIONS_READ, max_count=MAX_COUNT
    )


def _daily_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.event_day_sums(db, p.time("start"), p.time("stop"), DAILY_NAMES)


def _hook_repos_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.hook_repo_sums(db, p.time("start"), p.time("stop"))


def _timings_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.event_timings(
        db,
        p.time("start"),
        p.time("stop"),
        max_ms=MAX_MS,
        slow_ms=p.integer("slow_ms"),
    )


def _errors_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.event_errors(db, p.time("start"), p.time("stop"))


Q_CONTEXT_SERIES = StoreRead("context series", _contexts_read, history=True)
Q_TIMINGS = StoreRead("timings", _timings_read, history=True)
Q_ERRORS = StoreRead("errors", _errors_read, history=True)
Q_COMPACTIONS = StoreRead("compactions", _compactions_read, history=True)
Q_EVENT_DAYS = StoreRead("event days", _daily_read, history=True)
Q_HOOK_REPOS = StoreRead("hook repos", _hook_repos_read, history=True)


# Today's own (a day, an hour): read beside the board's, so the panel never waits behind the long
# reads of Trends and Insights.
TODAY_CONTEXT_SERIES = Q_CONTEXT_SERIES._replace(history=False)
TODAY_TIMINGS = Q_TIMINGS._replace(history=False)
TODAY_ERRORS = Q_ERRORS._replace(history=False)
TODAY_EVENT_DAYS = Q_EVENT_DAYS._replace(history=False)
TODAY_HOOK_REPOS = Q_HOOK_REPOS._replace(history=False)


def _text(row: Row, key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) and value else NONE_LABEL


def _named(row: Row, key: str, known: str) -> str:
    """The row's value when it names one, else `known`."""
    value = _text(row, key)
    return known if value == NONE_LABEL else value


def _count(row: Row, key: str) -> int:
    value = row.get(key)
    return int(value) if isinstance(value, int | float) and value > 0 else 0


def _figure(row: Row, key: str) -> float:
    value = row.get(key)
    return float(value) if isinstance(value, int | float) and value > 0 else 0.0


def _mean(total: float, n: int) -> float | None:
    return total / n if n else None


def _ms_or_none(row: Row | None, key: str) -> float | None:
    value = None if row is None else row.get(key)
    return float(value) if isinstance(value, int | float) and value >= 0 else None


def _time_or_none(row: Row | None, key: str) -> datetime | None:
    value = None if row is None else row.get(key)
    return value if isinstance(value, datetime) else None


def timings(rows: list[Row]) -> Timings:
    """The raw events' percentiles per (event, item), an absent item named NONE_LABEL as the
    daily figures name it."""
    out: Timings = {}
    for r in rows:
        name, item = r.get("name"), r.get("item")
        if isinstance(name, str):
            out[(name, item if isinstance(item, str) and item else NONE_LABEL)] = r
    return out


def slow_ms() -> int:
    """A hook run past this many ms counts as slow (settings.thresholds.hook_run_s)."""
    return round(settings.thresholds.hook_run_s * 1000)


def _when(row: Row) -> datetime:
    value = row.get("_time")
    if not isinstance(value, datetime):
        raise InsightsUnavailableError(f"a row has no time: {sorted(row)}")
    return value


def series(rows: list[Row]) -> list[AgentSeries]:
    """One series per agent (session and thread), its points in time order; mains first, then
    by session and label. An agent's model, host and repo are the latest its windows name. A
    window with no number for the tokens is left out."""
    found: dict[tuple[str, str], AgentSeries] = {}
    for r in rows:
        tokens = r.get("_value")
        session = r.get("session.id")
        thread = r.get("thread")
        if not isinstance(session, str) or not isinstance(thread, str):
            continue
        key = (session, thread)
        agent = found.get(key)
        if agent is None:
            main = thread == usage_crud.MAIN_KEY
            agent = AgentSeries(
                session_id=session,
                host=_text(r, "host.name"),
                repo=_text(r, "vcs.repository.name"),
                main=main,
                label="main" if main else _text(r, "label"),
                model=_text(r, "model"),
                points=[],
            )
            found[key] = agent
        else:
            agent.model = _named(r, "model", agent.model)
            agent.host = _named(r, "host.name", agent.host)
            agent.repo = _named(r, "vcs.repository.name", agent.repo)
        if isinstance(tokens, int) and tokens >= 0:
            agent.points.append(ContextPoint(at=_when(r), tokens=tokens))
    shown = [a for a in found.values() if a.points]
    for a in shown:
        a.points.sort(key=lambda p: p.at)
    return sorted(shown, key=lambda a: (not a.main, a.session_id, a.label))


def compactions(rows: list[Row]) -> list[CompactionRow]:
    out = []
    for r in rows:
        session = r.get("session.id")
        before, after = r.get("pre"), r.get("post")
        out.append(
            CompactionRow(
                at=_when(r),
                session_id=session if isinstance(session, str) else NONE_LABEL,
                host=_text(r, "host.name"),
                repo=_text(r, "vcs.repository.name"),
                trigger=_text(r, "trigger"),
                succeeded=r.get("success") != "false",
                before=before if isinstance(before, int) else None,
                after=after if isinstance(after, int) else None,
            )
        )
    return out


def _grouped(rows: list[Row], name: str, by: Callable[[Row], str]) -> dict[str, Row]:
    """The rows of event `name`, their figures added up per `by` (maxima the largest)."""
    out: dict[str, Row] = {}
    for r in rows:
        if r.get("name") != name:
            continue
        key = by(r)
        prior = out.get(key)
        if prior is None:
            out[key] = dict(r)
            continue
        for field, value in r.items():
            if not isinstance(value, int | float):
                continue
            had = prior.get(field)
            had = had if isinstance(had, int | float) else 0
            prior[field] = max(had, value) if field.endswith("_max") else had + value
    return out


def _item(row: Row) -> str:
    return _text(row, "item")


def _model(row: Row) -> str:
    return _text(row, "model")


def hook_repos(rows: list[Row]) -> dict[str, list[RepoTime]]:
    """Per hook, the repos its time was spent in (Q_HOOK_REPOS' rows), the most first; a repo
    whose runs took no time is left out."""
    out: dict[str, list[RepoTime]] = {}
    for r in rows:
        ms = _figure(r, "duration_ms_sum")
        if ms > 0:
            out.setdefault(_item(r), []).append(
                RepoTime(repo=_text(r, "repo"), total_ms=ms)
            )
    for spent in out.values():
        spent.sort(key=lambda t: (-t.total_ms, t.repo))
    return out


def hooks(
    rows: list[Row], timed: Timings | None = None, repo_rows: list[Row] | None = None
) -> list[HookLine]:
    """Each hook event's figures (`rows`, the rollup's), its percentiles (`timed`) and the repos
    its time was spent in (`repo_rows`, Q_HOOK_REPOS'), the most time first."""
    timed = timed or {}
    repos = hook_repos(repo_rows or [])
    lines = [
        HookLine(
            hook=hook,
            runs=_count(r, "n"),
            scripts=_count(r, "hooks_run"),
            total_ms=_figure(r, "duration_ms_sum"),
            p50_ms=_ms_or_none(t := timed.get((HOOK_DONE, hook)), "p50"),
            p90_ms=_ms_or_none(t, "p90"),
            slowest_ms=_figure(r, "duration_ms_max") or None,
            slow_runs=_count(t or {}, "slow"),
            last_run=_time_or_none(t, "last"),
            last_slow=_time_or_none(t, "last_slow"),
            blocked=_count(r, "blocked"),
            errors=_count(r, "failures"),
            repos=repos.get(hook, []),
        )
        for hook, r in _grouped(rows, HOOK_DONE, _item).items()
    ]
    return sorted(lines, key=lambda h: -h.total_ms)


def tools(rows: list[Row], timed: Timings | None = None) -> list[ToolUse]:
    timed = timed or {}
    lines = [
        ToolUse(
            tool=tool,
            runs=_count(r, "n"),
            failed=_count(r, "failures"),
            total_ms=_figure(r, "duration_ms_sum"),
            p50_ms=_ms_or_none(t := timed.get((TOOL_RESULT, tool)), "p50"),
            p90_ms=_ms_or_none(t, "p90"),
            slowest_ms=_figure(r, "duration_ms_max") or None,
            last_failed=_time_or_none(t, "last_failed"),
        )
        for tool, r in _grouped(rows, TOOL_RESULT, _item).items()
    ]
    return sorted(lines, key=lambda t: -t.total_ms)


def latency(rows: list[Row], timed: Timings | None = None) -> list[ModelLatency]:
    timed = timed or {}
    lines = [
        ModelLatency(
            model=model,
            requests=_count(r, "n"),
            ttft_p50_ms=_ms_or_none(
                t := timed.get((usage_crud.API_REQUEST, model)), "first_p50"
            ),
            ttft_p90_ms=_ms_or_none(t, "first_p90"),
            took_p50_ms=_ms_or_none(t, "p50"),
            took_p90_ms=_ms_or_none(t, "p90"),
        )
        for model, r in _grouped(rows, usage_crud.API_REQUEST, _model).items()
    ]
    return sorted(lines, key=lambda m: -m.requests)


def subagents(rows: list[Row], timed: Timings | None = None) -> list[SubagentUse]:
    timed = timed or {}
    lines = [
        SubagentUse(
            agent_type=kind,
            runs=_count(r, "n"),
            avg_tokens=_mean(_figure(r, "tokens_sum"), _count(r, "n")),
            p50_ms=_ms_or_none(t := timed.get((SUBAGENT_DONE, kind)), "p50"),
            p90_ms=_ms_or_none(t, "p90"),
        )
        for kind, r in _grouped(rows, SUBAGENT_DONE, _item).items()
    ]
    return sorted(lines, key=lambda s: -s.runs)


def tallies(
    rows: list[Row],
    name: str,
    timed: Timings | None = None,
    *,
    named_only: bool = False,
) -> list[Tally]:
    """How often each item of event `name` happened and failed (and, with `timed`, when it last
    failed), the most first. With `named_only`, events with no item (a plain prompt, not a slash
    command) are left out."""
    timed = timed or {}
    lines = [
        Tally(
            item=item,
            count=_count(r, "n"),
            failures=_count(r, "failures"),
            last_failed=_time_or_none(timed.get((name, item)), "last_failed"),
        )
        for item, r in _grouped(rows, name, _item).items()
        if not (named_only and item == NONE_LABEL)
    ]
    return sorted(lines, key=lambda t: (-t.count, t.item))


def _http_status(value: object) -> int | None:
    """An HTTP status as Claude Code reported it (a number, or its digits, 0 to 9 alone); None
    otherwise."""
    text = str(value) if isinstance(value, int | str) else ""
    return int(text) if len(text) == 3 and text.isascii() and text.isdigit() else None


def errors(rows: list[Row]) -> list[ErrorLine]:
    """The errors Claude Code reported, the most first; an email address in a message masked."""
    kinds = {k.value for k in ErrorKind}
    out = []
    for r in rows:
        name, last = r.get("name"), r.get("_time")
        if name not in kinds or not isinstance(last, datetime):
            continue
        message = r.get("message")
        out.append(
            ErrorLine(
                kind=ErrorKind(str(name)),
                http_status=_http_status(r.get("status")),
                message=masked(message) if isinstance(message, str) else "",
                count=_count(r, "n"),
                last=last,
            )
        )
    return sorted(out, key=lambda e: (-e.count, e.kind.value, e.message))


def tool_times(
    checks: TodayChecks | None, tool: str
) -> tuple[float | None, float | None]:
    """A tool's typical (p50) and slow (p90) run today, in ms; None where unread."""
    row = None if checks is None else checks.timed.get((TOOL_RESULT, tool))
    return _ms_or_none(row, "p50"), _ms_or_none(row, "p90")


# Today's checks are read at most this often, however many pages refresh.
TODAY_TTL = timedelta(minutes=1)
_today_held: list[TodayChecks] = []
# A range's percentiles are read at most this often: over 30 days the read takes seconds, and a
# typical or slow run barely moves in minutes.
TIMINGS_TTL = timedelta(minutes=5)
_timings_held: dict[InsightRange, tuple[datetime, Timings]] = {}


async def _range_timings(span: InsightRange, start: datetime, now: datetime) -> Timings:
    """The percentiles over `span` ending at `now`, held TIMINGS_TTL per range; today's never
    past its own midnight."""
    held = _timings_held.get(span)
    if (
        held is not None
        and timedelta(0) <= now - held[0] < TIMINGS_TTL
        and (span is not InsightRange.TODAY or today(held[0]) == today(now))
    ):
        return held[1]
    timed = timings(
        await store.query(
            Q_TIMINGS, {"start": start, "stop": now, "slow_ms": slow_ms()}
        )
    )
    _timings_held[span] = (now, timed)
    return timed


class InsightsCoreService:
    @staticmethod
    def forget() -> None:
        """Drop what is held between reads (today's checks, each range's percentiles): the next
        read reads the store."""
        _today_held.clear()
        _timings_held.clear()

    @staticmethod
    async def today(now: datetime) -> TodayChecks | None:
        """Today's (the display zone's day) checks, read at most every TODAY_TTL; None when the
        store cannot be read (Today then shows no alert and no tool percentiles)."""
        held = _today_held[0] if _today_held else None
        if (
            held is not None
            and timedelta(0) <= now - held.read_at < TODAY_TTL
            and today(held.read_at) == today(now)
        ):
            return held
        bounds = {"start": day_start(today(now)), "stop": now}
        try:
            timed = timings(
                await store.query(TODAY_TIMINGS, {**bounds, "slow_ms": slow_ms()})
            )
            error_rows = await store.query(TODAY_ERRORS, bounds)
            day_rows = await store.query(TODAY_EVENT_DAYS, bounds)
            repo_rows = await store.query(TODAY_HOOK_REPOS, bounds)
        except STORE_ERRORS:
            return None
        checks = TodayChecks(
            read_at=now,
            hooks=hooks(day_rows, timed, repo_rows),
            tools=tools(day_rows, timed),
            timed=timed,
            mcp=tallies(day_rows, MCP, timed),
            errors=errors(error_rows),
        )
        _today_held[:] = [checks]
        return checks

    @staticmethod
    async def live_series(
        sessions: Collection[str], now: datetime
    ) -> list[AgentSeries] | None:
        """Each agent of `sessions` (Today's active ones), its largest context per minute over
        the last LIVE_SPAN; None when the store cannot be read (Today then draws no chart, and
        the rest of the panel stands)."""
        if not sessions:
            return []
        try:
            rows = await store.query(
                TODAY_CONTEXT_SERIES,
                {
                    "start": now - LIVE_SPAN,
                    "stop": now,
                    "every_s": int(LIVE_EVERY.total_seconds()),
                    "mains_only": 0,
                },
            )
        except STORE_ERRORS:
            return None
        return [a for a in series(rows) if a.session_id in sessions]

    @staticmethod
    async def figures(span: InsightRange, now: datetime) -> InsightFigures:
        """The `span` ending at `now`, its tables only (no context series, no compaction list):
        a display's read. InsightsUnavailableError when the store cannot be read."""
        start = range_start(span, now)
        bounds = {"start": start, "stop": now}
        try:
            timed = await _range_timings(span, start, now)
            error_rows = await store.query(Q_ERRORS, bounds)
            days = {"start": day_start(today(start)), "stop": now}
            day_rows = await store.query(Q_EVENT_DAYS, days)
            repo_rows = await store.query(Q_HOOK_REPOS, days)
        except STORE_ERRORS as e:
            raise InsightsUnavailableError(type(e).__name__) from e
        return InsightFigures(
            hooks=hooks(day_rows, timed, repo_rows),
            tools=tools(day_rows, timed),
            subagents=subagents(day_rows, timed),
            skills=tallies(day_rows, SKILL),
            compaction_kinds=tallies(day_rows, usage_crud.COMPACTION),
            mcp=tallies(day_rows, MCP, timed),
            errors=errors(error_rows),
        )

    @staticmethod
    async def read(span: InsightRange, now: datetime) -> Insights:
        """The insights over the `span` ending at `now`. InsightsUnavailableError when the store
        cannot be read."""
        start = range_start(span, now)
        days_from = day_start(today(start))
        every = int(window(span).total_seconds())
        bounds = {"start": start, "stop": now}
        try:
            context_rows = await store.query(
                Q_CONTEXT_SERIES,
                {
                    **bounds,
                    "every_s": every,
                    "mains_only": int(span not in DAY_LONG),
                },
            )
            compaction_rows = await store.query(Q_COMPACTIONS, bounds)
            timed = await _range_timings(span, start, now)
            error_rows = await store.query(Q_ERRORS, bounds)
            days = {"start": days_from, "stop": now}
            day_rows = await store.query(Q_EVENT_DAYS, days)
            repo_rows = await store.query(Q_HOOK_REPOS, days)
        except STORE_ERRORS as e:
            raise InsightsUnavailableError(type(e).__name__) from e
        return Insights(
            range=span,
            start=start,
            stop=now,
            days_from=days_from,
            series=series(context_rows),
            compactions=compactions(compaction_rows),
            hooks=hooks(day_rows, timed, repo_rows),
            tools=tools(day_rows, timed),
            latency=latency(day_rows, timed),
            subagents=subagents(day_rows, timed),
            compaction_kinds=tallies(day_rows, usage_crud.COMPACTION),
            permissions=tallies(day_rows, TOOL_DECISION),
            mcp=tallies(day_rows, MCP, timed),
            skills=tallies(day_rows, SKILL),
            commands=tallies(day_rows, PROMPT, named_only=True),
            errors=errors(error_rows),
        )
