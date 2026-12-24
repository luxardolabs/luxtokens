"""The Insights page and its reads: each agent's context over time (its largest per window; a
session's main agent and its subagents, or the main agents alone), the compactions, the events'
daily figures per hook, tool, model, agent type, permission decision, MCP transport, skill and
slash command, and the context chart's geometry."""

from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.otlp_types import AttributeValue
from app.crud import usage_crud
from app.models.enum_model import InsightRange
from app.models.telemetry_model import ClaudeEvent
from app.schemas.insights_schema import AgentSeries, CompactionRow, ContextPoint
from app.services.core import insights_core_service as insights
from app.services.views.context_chart_view_service import (
    WARN_TOKENS,
    ContextChartViewService,
)
from tests.conftest import FakeReader
from tests.store_rows import cost, event, insert

NOW = datetime.now(UTC).replace(microsecond=0)
MAIN = "repl_main_thread"
OPUS = "claude-opus-5-5"
HAIKU = "claude-haiku-5-5"
HOST10 = "host10.example.net"
# A line breaks past this much time between two points.
GAP = timedelta(minutes=40)


def _t(minutes_ago: float) -> datetime:
    return NOW - timedelta(minutes=minutes_ago)


def _in_minute(minutes_ago: int, second: int) -> float:
    """How many minutes ago `second` past the start of the clock minute `minutes_ago` back is:
    two such instants of one minute share its window."""
    start = NOW.replace(second=0) - timedelta(minutes=minutes_ago)
    return (NOW - start - timedelta(seconds=second)).total_seconds() / 60


def _ev(name: str, minutes_ago: float, **attrs: AttributeValue) -> ClaudeEvent:
    """An event of s1; its `model` column carries its model attribute, as the intake stores it."""
    row = event(
        name, _t(minutes_ago), attrs, session="s1", host=HOST10, repo="luxtokens"
    )
    model = attrs.get("model")
    row.model = model if isinstance(model, str) else None
    return row


def _req(
    minutes_ago: float, sid: str, source: str, ctx: int, **extra: AttributeValue
) -> ClaudeEvent:
    """An agent's request that sent `ctx` tokens (input + cache read + cache creation)."""
    attrs: dict[str, AttributeValue] = {
        "query_source": source,
        "model": OPUS,
        "input_tokens": 2,
        "cache_read_tokens": ctx - 12,
        "cache_creation_tokens": 10,
        **extra,
    }
    return event(
        "api_request",
        _t(minutes_ago),
        attrs,
        session=sid,
        host=HOST10,
        repo="luxtokens",
    )


async def _seed(db: AsyncSession) -> None:
    await insert(
        db,
        # s1's main agent: two requests in one 8-minute window (the larger is kept), then a
        # compaction, then a smaller context.
        _req(121, "s1", MAIN, 300_000),
        _req(120, "s1", MAIN, 365_000),
        _ev(
            "compaction",
            100,
            trigger="auto",
            success="true",
            pre_tokens=365_000,
            post_tokens="43000",
        ),
        _req(90, "s1", MAIN, 50_000),
        # A subagent of s1, named.
        _req(
            110,
            "s1",
            "agent:builtin:Explore",
            40_000,
            agent_id="a1",
            **{"agent.name": "Explore"},
        ),
        # Not an agent's request (a session title), and a dirty count: neither is read.
        _req(105, "s1", "generate_session_title", 900_000),
        _req(104, "s1", MAIN, 10, input_tokens=-5),
        # Older than a day: outside the 24-hour range.
        _req(60 * 25, "s1", MAIN, 700_000),
        # The day's figures.
        _ev(
            "hook_execution_complete",
            30,
            hook_name="PreToolUse",
            total_duration_ms=400,
            num_hooks=3,
            num_blocking=1,
        ),
        _ev(
            "hook_execution_complete",
            29,
            hook_name="PreToolUse",
            total_duration_ms=200,
            num_hooks=3,
        ),
        _ev("tool_result", 28, tool_name="Bash", success="true", duration_ms=1000),
        _ev("tool_result", 27, tool_name="Bash", success="false", duration_ms=3000),
        _ev("tool_decision", 26, decision="accept", source="config"),
        _ev("tool_decision", 25, decision="reject", source="hook"),
        _ev(
            "subagent_completed",
            24,
            agent_type="Explore",
            total_tokens=180_000,
            duration_ms=60_000,
        ),
        _ev("mcp_server_connection", 23, transport_type="stdio", status="failed"),
        _ev("skill_activated", 22, **{"skill.name": "release"}),
        _ev("user_prompt", 21, command_name="/wrap-up"),
        _ev("user_prompt", 20),  # a plain prompt: not a slash command
        _ev("api_request", 19, model=HAIKU, ttft_ms=500, duration_ms=2000),
        _ev("api_request", 18, model=HAIKU, ttft_ms=900, duration_ms=4000),
    )


async def test_each_agent_s_largest_context_per_window(db: AsyncSession) -> None:
    await _seed(db)
    rows = await insights.Q_CONTEXT_SERIES.run(
        db,
        insights.Params(
            {
                "start": NOW - timedelta(days=1),
                "stop": NOW,
                "every_s": 8 * 60,
                "mains_only": 0,
            }
        ),
    )
    found = {
        (a.label, a.main): [p.tokens for p in a.points] for a in insights.series(rows)
    }
    main = found[("main", True)]
    # 300k and 365k may share a window or not; the largest of each window, then 50k.
    assert main[-1] == 50_000 and 365_000 in main and max(main) == 365_000
    assert found[("Explore", False)] == [40_000]
    assert (
        len(found) == 2
    )  # the title request and the dirty count are not agents' points
    mains = insights.series(
        await insights.Q_CONTEXT_SERIES.run(
            db,
            insights.Params(
                {
                    "start": NOW - timedelta(days=1),
                    "stop": NOW,
                    "every_s": 8 * 60,
                    "mains_only": 1,
                }
            ),
        )
    )
    assert [a.label for a in mains] == ["main"]


async def test_the_compactions_newest_first_with_before_and_after(
    db: AsyncSession,
) -> None:
    await _seed(db)
    rows = await usage_crud.compactions(
        db, NOW - timedelta(days=1), NOW, 10, max_count=insights.MAX_COUNT
    )
    [c] = insights.compactions(rows)
    assert (c.trigger, c.succeeded, c.before, c.after, c.host) == (
        "auto",
        True,
        365_000,
        43_000,
        HOST10,
    )


async def test_the_daily_figures_per_hook_tool_model_and_kind(db: AsyncSession) -> None:
    await _seed(db)
    found = await insights.InsightsCoreService.read(InsightRange.DAY, NOW)
    [hook] = found.hooks
    assert (hook.hook, hook.runs, hook.scripts, hook.total_ms, hook.blocked) == (
        "PreToolUse",
        2,
        6,
        600.0,
        1,
    )
    # Typical and slow runs from the raw events (continuous percentiles of 200 and 400 ms).
    assert (hook.p50_ms, hook.p90_ms, hook.slowest_ms, hook.slow_runs) == (
        300.0,
        380.0,
        400.0,
        0,
    )
    [bash] = found.tools
    assert (bash.tool, bash.runs, bash.failed, bash.total_ms, bash.slowest_ms) == (
        "Bash",
        2,
        1,
        4000.0,
        3000.0,
    )
    assert (bash.p50_ms, bash.p90_ms) == (2000.0, 2800.0)
    haiku = next(m for m in found.latency if m.model == HAIKU)
    assert (
        haiku.requests,
        haiku.ttft_p50_ms,
        haiku.ttft_p90_ms,
        haiku.took_p50_ms,
        haiku.took_p90_ms,
    ) == (
        2,
        700.0,
        860.0,
        3000.0,
        3800.0,
    )
    [explore] = found.subagents
    assert (explore.agent_type, explore.runs, explore.avg_tokens) == (
        "Explore",
        1,
        180_000.0,
    )
    assert (explore.p50_ms, explore.p90_ms) == (60_000.0, 60_000.0)
    assert found.errors == []
    assert [(t.item, t.count) for t in found.permissions] == [
        ("accept:config", 1),
        ("reject:hook", 1),
    ]
    assert [(t.item, t.count, t.failures) for t in found.mcp] == [("stdio", 1, 1)]
    assert [(t.item, t.count) for t in found.skills] == [("release", 1)]
    # A plain prompt is not a slash command.
    assert [(t.item, t.count) for t in found.commands] == [("/wrap-up", 1)]
    assert [(t.item, t.count) for t in found.compaction_kinds] == [("auto", 1)]
    assert [c.after for c in found.compactions] == [43_000]


def _series(*points: tuple[float, int], main: bool = True) -> AgentSeries:
    return AgentSeries(
        session_id="abcd1234",
        host=HOST10,
        repo="luxtokens",
        main=main,
        label="main" if main else "Explore",
        model=OPUS,
        points=[ContextPoint(at=_t(m), tokens=n) for m, n in points],
    )


def test_the_chart_scales_to_a_round_top_and_marks_compactions() -> None:
    start, stop = _t(60), NOW
    compaction = CompactionRow(
        at=_t(30),
        session_id="abcd1234",
        host=HOST10,
        repo="luxtokens",
        trigger="auto",
        succeeded=True,
        before=365_000,
        after=43_000,
    )
    outside = compaction.model_copy(update={"at": _t(90)})
    chart = ContextChartViewService.chart(
        [_series((60, 100_000), (30, 365_000), (0, 43_000))],
        [compaction, outside],
        start,
        stop,
        720.0,
        160.0,
        GAP,
    )
    # 365k scales to a 500k top; its middle gridline marks 250k; no warning line under 850k.
    assert [g.value for g in chart.grid] == [250_000, 500_000]
    assert chart.warn is None and chart.peak == 365_000
    [line] = chart.lines
    assert line.path == "M0.0,127.4 L360.0,43.7 L720.0,145.4"
    assert (line.peak, line.main) == (365_000, True)
    # One mark: the compaction inside the span, where it left the context.
    assert [(m.x, m.y, m.after) for m in chart.marks] == [(360.0, 145.4, 43_000)]


def test_a_quiet_span_keeps_a_100k_scale_and_a_high_one_shows_the_warning() -> None:
    quiet = ContextChartViewService.chart(
        [_series((10, 2_000))], [], _t(60), NOW, 720.0, 160.0, GAP
    )
    assert quiet.grid[-1].value == 100_000
    # A lone point is a short level stroke, so it shows.
    assert quiet.lines[0].path == "M599.0,155.8 L601.0,155.8"
    high = ContextChartViewService.chart(
        [_series((10, 900_000)), _series((5, 20_000), main=False)],
        [],
        _t(60),
        NOW,
        720.0,
        160.0,
        GAP,
    )
    assert high.grid[-1].value == 1_000_000
    assert high.warn is not None and high.warn.value == WARN_TOKENS
    assert [line.main for line in high.lines] == [True, False]


def test_a_line_breaks_where_its_agent_was_idle_past_the_gap() -> None:
    chart = ContextChartViewService.chart(
        [_series((60, 100_000), (45, 120_000), (0, 300_000))],
        [],
        _t(60),
        NOW,
        720.0,
        160.0,
        GAP,
    )
    # 15 minutes between the first two (one run), 45 to the last, past the 40-minute gap: no
    # straight line drawn across the hour nobody worked; the last point stands alone.
    assert chart.lines[0].path == "M0.0,127.4 L180.0,121.1 M719.0,64.2 L721.0,64.2"


def test_no_agent_draws_no_line() -> None:
    chart = ContextChartViewService.chart([], [], _t(60), NOW, 720.0, 160.0, GAP)
    assert chart.lines == [] and chart.peak == 0


async def test_the_page_shows_the_chart_compactions_and_tables(
    db: AsyncSession, admin_client: httpx.AsyncClient
) -> None:
    await _seed(db)
    r = await admin_client.get("/insights")
    assert r.status_code == 200
    html = r.text
    assert (
        '<a class="nav-link on" href="/insights" aria-current="page">Insights</a>'
        in html
    )
    assert '<a class="on" href="/insights" aria-current="true">24 hours</a>' in html
    assert 'class="agent m-1"' in html and 'class="agent m-1 sub"' in html
    assert "compaction (automatic): 365k → 43.0k" in html
    # Permission decisions and MCP connections in words, never Claude Code's codes.
    assert ">allowed by your settings<" in html and "accept:config" not in html
    assert ">local program<" in html and ">stdio<" not in html
    assert ">PreToolUse<" in html and ">Bash<" in html and ">/wrap-up<" in html
    week = await admin_client.get("/insights", params={"range": "7d"})
    assert week.status_code == 200
    # Over a week, the main agents alone.
    assert 'class="agent m-1 sub"' not in week.text
    assert "each session&#39;s main agent" in week.text


async def test_an_unknown_range_is_refused(admin_client: httpx.AsyncClient) -> None:
    r = await admin_client.get("/insights", params={"range": "1y"})
    assert r.status_code == 422


async def test_the_page_needs_a_sign_in(db: AsyncSession) -> None:
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", follow_redirects=False
    ) as client:
        r = await client.get("/insights")
    assert r.status_code in (302, 303, 307)
    assert "/login" in r.headers["location"]


async def test_today_s_live_series_are_the_active_sessions_agents_by_the_minute(
    db: AsyncSession,
) -> None:
    await insert(
        db,
        _req(50, "s1", MAIN, 100_000),
        # Two requests inside one clock minute: its point is the larger.
        _req(_in_minute(20, 10), "s1", MAIN, 200_000),
        _req(_in_minute(20, 40), "s1", MAIN, 250_000),
        _req(30, "s1", "agent:builtin:Explore", 40_000, agent_id="a1"),
        _req(10, "s2", MAIN, 90_000),  # not an active session
        _req(70, "s1", MAIN, 700_000),  # before the hour
    )
    live = await insights.InsightsCoreService.live_series({"s1"}, NOW)
    assert live is not None
    assert [(a.label, [p.tokens for p in a.points]) for a in live] == [
        ("main", [100_000, 250_000]),
        ("Explore", [40_000]),
    ]
    assert await insights.InsightsCoreService.live_series(set(), NOW) == []


async def test_today_draws_the_active_agents_context_strip(
    db: AsyncSession, hosts: FakeReader, admin_client: httpx.AsyncClient
) -> None:
    # The panel reads at the clock's now, not this module's NOW (the suite may run minutes after
    # the module loads): the session is active by the time it runs.
    now = datetime.now(UTC)
    ago = (now - NOW).total_seconds() / 60
    await insert(
        db,
        cost(
            now - timedelta(minutes=1),
            2.0,
            session="s1",
            host=HOST10,
            repo="luxtokens",
            model=OPUS,
        ),
        _req(ago + 30, "s1", MAIN, 300_000),
        _req(ago + 1, "s1", MAIN, 320_000),
    )
    html = (await admin_client.get("/panel")).text
    assert '<figure class="context-chart compact">' in html
    assert "host10 · luxtokens · main · peak 320k" in html


async def test_today_with_no_active_session_draws_no_strip(
    db: AsyncSession, hosts: FakeReader, admin_client: httpx.AsyncClient
) -> None:
    html = (await admin_client.get("/panel")).text
    assert "context-chart" not in html
