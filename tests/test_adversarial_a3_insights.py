"""Insights: a value any holder of the OTLP token can write, midnight, the snooze marks, and what
the alerts promise the page and the display show. Each case has its control."""

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.otlp_types import AttributeValue
from app.models.enum_model import InsightRange
from app.models.telemetry_model import ClaudeEvent
from app.schemas.insights_schema import Alert, Insights
from app.services.core import insights_core_service as insights
from app.services.core import thresholds_core_service as thresholds
from app.services.core.history_core_service import day_start, today
from app.services.core.usage_api_core_service import UsageApiCoreService
from app.services.views import insights_view_service as page_view
from tests.conftest import FakeReader, signed_in_client
from tests.store_rows import event, insert
from tests.test_alert_snooze import still_snoozed
from tests.test_otlp_ingest import LOGS, NS, PROTOBUF, auth, kv

DAY = today(datetime.now(UTC)) - timedelta(days=2)
MIDNIGHT = day_start(DAY)
NEXT_MIDNIGHT = day_start(DAY + timedelta(days=1))
NOON = MIDNIGHT + timedelta(hours=12)


def _ev(
    name: str, at: datetime, session: str = "s1", **attrs: AttributeValue
) -> ClaudeEvent:
    return event(name, at, attrs, session=session, host="host10", repo="luxtokens")


def _tool(at: datetime, tool: str, ok: bool, ms: int = 5) -> ClaudeEvent:
    return _ev(
        "tool_result",
        at,
        tool_name=tool,
        success="true" if ok else "false",
        duration_ms=ms,
    )


def _hook(at: datetime, name: str, ms: AttributeValue) -> ClaudeEvent:
    return _ev(
        "hook_execution_complete",
        at,
        hook_name=name,
        total_duration_ms=ms,
        num_hooks=1,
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
        )
    }


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


@pytest.fixture
def at_noon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_view, "utc_now", lambda: NOON)


# ── 1. An error's status_code of three superscript digits ──


async def _send_error(client: httpx.AsyncClient, status: str) -> None:
    """One api_error through the real intake, a minute ago."""
    request = ExportLogsServiceRequest()
    record = request.resource_logs.add().scope_logs.add().log_records.add()
    record.time_unix_nano = (int(datetime.now(UTC).timestamp()) - 1) * NS
    record.attributes.extend(
        [
            kv("event.name", "api_error"),
            kv("status_code", status),
            kv("error", "a3-probe"),
        ]
    )
    r = await client.post(
        LOGS,
        content=request.SerializeToString(),
        headers={**auth(), "Content-Type": PROTOBUF},
    )
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("path", ["/insights", "/insights?range=30d", "/"])
@pytest.mark.parametrize("status", ["429", "²²²"], ids=["control", "superscript"])
async def test_an_error_status_does_not_take_the_page_down(
    client: httpx.AsyncClient, hosts: FakeReader, path: str, status: str
) -> None:
    await _send_error(client, status)
    page = await client.get(path)
    assert page.status_code == 200


# ── 2. Midnight ──


@pytest.mark.parametrize("page_open", [False, True], ids=["control", "page-open"])
async def test_todays_stalls_are_not_yesterdays(
    db: AsyncSession, page_open: bool
) -> None:
    await insert(
        db,
        *(
            _hook(NEXT_MIDNIGHT - timedelta(minutes=30 + i), "Stop", 45_000)
            for i in range(3)
        ),
        _hook(NEXT_MIDNIGHT + timedelta(seconds=30), "Stop", 100),
    )
    if page_open:
        before = await insights.InsightsCoreService.read(
            InsightRange.TODAY, NEXT_MIDNIGHT - timedelta(minutes=1)
        )
        assert before.hooks[0].slow_runs == 3
    found = await insights.InsightsCoreService.read(
        InsightRange.TODAY, NEXT_MIDNIGHT + timedelta(minutes=2)
    )
    [hook] = found.hooks
    assert hook.runs == 1
    assert (hook.slow_runs, list(_alerts(found))) == (0, [])


# ── 3. The snooze mark ──


async def _today_alert(now: datetime, title: str) -> Alert:
    checks = await insights.InsightsCoreService.today(now)
    assert checks is not None
    found = thresholds.findings(checks.hooks, [], checks.mcp, checks.errors)
    return {a.title: a for a in found}[title]


@pytest.mark.parametrize("n", [6, 5], ids=["control-one-more", "same-count"])
async def test_a_new_days_errors_bring_a_snoozed_alert_back(
    db: AsyncSession, n: int
) -> None:
    """Five errors yesterday, snoozed; today `n` other ones: all of them new."""
    await insert(
        db,
        *(
            _ev("api_error", NOON + timedelta(minutes=i), error="overloaded")
            for i in range(5)
        ),
        *(
            _ev(
                "api_error",
                NOON + timedelta(days=1, minutes=i),
                error="invalid api key",
            )
            for i in range(n)
        ),
    )
    title = "Errors from Claude"
    first = await _today_alert(NOON + timedelta(hours=1), title)
    second = await _today_alert(NOON + timedelta(days=1, hours=1), title)
    assert first.last is not None and second.last is not None
    assert second.last - first.last > timedelta(hours=23)
    assert not still_snoozed(first.mark, second.mark)


@pytest.mark.parametrize(
    "span", [InsightRange.TODAY, InsightRange.WEEK], ids=["control-today", "week"]
)
async def test_a_snooze_on_today_survives_a_look_at_insights(
    db: AsyncSession, span: InsightRange
) -> None:
    """MCP failures of today and of the days before, nothing new between the two pages."""
    await insert(
        db,
        *(
            _ev(
                "mcp_server_connection",
                NOON - timedelta(days=d, minutes=1),
                transport_type="stdio",
                status="failed",
            )
            for d in range(3)
        ),
    )
    title = "MCP servers fail to connect"
    on_today = await _today_alert(NOON, title)
    found = await insights.InsightsCoreService.read(span, NOON)
    assert still_snoozed(on_today.mark, _alerts(found)[title].mark)


@pytest.mark.parametrize("aged_out", [False, True], ids=["control", "aged-out"])
async def test_a_failure_leaving_the_range_does_not_bring_a_snooze_back(
    db: AsyncSession, aged_out: bool
) -> None:
    """Seven errors in the last 24 hours, snoozed; an hour on, no new one, one has aged out."""
    old = NOON - timedelta(hours=23, minutes=30 if aged_out else -90)
    await insert(
        db,
        _ev("api_error", old, error="overloaded"),
        *(
            _ev("api_error", NOON - timedelta(hours=2, minutes=i), error="overloaded")
            for i in range(6)
        ),
    )
    title = "Errors from Claude"
    read = insights.InsightsCoreService.read
    first = _alerts(await read(InsightRange.DAY, NOON))[title]
    later = _alerts(await read(InsightRange.DAY, NOON + timedelta(hours=1)))[title]
    assert first.last == later.last  # nothing new happened
    assert still_snoozed(first.mark, later.mark)


# ── 4. The table an alert links to ──


@pytest.mark.parametrize("others", [11, 12], ids=["control-11-others", "12-others"])
async def test_the_failing_tool_is_in_the_table_its_alert_links_to(
    db: AsyncSession, client: httpx.AsyncClient, at_noon: None, others: int
) -> None:
    at = NOON - timedelta(hours=1)
    await insert(
        db,
        *(_tool(at + timedelta(seconds=i), "mcp__db__query", False) for i in range(20)),
        *(_tool(at, f"Slow{i}", True, ms=60_000) for i in range(others)),
    )
    html = (await client.get("/insights?range=today")).text
    assert 'data-alert-key="mcp__db__query fails often"' in html
    table = html.split('id="tools"')[1].split("</section>")[0]
    assert "mcp__db__query" in table


# ── 5. A display's alerts are Today's ──


@pytest.mark.parametrize("hours_ago", [1, 20], ids=["today", "yesterday"])
async def test_a_displays_alerts_are_what_today_says_needs_a_look(
    db: AsyncSession, hours_ago: int
) -> None:
    """The tables it answers are the last 24 hours'; a tool that failed only yesterday is in them
    and is no alert."""
    await insert(
        db,
        *(
            _tool(NOON - timedelta(hours=hours_ago, seconds=i), "Bash", False)
            for i in range(20)
        ),
    )
    answer = await UsageApiCoreService.insights(NOON)
    checks = await insights.InsightsCoreService.today(NOON)
    assert checks is not None
    assert [t.failed for t in answer.tools] == [20]
    assert answer.alerts == [a.line for a in thresholds.today_findings(checks)]
    assert bool(answer.alerts) == (hours_ago == 1)


async def test_a_display_gets_at_most_the_eight_alert_lines_it_keeps(
    db: AsyncSession,
) -> None:
    """Failing tools past the first few are one line, so nothing falls off behind them."""
    at = NOON - timedelta(hours=1)
    await insert(
        db,
        *(
            _tool(at + timedelta(seconds=i), f"mcp__{n}__{'x' * 400}", False)
            for n in range(40)
            for i in range(20)
        ),
        _hook(at, "Stop", 31_000),
        _ev("mcp_server_connection", at, transport_type="stdio", status="failed"),
        *(_ev("api_error", at, error="overloaded", n=i) for i in range(5)),
        *(_ev("api_error", at, status_code=429, n=i) for i in range(50)),
    )
    lines = (await UsageApiCoreService.insights(NOON)).alerts
    assert len(lines) == 8
    assert lines[4] == "37 more tools fail often"
    assert lines[-1].endswith("other errors from Claude")
    assert max(len(line) for line in lines) <= 160


# ── 6. An email where an error's message is cut ──


@pytest.mark.parametrize("pad", [40, 140], ids=["control-whole", "cut"])
async def test_an_email_in_an_error_is_masked_where_the_message_is_cut(
    db: AsyncSession, pad: int
) -> None:
    message = "x" * pad + " firstname.last@example.com is over its limit"
    await insert(
        db, _ev("api_error", NOON - timedelta(hours=1), error=message, status_code=403)
    )
    found = await insights.InsightsCoreService.read(InsightRange.TODAY, NOON)
    [error] = found.errors
    assert "firstname.last" not in error.message


# ── 7. What one export makes the page draw ──


@pytest.mark.parametrize("n", [20, 3000], ids=["control", "3000-names"])
async def test_the_hooks_alert_is_bounded(
    db: AsyncSession, client: httpx.AsyncClient, at_noon: None, n: int
) -> None:
    at = NOON - timedelta(hours=1)
    name = "h" * 500
    await insert(db, *(_hook(at, f"{name}{i:05}", 31_000) for i in range(n)))
    page = await client.get("/insights?range=today")
    assert page.status_code == 200
    items = page.text.split('class="alert-items">')[1].split("</ol>")[0].count("<li>")
    assert (items <= 100, len(page.content) < 1_000_000) == (True, True), (
        items,
        len(page.content),
    )


@pytest.mark.parametrize("n", [20, 3000], ids=["control", "3000-sessions"])
async def test_the_context_chart_is_bounded(
    db: AsyncSession, client: httpx.AsyncClient, at_noon: None, n: int
) -> None:
    at = NOON - timedelta(hours=1)
    await insert(
        db,
        *(
            _ev(
                "api_request",
                at,
                session=f"s{i}",
                query_source="repl_main_thread",
                input_tokens=1000,
            )
            for i in range(n)
        ),
    )
    page = await client.get("/insights?range=today")
    assert page.status_code == 200
    assert page.text.count('class="agent ') <= 500


# ── 8. The chart's dots ──


@pytest.mark.parametrize("n", [25, 40], ids=["control-25", "40"])
async def test_every_compaction_is_a_dot(
    db: AsyncSession, client: httpx.AsyncClient, at_noon: None, n: int
) -> None:
    await insert(
        db,
        _ev(
            "api_request",
            NOON - timedelta(hours=11),
            query_source="repl_main_thread",
            input_tokens=1000,
        ),
        *(
            _ev(
                "compaction",
                NOON - timedelta(minutes=10 * (i + 1)),
                trigger="auto",
                pre_tokens=9,
                post_tokens=1,
            )
            for i in range(n)
        ),
    )
    html = (await client.get("/insights?range=today")).text
    assert "a dot is a compaction" in html
    assert html.count('class="mark"') == n


# ── 9. Markup in a name stays text ──


async def test_markup_in_stored_names_stays_text(
    db: AsyncSession, client: httpx.AsyncClient, at_noon: None
) -> None:
    at = NOON - timedelta(hours=1)
    bad = "\"'><script>a3()</script></title></svg><img src=x onerror=a3()>"
    await insert(
        db,
        *(_tool(at + timedelta(seconds=i), bad, False) for i in range(20)),
        _hook(at, bad, 31_000),
        *(_ev("api_error", at, error=bad, n=i) for i in range(5)),
        _ev("skill_activated", at, **{"skill.name": bad}),
        _ev("user_prompt", at, command_name=bad),
        _ev("mcp_server_connection", at, transport_type=bad, status="failed"),
        _ev("tool_decision", at, decision=bad, source=bad),
        _ev("subagent_completed", at, agent_type=bad, duration_ms=5),
        _ev("compaction", at, trigger=bad, pre_tokens=9, post_tokens=1),
        _ev(
            "api_request",
            at,
            query_source="agent:x",
            **{"agent.name": bad, "model": bad, "input_tokens": 5},
        ),
    )
    html = (await client.get("/insights?range=today")).text
    assert "&lt;script&gt;a3()" in html
    assert not re.search(r"<script>a3|<img src=x", html)
