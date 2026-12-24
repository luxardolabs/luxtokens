"""Where a figure turns red, by settings.thresholds: a slow hook, a hook run past the slow-run
time, a tool or MCP server failing too often, and rate limits or errors from Claude many times a
day. Insights marks the rows, and Today and Insights say what is past a threshold: what, its
figures, when, and what to do about it. The hooks past a threshold are one alert, led by the
time they held the agents and ranked by it, each naming the repos that time was spent in."""

from collections.abc import Iterable
from datetime import datetime

from app.core.config import settings
from app.models.enum_model import AlertTone
from app.schemas.insights_schema import Alert, ErrorLine, HookLine, Tally

# The HTTP status of a rate-limited request.
RATE_LIMITED = 429

# The Insights section each kind of alert is shown in (its anchor).
HOOKS_SECTION = "hooks"
TOOLS_SECTION = "tools"
MCP_SECTION = "mcp"
ERRORS_SECTION = "errors"


# The repos named per hook, the most time first.
REPOS_NAMED = 3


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


def failure_hot(runs: int | None, failed: int | None) -> bool:
    """A tool failing more than tool_failure_percent of at least tool_min_runs runs."""
    limits = settings.thresholds
    if not runs or failed is None or runs < limits.tool_min_runs:
        return False
    return failed * 100 > limits.tool_failure_percent * runs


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


def _hooks_alert(hot: list[HookLine]) -> Alert:
    """The hooks past a threshold as one alert: the time they held the agents, the repos it was
    spent in, and each hook ranked by its time. A run past hook_run_s holds the agent until it
    ends, so a stall says so in the advice."""
    limits = settings.thresholds
    ranked = sorted(hot, key=lambda h: (-h.total_ms, h.hook))
    held = sum(h.total_ms for h in ranked)
    repos = _repos_most(ranked)[:REPOS_NAMED]
    detail = f"{spent(held)} of waiting" + (
        f", most in {', '.join(repos)}" if repos else ""
    )
    advice = (
        "Each event waits for its hooks one after another: in the repos named, drop the slow"
        " ones or narrow their matcher in .claude/settings.json."
    )
    if any(h.slow_runs for h in ranked):
        advice += f" A run over {limits.hook_run_s:g} s hangs or waits on the network."
    lasts = [h.last_slow if h.slow_runs else h.last_run for h in ranked]
    known = [t for t in lasts if t is not None]
    top = ranked[0]
    return Alert(
        tone=AlertTone.LOOK,
        title="Hooks hold your agents",
        detail=detail,
        advice=advice,
        last=max(known) if known else None,
        section=HOOKS_SECTION,
        line=f"hooks: {spent(held)} waiting, most {top.hook}"
        + (f" ({top.repos[0].repo})" if top.repos else ""),
        # A stall more, or a slow run slower, in any hook: the runs counted alone bring nothing
        # back.
        mark="|".join(
            f"{h.hook}={h.slow_runs}:{_seconds(h.p90_ms) if h.p90_ms is not None else ''}"
            for h in sorted(ranked, key=lambda h: h.hook)
        ),
        items=[_hook_item(h) for h in ranked],
    )


def _tool_alert(name: str, runs: int, failed: int, last: datetime | None) -> Alert:
    detail = f"{failed} of {runs} runs failed"
    return Alert(
        tone=AlertTone.FAILING,
        title=f"{name} fails often",
        detail=detail,
        advice=(
            "Often a command or a permission the agent keeps retrying: the runs and their"
            " failures are on Insights."
        ),
        last=last,
        section=TOOLS_SECTION,
        line=f"tool {name}: {detail}",
        mark=str(failed),
    )


def _mcp_alert(tried: list[Tally]) -> Alert:
    failures = sum(t.failures for t in tried)
    total = sum(t.count for t in tried)
    detail = f"{failures} of {total} connections failed"
    return Alert(
        tone=AlertTone.FAILING,
        title="MCP servers fail to connect",
        detail=detail,
        advice=(
            "Check that each MCP server in your settings is running and reachable: Insights"
            " shows which kind of connection fails."
        ),
        last=None,
        section=MCP_SECTION,
        line=f"MCP: {detail}",
        mark=str(failures),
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
                last=max(e.last for e in limited),
                section=ERRORS_SECTION,
                line=f"rate limited {n} time{'s' if n != 1 else ''}",
                mark=str(n),
            )
        )
    if (n := sum(e.count for e in others)) >= limits.errors_per_day * days:
        out.append(
            Alert(
                tone=AlertTone.FAILING,
                title="Errors from Claude",
                detail=_times(n, "error"),
                advice="Each error's message, and when it last happened, is on Insights.",
                last=max(e.last for e in others),
                section=ERRORS_SECTION,
                line=f"{n} other error{'s' if n != 1 else ''} from Claude",
                mark=str(n),
            )
        )
    return out


def findings(
    hooks: Iterable[HookLine],
    tools: Iterable[tuple[str, int | None, int | None, datetime | None]],
    mcp: Iterable[Tally],
    errors: Iterable[ErrorLine],
    days: float = 1.0,
) -> list[Alert]:
    """What is past a threshold: the slow or stalling hooks (one alert), each failing tool,
    failing MCP connections, and rate limits and the other errors reported, judged over the
    `days` the span holds. `tools`: each tool's name, runs, failed runs and last run."""
    hot = [h for h in hooks if hook_hot(h)]
    out = [_hooks_alert(hot)] if hot else []
    out += [
        _tool_alert(name, runs, failed, last)
        for name, runs, failed, last in tools
        if runs and failed is not None and failure_hot(runs, failed)
    ]
    tried = list(mcp)
    if mcp_hot(tried):
        out.append(_mcp_alert(tried))
    return out + _error_alerts(list(errors), days)


def alerts(
    hooks: Iterable[HookLine],
    tools: Iterable[tuple[str, int | None, int | None, datetime | None]],
    mcp: Iterable[Tally],
    errors: Iterable[ErrorLine],
    days: float = 1.0,
) -> list[str]:
    """Each finding in one line: the display's form."""
    return [a.line for a in findings(hooks, tools, mcp, errors, days)]
