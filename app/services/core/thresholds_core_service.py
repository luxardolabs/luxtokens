"""Where a figure turns red, by settings.thresholds: a slow hook, a hook run past the slow-run
time, a tool or MCP server failing too often, and rate limits or errors from Claude many times a
day. Insights marks the rows, and Today and Insights say what is past a threshold: what, its
figures, when, and what to do about it. The hooks past a threshold are one alert, led by the
time they held the agents and ranked by it, each naming the repos that time was spent in.

An alert names at most NAMED hooks or tools, the rest as a count. Its `mark` is when each part of
its problem last happened, so a browser that snoozed it (static/js/snooze.js) shows it again on a
newer one, and on nothing else: a count that falls as old failures leave the range is no news. A
slow hook comes back when it gets slower, or on a later day it is slow again."""

import json
from collections.abc import Iterable, Mapping
from datetime import datetime

from app.core.config import settings
from app.models.enum_model import AlertTone, InsightRange
from app.schemas.insights_schema import (
    Alert,
    ErrorLine,
    HookLine,
    Tally,
    TodayChecks,
    ToolUse,
)
from app.services.core.history_core_service import day_start, today

# The HTTP status of a rate-limited request.
RATE_LIMITED = 429

# The Insights section each kind of alert is shown in (its anchor).
HOOKS_SECTION = "hooks"
TOOLS_SECTION = "tools"
MCP_SECTION = "mcp"
ERRORS_SECTION = "errors"


# The repos named per hook, the most time first.
REPOS_NAMED = 3
# The hooks one alert lists, and the failing tools that each get an alert: the most first.
NAMED = 10
# The hooks whose parts a mark holds one by one.
MARKED = 100


def _ms(at: datetime) -> int:
    return round(at.timestamp() * 1000)


def _mark(parts: Mapping[str, int | None]) -> str:
    """The alert's mark: a JSON object of each part's number, which grows only when that part of
    the problem happens again (a part whose time is unknown is left out)."""
    known = {part: at for part, at in parts.items() if at is not None}
    return json.dumps(known, sort_keys=True, separators=(",", ":"))


def _last(*times: datetime | None) -> datetime | None:
    return max((t for t in times if t is not None), default=None)


def _seconds(ms: float) -> str:
    return f"{ms / 1000:.1f} s"


def spent(ms: float) -> str:
    """A length of time as a reader weighs it: `13.0 h`, `42 min`, `8.3 s`."""
    if ms >= 3_600_000:
        return f"{ms / 3_600_000:.1f} h"
    if ms >= 60_000:
        return f"{ms / 60_000:.0f} min"
    return _seconds(ms)


def _times(n: int, what: str) -> str:
    return f"{n:,} {what}{'s' if n != 1 else ''}"


def hook_slow(hook: HookLine) -> bool:
    """A hook run at least hook_min_runs times whose slow run (p90) is past hook_p90_s."""
    limits = settings.thresholds
    return (
        hook.runs >= limits.hook_min_runs
        and hook.p90_ms is not None
        and hook.p90_ms > limits.hook_p90_s * 1000
    )


def hook_hot(hook: HookLine) -> bool:
    """A slow hook (hook_slow), or one with a run past hook_run_s."""
    return hook.slow_runs > 0 or hook_slow(hook)


def hooks_named(hooks: Iterable[HookLine]) -> list[HookLine]:
    """The hooks past a threshold that the hooks alert lists: the most time first, NAMED at
    most."""
    return sorted(filter(hook_hot, hooks), key=lambda h: (-h.total_ms, h.hook))[:NAMED]


def failure_hot(runs: int | None, failed: int | None) -> bool:
    """A tool failing more than tool_failure_percent of at least tool_min_runs runs."""
    limits = settings.thresholds
    if not runs or failed is None or runs < limits.tool_min_runs:
        return False
    return failed * 100 > limits.tool_failure_percent * runs


def tools_named(tools: Iterable[ToolUse], named: int = NAMED) -> list[ToolUse]:
    """The tools failing too often that get an alert each: the `named` with the most failures, in
    the order given."""
    hot = [t for t in tools if failure_hot(t.runs, t.failed)]
    kept = {t.tool for t in sorted(hot, key=lambda t: -(t.failed or 0))[:named]}
    return [t for t in hot if t.tool in kept]


def mcp_failure_percent(tries: Iterable[Tally]) -> float | None:
    """The share of MCP connection tries that failed; None with no try."""
    tried = list(tries)
    total = sum(t.count for t in tried)
    return None if not total else 100 * sum(t.failures for t in tried) / total


def mcp_hot(tries: Iterable[Tally]) -> bool:
    """MCP connections failing more than mcp_failure_percent of their tries."""
    share = mcp_failure_percent(tries)
    return share is not None and share > settings.thresholds.mcp_failure_percent


def _hook_item(h: HookLine) -> str:
    """One hook's line in the hooks alert: its time, how many hooks each event runs, its slow
    run, its stalls and the repos its time was spent in."""
    limits = settings.thresholds
    said = [f"{h.hook}: {spent(h.total_ms)} over {_times(h.runs, 'run')}"]
    if h.runs and h.scripts:
        said.append(f"{round(h.scripts / h.runs)} hooks each")
    if hook_slow(h) and h.p90_ms is not None:
        said.append(f"1 in 10 take {_seconds(h.p90_ms)} or more")
    if h.slow_runs:
        said.append(f"{h.slow_runs:,} over {limits.hook_run_s:g} s")
    named = h.repos[:REPOS_NAMED]
    if named:
        said.append("in " + ", ".join(f"{r.repo} {spent(r.total_ms)}" for r in named))
    return " · ".join(said)


def _repos_most(hot: list[HookLine]) -> list[str]:
    """The repos the hot hooks' time was spent in, the most first."""
    total: dict[str, float] = {}
    for h in hot:
        for r in h.repos:
            total[r.repo] = total.get(r.repo, 0.0) + r.total_ms
    return sorted(total, key=lambda repo: (-total[repo], repo))


def _hooks_mark(hot: list[HookLine], span: InsightRange) -> str:
    """The hooks alert's mark, over every hot hook, the ones it only counts too: each one's last
    stall, and where its slow run is too slow, that in whole seconds, so a slower one is news and a
    faster one is not, and the day (its midnight) of its last run that slow, so a hook that
    recovered and is slow again on a later day is news too, once a day at most. The seconds are
    `span`'s own: a month's say nothing of today's. Past MARKED hooks, the last stall of the rest
    is one part."""
    ranked = sorted(hot, key=lambda h: (-h.total_ms, h.hook))
    parts: dict[str, int | None] = {}
    for h in ranked[:MARKED]:
        if h.slow_runs:
            parts[f"{h.hook} stall"] = None if h.last_slow is None else _ms(h.last_slow)
        if hook_slow(h) and h.p90_ms is not None:
            parts[f"{h.hook} slow, {span.value}"] = int(h.p90_ms // 1000)
            if h.last_past_p90 is not None:
                parts[f"{h.hook} slow day"] = _ms(day_start(today(h.last_past_p90)))
    if (rest := _last(*(h.last_slow for h in ranked[MARKED:]))) is not None:
        parts["others stall"] = _ms(rest)
    return _mark(parts)


def _hooks_alert(hot: list[HookLine], span: InsightRange) -> Alert:
    """The hooks past a threshold as one alert: the time they held the agents, the repos it was
    spent in, and each hook ranked by its time (hooks_named; the rest counted). A run past
    hook_run_s holds the agent until it ends, so a stall says so in the advice."""
    limits = settings.thresholds
    ranked = hooks_named(hot)
    held = sum(h.total_ms for h in hot)
    repos = _repos_most(hot)[:REPOS_NAMED]
    detail = f"{spent(held)} of waiting" + (
        f", most in {', '.join(repos)}" if repos else ""
    )
    advice = (
        "Each event waits for its hooks one after another: in the repos named, drop the slow"
        " ones or narrow their matcher in .claude/settings.json."
    )
    if any(h.slow_runs for h in hot):
        advice += f" A run over {limits.hook_run_s:g} s hangs or waits on the network."
    top = ranked[0]
    items = [_hook_item(h) for h in ranked]
    if len(hot) > len(ranked):
        items.append(f"and {_times(len(hot) - len(ranked), 'more hook')}")
    return Alert(
        tone=AlertTone.LOOK,
        title="Hooks hold your agents",
        detail=detail,
        advice=advice,
        last=_last(*(h.last_slow if h.slow_runs else h.last_run for h in hot)),
        section=HOOKS_SECTION,
        line=f"hooks: {spent(held)} waiting, most {top.hook}"
        + (f" ({top.repos[0].repo})" if top.repos else ""),
        mark=_hooks_mark(hot, span),
        items=items,
    )


def _failed_mark(last: datetime | None) -> str:
    return _mark({"failed": None if last is None else _ms(last)})


def _tool_alert(tool: ToolUse) -> Alert:
    detail = f"{tool.failed} of {tool.runs} runs failed"
    return Alert(
        tone=AlertTone.FAILING,
        title=f"{tool.tool} fails often",
        detail=detail,
        advice=(
            "Often a command or a permission the agent keeps retrying: the runs and their"
            " failures are on Insights."
        ),
        last=tool.last_failed,
        section=TOOLS_SECTION,
        line=f"tool {tool.tool}: {detail}",
        mark=_failed_mark(tool.last_failed),
    )


def _more_tools_alert(rest: list[ToolUse]) -> Alert:
    """The failing tools past the ones with an alert each, counted."""
    detail = f"{len(rest):,} more"
    last = _last(*(t.last_failed for t in rest))
    return Alert(
        tone=AlertTone.FAILING,
        title="More tools fail often",
        detail=detail,
        advice="The tools with the most failures are named above.",
        last=last,
        section=TOOLS_SECTION,
        line=f"{detail} tools fail often",
        mark=_failed_mark(last),
    )


def _mcp_alert(tried: list[Tally]) -> Alert:
    failures = sum(t.failures for t in tried)
    total = sum(t.count for t in tried)
    detail = f"{failures} of {total} connections failed"
    last = _last(*(t.last_failed for t in tried))
    return Alert(
        tone=AlertTone.FAILING,
        title="MCP servers fail to connect",
        detail=detail,
        advice=(
            "Check that each MCP server in your settings is running and reachable: Insights"
            " shows which kind of connection fails."
        ),
        last=last,
        section=MCP_SECTION,
        line=f"MCP: {detail}",
        mark=_failed_mark(last),
    )


def _error_alerts(errors: list[ErrorLine], days: float) -> list[Alert]:
    """Rate limits apart from the other errors (they wait and retry, the others fail), each an
    alert only at rate_limits_per_day or errors_per_day over the `days` the span holds."""
    limits = settings.thresholds
    out = []
    limited = [e for e in errors if e.http_status == RATE_LIMITED]
    others = [e for e in errors if e.http_status != RATE_LIMITED]
    if (n := sum(e.count for e in limited)) >= limits.rate_limits_per_day * days:
        out.append(
            Alert(
                tone=AlertTone.LOOK,
                title="Rate limited",
                detail=_times(n, "time"),
                advice=(
                    "Claude Code waited and tried again by itself; this many mean the plan's"
                    " limit is close."
                ),
                last=(last := max(e.last for e in limited)),
                section=ERRORS_SECTION,
                line=f"rate limited {n} time{'s' if n != 1 else ''}",
                mark=_failed_mark(last),
            )
        )
    if (n := sum(e.count for e in others)) >= limits.errors_per_day * days:
        out.append(
            Alert(
                tone=AlertTone.FAILING,
                title="Errors from Claude",
                detail=_times(n, "error"),
                advice="Each error's message, and when it last happened, is on Insights.",
                last=(last := max(e.last for e in others)),
                section=ERRORS_SECTION,
                line=f"{n} other error{'s' if n != 1 else ''} from Claude",
                mark=_failed_mark(last),
            )
        )
    return out


def findings(
    hooks: Iterable[HookLine],
    tools: Iterable[ToolUse],
    mcp: Iterable[Tally],
    errors: Iterable[ErrorLine],
    days: float = 1.0,
    *,
    span: InsightRange = InsightRange.TODAY,
    named: int = NAMED,
) -> list[Alert]:
    """What is past a threshold: the slow or stalling hooks (one alert), each failing tool (the
    `named` that fail the most, the rest as one), failing MCP connections, and rate limits and
    the other errors reported, judged over the `days` that `span` holds."""
    hot = [h for h in hooks if hook_hot(h)]
    out = [_hooks_alert(hot, span)] if hot else []
    failing = [t for t in tools if failure_hot(t.runs, t.failed)]
    shown = tools_named(failing, named)
    out += [_tool_alert(t) for t in shown]
    if len(failing) > len(shown):
        kept = {t.tool for t in shown}
        out.append(_more_tools_alert([t for t in failing if t.tool not in kept]))
    tried = list(mcp)
    if mcp_hot(tried):
        out.append(_mcp_alert(tried))
    return out + _error_alerts(list(errors), days)


def today_findings(checks: TodayChecks, *, named: int = NAMED) -> list[Alert]:
    """What is past a threshold today: what Today's page lists and a display's INSIGHTS says."""
    return findings(checks.hooks, checks.tools, checks.mcp, checks.errors, named=named)
