"""Insights: the span an alert is judged over, a snoozed slow hook that recovers and returns, what
the tables and the chart leave out, counts and times held together, a value counted by every
figure or by none, and every figure against one computed here from the stored events, over DST
changes too. Each case has its control."""

import asyncio
import random
import re
import time
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.otlp_types import AttributeValue
from app.crud import usage_crud
from app.crud.usage_crud import Row
from app.models.enum_model import InsightRange
from app.models.telemetry_model import ClaudeEvent
from app.schemas.insights_schema import Alert, Insights
from app.services.core import insights_core_service as insights
from app.services.core import thresholds_core_service as thresholds
from app.services.core.history_core_service import day_start, today
from app.services.core.usage_store_core_service import StoreRead
from app.services.views import insights_view_service as page_view
from tests.conftest import signed_in_client, store_down
from tests.store_rows import event, insert
from tests.test_adversarial_web_routers_admin_router_panel import (
    Value,
    _export,
    _kv,
    _nanos,
)
from tests.test_alert_snooze import still_snoozed

DAY = today(datetime.now(UTC)) - timedelta(days=2)
MIDNIGHT = day_start(DAY)
NOON = MIDNIGHT + timedelta(hours=12)
YESTERDAY_1AM = day_start(DAY - timedelta(days=1)) + timedelta(hours=1)
CHICAGO = ZoneInfo("America/Chicago")
read = insights.InsightsCoreService.read


def _ev(
    name: str, at: datetime, session: str = "s1", **attrs: AttributeValue
) -> ClaudeEvent:
    return event(name, at, attrs, session=session, host="host10", repo="luxtokens")


def _hook(at: datetime, name: str, ms: AttributeValue) -> ClaudeEvent:
    return _ev(
        "hook_execution_complete",
        at,
        hook_name=name,
        total_duration_ms=ms,
        num_hooks=1,
    )


def _tool(at: datetime, tool: str, ok: bool, ms: AttributeValue = 5) -> ClaudeEvent:
    return _ev(
        "tool_result",
        at,
        tool_name=tool,
        success="true" if ok else "false",
        duration_ms=ms,
    )


def _alerts(found: Insights) -> dict[str, Alert]:
    return {
        a.title: a
        for a in thresholds.findings(
            found.hooks,
            found.tools,
            found.mcp,
            found.errors,
            insights.span_days(found.range),
            span=found.range,
        )
    }


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


@pytest.fixture
def at_noon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_view, "utc_now", lambda: NOON)


# ── 1. The span an alert is judged over ──


@pytest.mark.parametrize("before", [0, 990], ids=["control", "990-fast-runs-before"])
async def test_a_slow_hook_is_judged_over_runs_and_times_of_one_span(
    db: AsyncSession, before: int
) -> None:
    """Ten slow runs in the last 24 hours, under hook_min_runs; the fast ones ran 35 hours ago."""
    await insert(
        db,
        *(
            _hook(YESTERDAY_1AM + timedelta(seconds=i), "Stop", 10)
            for i in range(before)
        ),
        *(_hook(NOON - timedelta(minutes=i + 1), "Stop", 5_000) for i in range(10)),
    )
    found = _alerts(await read(InsightRange.DAY, NOON))
    assert [a.items for a in found.values()] == []


@pytest.mark.parametrize("hours_ago", [48, 35], ids=["control-48h", "35h"])
async def test_what_failed_before_the_last_24_hours_is_no_alert_of_theirs(
    db: AsyncSession, client: httpx.AsyncClient, at_noon: None, hours_ago: int
) -> None:
    await insert(
        db,
        *(
            _tool(NOON - timedelta(hours=hours_ago, seconds=i), "Bash", False)
            for i in range(20)
        ),
    )
    html = (await client.get("/insights?range=24h")).text
    assert "Bash fails often" not in html


@pytest.mark.parametrize("hours_ago", [48, 35], ids=["control-48h", "35h"])
async def test_mcp_failures_before_the_last_24_hours_are_no_alert_of_theirs(
    db: AsyncSession, hours_ago: int
) -> None:
    at = NOON - timedelta(hours=hours_ago)
    await insert(
        db,
        *(
            _ev(
                "mcp_server_connection",
                at + timedelta(seconds=i),
                transport_type="stdio",
                status="failed",
                duration_ms=5,
            )
            for i in range(10)
        ),
    )
    assert _alerts(await read(InsightRange.DAY, NOON)) == {}


async def test_a_displays_figures_are_the_last_24_hours_own(db: AsyncSession) -> None:
    """Each kind once an hour ago and once 35 hours ago: agent types, skills and compactions
    beside the hooks, tools and connections."""

    def each(at: datetime) -> list[ClaudeEvent]:
        return [
            _hook(at, "Stop", 10),
            _tool(at, "Bash", False),
            _ev("subagent_completed", at, agent_type="Explore", duration_ms=5),
            _ev("skill_activated", at, **{"skill.name": "release"}),
            _ev("compaction", at, trigger="auto", success="false"),
            _ev("mcp_server_connection", at, transport_type="stdio", status="failed"),
        ]

    recent = NOON - timedelta(hours=1)
    await insert(db, *each(recent), *each(NOON - timedelta(hours=35)))
    found = await insights.InsightsCoreService.figures(InsightRange.DAY, NOON)
    counts = [
        [h.runs for h in found.hooks],
        [t.runs for t in found.tools],
        [s.runs for s in found.subagents],
        *(
            [t.count for t in tally]
            for tally in (found.skills, found.compaction_kinds, found.mcp)
        ),
    ]
    assert counts == [[1]] * 6
    assert [t.failures for t in found.compaction_kinds + found.mcp] == [1, 1]
    assert found.hooks[0].repos[0].total_ms == 10


async def test_an_absent_name_and_one_spelled_none_are_one_row(
    db: AsyncSession,
) -> None:
    at = NOON - timedelta(hours=1)
    await insert(
        db,
        _tool(at, "(none)", True, 10),
        _tool(at, "", True, 20),
        _ev("tool_result", at, success="true", duration_ms=30),
    )
    [line] = (await read(InsightRange.TODAY, NOON)).tools
    assert (line.tool, line.runs, line.total_ms, line.p50_ms) == ("(none)", 3, 60, 20)


# ── 2. A slow hook that recovers and comes back ──

HOOKS = "Hooks hold your agents"
SPANS = pytest.mark.parametrize(
    "span", list(InsightRange), ids=lambda s: s.name.lower()
)


def _runs(at: datetime, n: int, ms: int) -> list[ClaudeEvent]:
    return [_hook(at + timedelta(seconds=i), "Stop", ms) for i in range(n)]


async def _hooks_mark(span: InsightRange, now: datetime) -> str | None:
    """The hooks alert's mark, read anew at `now`; None with no such alert."""
    insights.InsightsCoreService.forget()
    found = _alerts(await read(span, now)).get(HOOKS)
    return None if found is None else found.mark


@SPANS
@pytest.mark.parametrize("later_ms", [13_000, 12_000, 11_000])
async def test_a_snoozed_slow_hook_that_recovered_shows_when_it_is_slow_again(
    db: AsyncSession, span: InsightRange, later_ms: int
) -> None:
    """Slow on one day (snoozed), fast on a later one, slow again on the seventh."""
    six, three = NOON - timedelta(days=6), NOON - timedelta(days=3)
    await insert(
        db,
        *_runs(six - timedelta(hours=2), 100, 12_000),
        *_runs(three - timedelta(hours=2), 300, 10),
        *_runs(NOON - timedelta(hours=2), 100, later_ms),
    )
    first = await _hooks_mark(span, six)
    if span is InsightRange.TODAY:
        assert await _hooks_mark(span, three) is None
    again = await _hooks_mark(span, NOON)
    assert first is not None and again is not None
    assert not still_snoozed(first, again)


@SPANS
@pytest.mark.parametrize("since", ["nothing", "fast-runs", "slow-the-same-day"])
async def test_a_snoozed_slow_hook_stays_hidden_while_no_later_day_was_slow(
    db: AsyncSession, span: InsightRange, since: str
) -> None:
    """Looked at again an hour, 13 hours (the next day) and 21 hours later."""
    await insert(db, *_runs(NOON - timedelta(hours=2), 100, 12_000))
    kept = await _hooks_mark(span, NOON)
    assert kept is not None
    if since != "nothing":
        ms = 10 if since == "fast-runs" else 12_000
        await insert(db, *_runs(NOON + timedelta(minutes=5), 5, ms))
    seen = 0
    for hours in (1, 13, 21):
        mark = await _hooks_mark(span, NOON + timedelta(hours=hours))
        if mark is not None:
            seen += 1
            assert still_snoozed(kept, mark), (hours, kept, mark)
    assert seen == (1 if span is InsightRange.TODAY else 3)


# ── 3. What an alert sends the reader to ──


@pytest.mark.parametrize("others", [11, 12], ids=["control-11-others", "12-others"])
async def test_the_rate_limits_an_alert_names_are_in_the_errors_table(
    db: AsyncSession, client: httpx.AsyncClient, at_noon: None, others: int
) -> None:
    """Twenty rate limits of one message; other errors, each more often."""
    at = NOON - timedelta(hours=1)
    await insert(
        db,
        *(_ev("api_error", at, status_code=429, error="limit", n=i) for i in range(20)),
        *(
            _ev("api_error", at, status_code=500, error=f"other {k:02}", n=i)
            for k in range(others)
            for i in range(21)
        ),
    )
    html = (await client.get("/insights?range=today")).text
    assert 'data-alert-key="Rate limited"' in html
    table = html.split('id="errors"')[1].split("</section>")[0]
    assert "API error 429" in table


@pytest.mark.parametrize("n", [12, 30], ids=["control-12", "30"])
async def test_the_last_error_is_in_the_table_when_each_message_differs(
    db: AsyncSession, client: httpx.AsyncClient, at_noon: None, n: int
) -> None:
    """A message that carries its request's id is a row of its own."""
    await insert(
        db,
        *(
            _ev(
                "api_error",
                NOON - timedelta(minutes=n - i),
                status_code=500,
                error=f"req_{i:02} internal server error",
            )
            for i in range(n)
        ),
    )
    html = (await client.get("/insights?range=today")).text
    assert "and when it last happened, is on Insights" in html
    table = html.split('id="errors"')[1].split("</section>")[0]
    assert f"req_{n - 1:02}" in table


# ── 4. The compactions a chart draws ──


@pytest.mark.parametrize("n", [500, 600], ids=["control-500", "600"])
async def test_a_months_compactions_are_all_dots_or_the_page_says_not(
    db: AsyncSession, client: httpx.AsyncClient, at_noon: None, n: int
) -> None:
    """Twenty a day for a month: past 500, the page says how many the chart leaves out."""
    await insert(
        db,
        _ev(
            "api_request",
            NOON - timedelta(days=29),
            query_source="repl_main_thread",
            input_tokens=1000,
        ),
        *(
            _ev(
                "compaction",
                NOON - timedelta(minutes=72 * i + 1),
                trigger="auto",
                pre_tokens=9,
                post_tokens=1,
            )
            for i in range(n)
        ),
    )
    html = (await client.get("/insights?range=30d")).text
    drawn = html.count('class="mark"')
    assert "a dot is a compaction" in html
    assert drawn == 500
    assert ("a dot is a compaction, the latest 500 of 600" in html) == (n == 600)


@pytest.mark.parametrize("days", [1, 7], ids=["control-a-day-apart", "a-week-apart"])
async def test_two_compactions_of_a_month_read_as_two_times(
    db: AsyncSession, client: httpx.AsyncClient, at_noon: None, days: int
) -> None:
    at = NOON - timedelta(hours=1)
    await insert(
        db,
        *(
            _ev("compaction", t, trigger="auto", pre_tokens=9, post_tokens=1)
            for t in (at, at - timedelta(days=days))
        ),
    )
    html = (await client.get("/insights?range=30d")).text
    whens = re.findall(
        r'<li class="row"><span class="dim mono">(.*?)</span><span>host10', html
    )
    assert len(whens) == 2
    assert whens[0] != whens[1]


@pytest.mark.parametrize(
    ("before", "after", "stands_at"),
    [
        (100_000, 90_000, 90_000),
        (100_000, None, 100_000),
        (100_000, 0, 0),
        (None, 90_000, 90_000),
        (None, None, None),
    ],
    ids=["control", "unknown-after", "left-nothing", "unknown-before", "neither"],
)
async def test_a_compaction_is_a_dot_at_a_context_it_said(
    db: AsyncSession, before: int | None, after: int | None, stands_at: int | None
) -> None:
    """One that does not say what it left (it failed: the context stayed as it was) is not at
    zero, and one that says nothing has no dot."""
    said = {"pre_tokens": before, "post_tokens": after}
    attrs: dict[str, AttributeValue] = {k: v for k, v in said.items() if v is not None}
    await insert(
        db,
        _ev(
            "api_request",
            NOON - timedelta(hours=1),
            query_source="repl_main_thread",
            input_tokens=100_000,
        ),
        _ev("compaction", NOON - timedelta(minutes=30), trigger="auto", **attrs),
    )
    found = await read(InsightRange.DAY, NOON)
    chart = page_view.ContextChartViewService.chart(
        found.series,
        found.compactions,
        found.start,
        found.stop,
        100,
        102,
        timedelta(hours=1),
    )
    # A scale of 100k over 100 units, one clear at each edge.
    ys = [] if stands_at is None else [101 - stands_at / 1000]
    assert [m.y for m in chart.marks] == ys


# ── 5. Counts, times and marks of one read ──


@pytest.mark.parametrize("span", [InsightRange.TODAY, InsightRange.DAY])
async def test_a_snooze_made_while_figures_are_held_lasts_and_hides_nothing_new(
    db: AsyncSession, span: InsightRange
) -> None:
    """A page is read, then a tool fails 20 times: looked at every minute, its alert always says
    when it last failed, so an old snooze never hides it, and one made now lasts."""
    await read(span, NOON - timedelta(minutes=4))
    failed = NOON - timedelta(minutes=2)
    await insert(
        db, *(_tool(failed - timedelta(seconds=i), "Bash", False) for i in range(20))
    )
    marks = []
    for minute in range(8):
        found = _alerts(await read(span, NOON + timedelta(minutes=minute)))
        if (alert := found.get("Bash fails often")) is not None:
            marks.append(alert.mark)
    # Today's page counts within a minute what Today's alert counts; a longer range in five.
    assert len(marks) == (8 if span is InsightRange.TODAY else 7)
    assert set(marks) == {f'{{"failed":{int(failed.timestamp() * 1000)}}}'}


# ── 6. A value one figure leaves out and its neighbour does not ──


@pytest.mark.parametrize("unknown", [0, 3], ids=["control", "3-with-no-count"])
async def test_a_subagents_tokens_are_the_mean_of_those_that_said(
    db: AsyncSession, unknown: int
) -> None:
    at = NOON - timedelta(hours=1)
    await insert(
        db,
        _ev("subagent_completed", at, agent_type="Explore", total_tokens=80_000),
        *(
            _ev("subagent_completed", at, agent_type="Explore", duration_ms=5, n=i)
            for i in range(unknown)
        ),
    )
    [line] = (await read(InsightRange.TODAY, NOON)).subagents
    assert line.avg_tokens == 80_000


def _log(name: str, tool: str, at: int | None = None, **attrs: Value) -> bytes:
    """One log export of one event, `at` in ns, or four seconds ago."""
    request = ExportLogsServiceRequest()
    record = request.resource_logs.add().scope_logs.add().log_records.add()
    record.time_unix_nano = _nanos(4) if at is None else at
    named = {"event.name": name, "tool_name": tool, "hook_name": tool, **attrs}
    record.attributes.extend(_kv(k, v) for k, v in named.items())
    return request.SerializeToString()


@pytest.mark.parametrize(
    ("sent", "kept"),
    [
        (1234.5, 1234.5),
        (1234.1234567, 1234.123457),
        ("1234.1234567", 1234.123457),
        ("250", 250.0),
        ("2.5e2", 250.0),
        (1e-7, 0.0),
        (10**9, 1e9),
        (10**9 + 1, None),
        (999_999_999_999.0, None),
        ("999999999999", None),
        ("1e400", None),
        (-5, None),
    ],
)
@pytest.mark.parametrize(
    ("name", "key"),
    [("tool_result", "duration_ms"), ("hook_execution_complete", "total_duration_ms")],
    ids=["tool", "hook"],
)
async def test_a_time_is_the_same_in_every_figure_or_in_none(
    client: httpx.AsyncClient,
    db: AsyncSession,
    name: str,
    key: str,
    sent: Value,
    kept: float | None,
) -> None:
    """Through the intake: the range's sum and typical run, and the daily rollup's sum."""
    await _export(client, "logs", _log(name, "Bash", **{key: sent}))
    now = datetime.now(UTC)
    found = await read(InsightRange.DAY, now)
    [line] = [*found.tools, *found.hooks]
    assert (line.runs, line.total_ms, line.p50_ms) == (1, kept or 0.0, kept)
    [day] = await usage_crud.event_day_sums(db, now - timedelta(days=2), now, [name])
    assert (day["n"], day["duration_ms_sum"]) == (1, kept)


async def _stored(db: AsyncSession) -> list[dict[str, AttributeValue]]:
    """Each stored event's attributes."""
    return list(await db.scalars(select(ClaudeEvent.attributes)))


@pytest.mark.parametrize(
    ("sent", "near", "kept"),
    [
        (1234.1234567, 1234.1234569, 1234.123457),
        (999_999_999_999.0, 999_999_999_998.0, None),
    ],
    ids=["rounded", "left-out"],
)
async def test_an_event_is_known_by_its_time_as_sent(
    client: httpx.AsyncClient,
    db: AsyncSession,
    sent: float,
    near: float,
    kept: float | None,
) -> None:
    """Two events of one instant whose times are stored alike are two; one sent again is one."""
    at = _nanos(4)
    for ms in (sent, near, sent):
        await _export(client, "logs", _log("tool_result", "Bash", at, duration_ms=ms))
    assert [a.get("duration_ms") for a in await _stored(db)] == [kept, kept]


async def test_a_time_that_is_no_number_is_kept_as_sent(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    odd: dict[str, Value] = {
        "duration_ms": "soon",
        "total_duration_ms": True,
        "ttft_ms": "NaN",
        "input_tokens": 1.123456789,
    }
    await _export(client, "logs", _log("api_request", "Bash", **odd))
    [stored] = await _stored(db)
    assert {k: stored.get(k) for k in odd} == odd


@pytest.mark.parametrize("ms", [10**9, 999_999_999_999], ids=["control", "past-max"])
async def test_a_time_too_long_to_be_sane_is_in_no_figure(
    db: AsyncSession, ms: int
) -> None:
    """An event stored with it: its run still counts."""
    await insert(db, _tool(NOON - timedelta(minutes=5), "Bash", True, ms))
    [line] = (await read(InsightRange.TODAY, NOON)).tools
    assert line.runs == 1
    assert (line.p50_ms is None) == (line.total_ms == 0) == (ms > 10**9)


# ── 7. One export's names, and the loop ──


@pytest.mark.parametrize("n", [500, 50_000], ids=["control", "50000"])
@pytest.mark.parametrize("name", ["tool_result", "api_request"])
async def test_one_export_of_names_does_not_hold_the_loop(
    db: AsyncSession, client: httpx.AsyncClient, at_noon: None, name: str, n: int
) -> None:
    """Fifty thousand tools, or sessions: what one export may hold. The first page, which compiles
    the templates, is not timed."""
    assert (await client.get("/insights?range=today")).status_code == 200
    insights.InsightsCoreService.forget()
    await db.execute(
        text(
            "INSERT INTO claude_event (time, name, session_id, host_name, repository, model,"
            " body, attributes, series_key)"
            " SELECT CAST(:at AS timestamptz), CAST(:name AS text), 's' || g, 'h', 'r', NULL, NULL,"
            " jsonb_build_object('tool_name', 'tool' || g, 'duration_ms', 5,"
            " 'query_source', 'repl_main_thread', 'input_tokens', 1000), md5(g::text) FROM generate_series(1, CAST(:n AS int)) g"
        ),
        {"at": NOON - timedelta(hours=1), "n": n, "name": name},
    )
    longest = 0.0
    done = asyncio.Event()

    async def beat() -> None:
        nonlocal longest
        last = time.monotonic()
        while not done.is_set():
            await asyncio.sleep(0.005)
            now = time.monotonic()
            longest, last = max(longest, now - last), now

    task = asyncio.create_task(beat())
    page = await client.get("/insights?range=today")
    done.set()
    await task
    assert page.status_code == 200
    # Building 50,000 agents takes about a second of a loaded machine.
    assert longest < 4.0, longest


# ── 8. One read that fails ──


@pytest.mark.parametrize(
    "failing",
    [
        None,
        insights.Q_CONTEXT_SERIES,
        insights.Q_COMPACTIONS,
        insights.Q_TIMINGS,
        insights.Q_ERRORS,
        insights.Q_EVENT_DAYS,
        insights.Q_HOOK_REPOS,
    ],
    ids=lambda q: "control" if q is None else q.name.replace(" ", "-"),
)
async def test_a_failed_read_never_reads_as_nothing_happened(
    client: httpx.AsyncClient,
    at_noon: None,
    monkeypatch: pytest.MonkeyPatch,
    failing: StoreRead | None,
) -> None:
    real = insights.store

    class Fails:
        async def query(
            self, query: StoreRead, params: Mapping[str, object]
        ) -> list[Row]:
            if query == failing:
                raise store_down()
            return await real.query(query, params)

    monkeypatch.setattr(insights, "store", Fails())
    page = await client.get("/insights?range=today")
    assert page.status_code == 200
    assert ("is not answering" in page.text) == (failing is not None)
    assert ("no error" in page.text) == (failing is None)


# ── 9. Every figure, computed here from the events ──


def _at_share(values: list[float], share: float) -> float | None:
    """The continuous percentile: linear between the two nearest ranks."""
    if not values:
        return None
    ranked = sorted(values)
    place = share * (len(ranked) - 1)
    low = int(place)
    high = min(low + 1, len(ranked) - 1)
    return ranked[low] + (ranked[high] - ranked[low]) * (place - low)


@pytest.mark.parametrize("span", list(InsightRange), ids=lambda s: s.name.lower())
@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 6, 17, 13, 7, tzinfo=CHICAGO),
        datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=CHICAGO),
        datetime(2026, 11, 2, 0, 30, tzinfo=CHICAGO),
        datetime(2026, 3, 8, 23, 59, tzinfo=CHICAGO),
        datetime(2026, 3, 9, 0, 0, 1, tzinfo=CHICAGO),
    ],
    ids=[
        "plain",
        "in-the-second-1am",
        "after-fall-back",
        "spring-day",
        "past-midnight",
    ],
)
async def test_the_figures_are_the_events_own(
    db: AsyncSession, now: datetime, span: InsightRange
) -> None:
    rng = random.Random(f"{now}{span}")
    now = now.astimezone(UTC)
    length = {
        InsightRange.DAY: timedelta(days=1),
        InsightRange.WEEK: timedelta(days=7),
        InsightRange.MONTH: timedelta(days=30),
    }
    midnight = datetime.combine(
        now.astimezone(CHICAGO).date(), datetime.min.time(), CHICAGO
    ).astimezone(UTC)
    start = midnight if span is InsightRange.TODAY else now - length[span]
    tick = timedelta(microseconds=1)
    reach = now - start + timedelta(days=2)
    times = [start - tick, start, midnight - tick, midnight, now - tick, now]
    times += [now - reach * rng.random() for _ in range(600)]
    runs = [
        (t, rng.choice("AB"), rng.randrange(50_000), rng.random() < 0.2) for t in times
    ]
    await insert(
        db,
        *(_hook(t, name, ms) for t, name, ms, _ in runs),
        *(_tool(t, name, not bad, ms) for t, name, ms, bad in runs),
    )
    found = await read(span, now)
    timed = [r for r in runs if start <= r[0] < now]
    for name in {r[1] for r in timed}:
        raw = [r for r in timed if r[1] == name]
        [hook] = [h for h in found.hooks if h.hook == name]
        [tool] = [t for t in found.tools if t.tool == name]
        assert (hook.runs, tool.runs) == (len(raw), len(raw))
        assert hook.total_ms == tool.total_ms == sum(r[2] for r in raw)
        assert sum(r.total_ms for r in hook.repos) == hook.total_ms
        assert tool.failed == sum(r[3] for r in raw)
        assert hook.slow_runs == sum(r[2] > 30_000 for r in raw)
        for line in (hook, tool):
            for got, share in ((line.p50_ms, 0.5), (line.p90_ms, 0.9)):
                want = _at_share([float(r[2]) for r in raw], share)
                assert got == (None if want is None else pytest.approx(want))
        assert tool.last_failed == max((r[0] for r in raw if r[3]), default=None)
