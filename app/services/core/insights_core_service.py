"""The agents' insights over a range, from two places. From the raw events (kept 30 days), over the
range to the instant: each agent's context over time, the compactions, the errors, and the figures
per hook, tool, model, agent type and MCP transport. One read answers those (Q_TIMINGS): an item's
count, its failures, its times and when each last happened, so a figure, the threshold it is judged
by and its alert's mark are always about the same runs. From the events' daily rollup
(claude_event_daily, kept for good), in whole days: the permission decisions, kinds of compaction,
skills and slash commands of the web page.

Context is what one request sent the model: input + cache read + cache creation tokens. A chart
needs no more than a few hundred points an agent, so the store answers each agent's largest
context per window (the range over SERIES_POINTS); over a week or a month only the sessions'
main agents are read, subagents too over a day.
"""

import asyncio
from collections.abc import Awaitable, Collection
from datetime import date, datetime, timedelta
from typing import NamedTuple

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
from app.schemas.usage_schema import NONE_LABEL, Kept
from app.services.core.history_core_service import day_start, today
from app.services.core.kept_read_core_service import KeptReadCoreService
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
# A duration in ms past this (11.6 days) is not a sane one: it is left out of every figure.
MAX_MS = 10**9
SKILL = usage_crud.SKILL_USED
PROMPT = "user_prompt"
MCP = usage_crud.MCP_CONNECTION
# What is read by day.
DAILY_NAMES = (TOOL_DECISION, usage_crud.COMPACTION, SKILL, PROMPT)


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
    return usage_crud.hook_repo_sums(
        db,
        p.time("start"),
        p.time("stop"),
        p.time("days_from"),
        settings.default_timezone,
        max_ms=MAX_MS,
        p90_ms=p.integer("p90_ms"),
    )


def _timings_read(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.event_timings(
        db,
        p.time("start"),
        p.time("stop"),
        max_ms=MAX_MS,
        slow_ms=p.integer("slow_ms"),
        max_count=MAX_COUNT,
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


def _number_or_none(row: Row | None, key: str) -> float | None:
    value = None if row is None else row.get(key)
    return float(value) if isinstance(value, int | float) and value >= 0 else None


def _time_or_none(row: Row | None, key: str) -> datetime | None:
    value = None if row is None else row.get(key)
    return value if isinstance(value, datetime) else None


def timings(rows: list[Row]) -> Timings:
    """Q_TIMINGS' rows per (event, item), an absent item named NONE_LABEL as the daily figures
    name it."""
    out: Timings = {}
    for r in rows:
        name, item = r.get("name"), r.get("item")
        if isinstance(name, str):
            out[(name, item if isinstance(item, str) and item else NONE_LABEL)] = r
    return out


def _limits() -> dict[str, int]:
    """The run times, in ms, past which a run is counted: a stall
    (settings.thresholds.hook_run_s, event_timings) and a slow run (hook_p90_s, a hook's days)."""
    limits = settings.thresholds
    return {
        "slow_ms": round(limits.hook_run_s * 1000),
        "p90_ms": round(limits.hook_p90_s * 1000),
    }


def _of(timed: Timings, name: str) -> dict[str, Row]:
    """The figures of event `name`, per item."""
    return {item: row for (event, item), row in timed.items() if event == name}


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


def _grouped(rows: list[Row], name: str) -> dict[str, Row]:
    """The rows of event `name`, their figures added up per item (maxima the largest)."""
    out: dict[str, Row] = {}
    for r in rows:
        if r.get("name") != name:
            continue
        key = _item(r)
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


def hook_repos(rows: list[Row]) -> dict[str, list[RepoTime]]:
    """Per hook, the repos its time was spent in (Q_HOOK_REPOS' rows, their days together), the
    most first; a repo whose runs took no time is left out."""
    spent: dict[str, dict[str, float]] = {}
    for r in rows:
        ms = _figure(r, "duration_ms_sum")
        if ms > 0:
            repos = spent.setdefault(_item(r), {})
            repo = _text(r, "repo")
            repos[repo] = repos.get(repo, 0.0) + ms
    return {
        hook: sorted(
            (RepoTime(repo=repo, total_ms=ms) for repo, ms in repos.items()),
            key=lambda t: (-t.total_ms, t.repo),
        )
        for hook, repos in spent.items()
    }


def hook_slow_days(rows: list[Row]) -> dict[str, datetime]:
    """Per hook, the midnight of the last day (Q_HOOK_REPOS' rows, their repos together) 1 in 10
    or more of whose timed runs took over the slow p90 threshold: a day of a few slow runs among
    many is none."""
    days: dict[tuple[str, datetime], tuple[int, int]] = {}
    for r in rows:
        day = _time_or_none(r, "_time")
        if day is not None:
            n, past = days.get((_item(r), day), (0, 0))
            days[(_item(r), day)] = n + _count(r, "n"), past + _count(r, "past")
    out: dict[str, datetime] = {}
    for (hook, day), (n, past) in days.items():
        if past and 10 * past >= n:
            out[hook] = max(day, out.get(hook, day))
    return out


def hooks(timed: Timings, repo_rows: list[Row]) -> list[HookLine]:
    """Each hook event's figures, with the repos its time was spent in and its last slow day
    (`repo_rows`, Q_HOOK_REPOS'), the most time first."""
    repos, slow_days = hook_repos(repo_rows), hook_slow_days(repo_rows)
    lines = [
        HookLine(
            hook=hook,
            runs=_count(r, "n"),
            scripts=_count(r, "hooks_run"),
            total_ms=_figure(r, "duration_ms_sum"),
            p50_ms=_number_or_none(r, "p50"),
            p90_ms=_number_or_none(r, "p90"),
            slowest_ms=_figure(r, "duration_ms_max") or None,
            slow_runs=_count(r, "slow"),
            last_run=_time_or_none(r, "last"),
            last_slow=_time_or_none(r, "last_slow"),
            slow_day=slow_days.get(hook),
            blocked=_count(r, "blocked"),
            errors=_count(r, "failures"),
            repos=repos.get(hook, []),
        )
        for hook, r in _of(timed, HOOK_DONE).items()
    ]
    return sorted(lines, key=lambda h: -h.total_ms)


def tools(timed: Timings) -> list[ToolUse]:
    lines = [
        ToolUse(
            tool=tool,
            runs=_count(r, "n"),
            failed=_count(r, "failures"),
            total_ms=_figure(r, "duration_ms_sum"),
            p50_ms=_number_or_none(r, "p50"),
            p90_ms=_number_or_none(r, "p90"),
            slowest_ms=_figure(r, "duration_ms_max") or None,
            last_failed=_time_or_none(r, "last_failed"),
        )
        for tool, r in _of(timed, TOOL_RESULT).items()
    ]
    return sorted(lines, key=lambda t: -t.total_ms)


def latency(timed: Timings) -> list[ModelLatency]:
    lines = [
        ModelLatency(
            model=model,
            requests=_count(r, "n"),
            ttft_p50_ms=_number_or_none(r, "first_p50"),
            ttft_p90_ms=_number_or_none(r, "first_p90"),
            took_p50_ms=_number_or_none(r, "p50"),
            took_p90_ms=_number_or_none(r, "p90"),
        )
        for model, r in _of(timed, usage_crud.API_REQUEST).items()
    ]
    return sorted(lines, key=lambda m: -m.requests)


def subagents(timed: Timings) -> list[SubagentUse]:
    lines = [
        SubagentUse(
            agent_type=kind,
            runs=_count(r, "n"),
            avg_tokens=_number_or_none(r, "tokens_mean"),
            p50_ms=_number_or_none(r, "p50"),
            p90_ms=_number_or_none(r, "p90"),
        )
        for kind, r in _of(timed, SUBAGENT_DONE).items()
    ]
    return sorted(lines, key=lambda s: -s.runs)


def _tallied(items: dict[str, Row]) -> list[Tally]:
    lines = [
        Tally(
            item=item,
            count=_count(r, "n"),
            failures=_count(r, "failures"),
            last_failed=_time_or_none(r, "last_failed"),
        )
        for item, r in items.items()
    ]
    return sorted(lines, key=lambda t: (-t.count, t.item))


def counted(timed: Timings, name: str) -> list[Tally]:
    """How often each item of event `name` happened and failed in the range, and when it last
    failed, the most first."""
    return _tallied(_of(timed, name))


def tallies(rows: list[Row], name: str, *, named_only: bool = False) -> list[Tally]:
    """How often each item of event `name` happened and failed by day (`rows`, the rollup's), the
    most first. With `named_only`, events with no item (a plain prompt, not a slash command) are
    left out."""
    found = _grouped(rows, name)
    if named_only:
        found.pop(NONE_LABEL, None)
    return _tallied(found)


def _http_status(value: object) -> int | None:
    """An HTTP status as Claude Code reported it (a number, or its digits, 0 to 9 alone); None
    otherwise."""
    text = str(value) if isinstance(value, int | str) else ""
    return int(text) if len(text) == 3 and text.isascii() and text.isdigit() else None


def errors(rows: list[Row]) -> list[ErrorLine]:
    """The errors Claude Code reported, the most first; an email address in a message masked, and
    the errors that then say the same, one."""
    kinds = {k.value for k in ErrorKind}
    said: dict[tuple[ErrorKind, int | None, str], tuple[int, datetime]] = {}
    for r in rows:
        name, last = r.get("name"), r.get("_time")
        if name not in kinds or not isinstance(last, datetime):
            continue
        message = r.get("message")
        key = (
            ErrorKind(str(name)),
            _http_status(r.get("status")),
            masked(message) if isinstance(message, str) else "",
        )
        count, latest = said.get(key, (0, last))
        said[key] = count + _count(r, "n"), max(latest, last)
    out = [
        ErrorLine(kind=kind, http_status=status, message=text, count=n, last=last)
        for (kind, status, text), (n, last) in said.items()
    ]
    return sorted(out, key=lambda e: (-e.count, e.kind.value, e.message))


def tool_times(
    checks: TodayChecks | None, tool: str
) -> tuple[float | None, float | None]:
    """A tool's typical (p50) and slow (p90) run today, in ms; None where unread."""
    row = None if checks is None else checks.timed.get((TOOL_RESULT, tool))
    return _number_or_none(row, "p50"), _number_or_none(row, "p90")


# Today's checks are read at most this often, however many pages refresh.
TODAY_TTL = timedelta(minutes=1)
_today_checks: KeptReadCoreService[date, TodayChecks] = KeptReadCoreService(TODAY_TTL)
# The context chart's one read, of every session: as often as the board is read.
LIVE_TTL = timedelta(seconds=15)
_live_rows: KeptReadCoreService[str, list[AgentSeries]] = KeptReadCoreService(LIVE_TTL)
# A range's figures from the raw events are read at most this often: over 30 days the read takes
# seconds. Today's are read as often as Today's own checks, so the page an alert links to counts
# what the alert counted.
TIMINGS_TTL = timedelta(minutes=5)


class _Measured(NamedTuple):
    """What one read of a range's raw events found, and its instant: counts, times and marks
    are held together, so none is about runs another has not seen."""

    read_at: datetime
    timed: Timings
    hooks: list[HookLine]


_measured_held: dict[InsightRange, _Measured] = {}


async def _measured(span: InsightRange, start: datetime, now: datetime) -> _Measured:
    """The raw events' figures over `span` ending at `now`, held per range (TIMINGS_TTL; today's
    TODAY_TTL, and never past its own midnight)."""
    held = _measured_held.get(span)
    is_today = span is InsightRange.TODAY
    if (
        held is not None
        and timedelta(0)
        <= now - held.read_at
        < (TODAY_TTL if is_today else TIMINGS_TTL)
        and (not is_today or today(held.read_at) == today(now))
    ):
        return held
    bounds = {"start": start, "stop": now, **_limits()}
    timed = timings(await store.query(Q_TIMINGS, bounds))
    repo_rows = await store.query(
        Q_HOOK_REPOS, {**bounds, "days_from": day_start(today(start))}
    )
    # Off the event loop: a row per hook, repo and day of the range.
    found = _Measured(now, timed, await asyncio.to_thread(hooks, timed, repo_rows))
    _measured_held[span] = found
    return found


def checks_kept(checks: TodayChecks, now: datetime) -> bool:
    """Whether today's checks are an earlier read's, past their time because the read due since
    failed or has not answered."""
    return abs(now - checks.read_at) >= TODAY_TTL


class InsightsCoreService:
    @staticmethod
    def forget() -> None:
        """Drop what is held between reads (today's checks, the context chart's series, each
        range's raw figures): the next read reads the store."""
        _today_checks.forget()
        _live_rows.forget()
        _measured_held.clear()

    @staticmethod
    async def stop_reads() -> None:
        """Stop the shared reads still running (app shutdown, before the store's engine
        closes)."""
        await _today_checks.stop()
        await _live_rows.stop()

    @staticmethod
    async def today(now: datetime) -> TodayChecks | None:
        """Today's (the display zone's day) checks, one read shared by every caller at most every
        TODAY_TTL. While the store cannot be read, the day's last good ones (`checks_kept` tells
        them by their `read_at`); None when there are none."""
        bounds = {"start": day_start(today(now)), "stop": now, **_limits()}

        async def read() -> TodayChecks:
            timed = timings(await store.query(TODAY_TIMINGS, bounds))
            error_rows = await store.query(TODAY_ERRORS, bounds)
            repo_rows = await store.query(
                TODAY_HOOK_REPOS, {**bounds, "days_from": bounds["start"]}
            )
            return TodayChecks(
                read_at=now,
                hooks=hooks(timed, repo_rows),
                tools=tools(timed),
                timed=timed,
                mcp=counted(timed, MCP),
                errors=errors(error_rows),
            )

        kept = await _today_checks.get(today(now), now, read)
        return None if kept is None else kept.value

    @staticmethod
    async def live_context(
        sessions: Collection[str], now: datetime
    ) -> Kept[list[AgentSeries]] | None:
        """Each agent of `sessions` (Today's active ones), its largest context per minute over
        the last LIVE_SPAN, and when that was read: one read of every session, shared by every
        caller at most every LIVE_TTL. While the store cannot be read, what is left in the span of
        the last good one; None when there is none (Today then says so in the chart's place, and
        the rest of the panel stands)."""
        if not sessions:
            return Kept(now, [])

        async def read() -> list[AgentSeries]:
            return series(
                await store.query(
                    TODAY_CONTEXT_SERIES,
                    {
                        "start": now - LIVE_SPAN,
                        "stop": now,
                        "every_s": int(LIVE_EVERY.total_seconds()),
                        "mains_only": 0,
                    },
                )
            )

        kept = await _live_rows.get("live", now, read)
        if kept is None or now - kept.read_at >= LIVE_SPAN:
            return None
        # A point carries its minute's start, so the span's first may be up to one before it.
        since = now - LIVE_SPAN - LIVE_EVERY
        found = [
            a.model_copy(update={"points": points})
            for a in kept.value
            if a.session_id in sessions
            and (points := [p for p in a.points if p.at >= since])
        ]
        return Kept(kept.read_at, found)

    @staticmethod
    async def live_series(
        sessions: Collection[str], now: datetime
    ) -> list[AgentSeries] | None:
        """`live_context`'s series alone."""
        live = await InsightsCoreService.live_context(sessions, now)
        return None if live is None else live.value

    @staticmethod
    async def figures(span: InsightRange, now: datetime) -> InsightFigures:
        """The `span` ending at `now`, its tables only (no context series, no compaction list),
        all from its raw events: a display's read. InsightsUnavailableError when the store cannot
        be read."""
        start = range_start(span, now)
        try:
            found = await _measured(span, start, now)
            error_rows = await store.query(Q_ERRORS, {"start": start, "stop": now})
        except STORE_ERRORS as e:
            raise InsightsUnavailableError(type(e).__name__) from e
        timed = found.timed
        return InsightFigures(
            hooks=found.hooks,
            tools=tools(timed),
            subagents=subagents(timed),
            skills=counted(timed, SKILL),
            compaction_kinds=counted(timed, usage_crud.COMPACTION),
            mcp=counted(timed, MCP),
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
            found = await _measured(span, start, now)
            error_rows = await store.query(Q_ERRORS, bounds)
            day_rows = await store.query(
                Q_EVENT_DAYS, {"start": days_from, "stop": now}
            )
        except STORE_ERRORS as e:
            raise InsightsUnavailableError(type(e).__name__) from e
        timed = found.timed
        return Insights(
            range=span,
            start=start,
            stop=now,
            days_from=days_from,
            series=series(context_rows),
            compactions=compactions(compaction_rows),
            compactions_in_all=max(
                (_count(r, "of") for r in compaction_rows), default=0
            ),
            hooks=found.hooks,
            tools=tools(timed),
            latency=latency(timed),
            subagents=subagents(timed),
            compaction_kinds=tallies(day_rows, usage_crud.COMPACTION),
            permissions=tallies(day_rows, TOOL_DECISION),
            mcp=counted(timed, MCP),
            skills=tallies(day_rows, SKILL),
            commands=tallies(day_rows, PROMPT, named_only=True),
            errors=errors(error_rows),
        )
