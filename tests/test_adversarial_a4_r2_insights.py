"""Insights: the errors table one export can fill, a snoozed hook on days it is not slow,
a snooze made again at a lower figure, the one raw read's figures against ones computed here from odd
values (as stored before the intake's bounds, and after), and what 50,000 odd events cost it."""

import json
import random
import re
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.otlp_types import AttributeValue
from app.main import app
from app.models.enum_model import ErrorKind, InsightRange, OtlpEncoding
from app.models.telemetry_model import ClaudeEvent
from app.schemas.insights_schema import ErrorLine, HookLine, Insights
from app.services.core import insights_core_service as insights
from app.services.core import thresholds_core_service as thresholds
from app.services.core.history_core_service import day_start, today
from app.services.core.otlp_ingest_core_service import OtlpIngestCoreService
from app.services.views import insights_view_service as page_view
from tests.conftest import signed_in_client
from tests.store_rows import event, insert
from tests.test_adversarial_web_routers_admin_router_panel import _export, _kv, _nanos
from tests.test_alert_snooze import still_snoozed

DAY = today(datetime.now(UTC)) - timedelta(days=2)
NOON = day_start(DAY) + timedelta(hours=12)
HOOKS = "Hooks hold your agents"
SNOOZE_JS = Path(__file__).resolve().parents[1] / "app" / "static" / "js" / "snooze.js"
read = insights.InsightsCoreService.read


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


def _ev(name: str, at: datetime, **attrs: AttributeValue) -> ClaudeEvent:
    return event(name, at, attrs, session="s1", host="host10", repo="luxtokens")


def _runs(at: datetime, n: int, ms: int, hook: str = "Stop") -> list[ClaudeEvent]:
    return [
        _ev(
            "hook_execution_complete",
            at + timedelta(seconds=i),
            hook_name=hook,
            total_duration_ms=ms,
            num_hooks=1,
        )
        for i in range(n)
    ]


# ── 1. The errors table: one export, each error its own message, all of one instant ──


def _errors_export(n: int, *, one_instant: bool) -> bytes:
    request = ExportLogsServiceRequest()
    records = request.resource_logs.add().scope_logs.add().log_records
    at = _nanos(60)
    for i in range(n):
        record = records.add()
        record.time_unix_nano = at if one_instant else at + i * 1_000_000
        record.attributes.extend(
            (
                _kv("event.name", "api_error"),
                _kv("status_code", 500),
                _kv("error", f"req_{i:05} failed"),
            )
        )
    return request.SerializeToString()


@pytest.mark.parametrize(
    "one_instant", [False, True], ids=["control-a-ms-apart", "one-instant"]
)
async def test_the_errors_table_is_bounded(
    client: httpx.AsyncClient, one_instant: bool
) -> None:
    """3,000 errors through the intake: 12 rows and the last one, however they are timed."""
    await _export(client, "logs", _errors_export(3_000, one_instant=one_instant))
    html = (await client.get("/insights?range=24h")).text
    table = html.split('id="errors"')[1].split("</section>")[0]
    rows = table.count('<li class="row">')
    assert rows <= page_view.SHOWN + 2, rows


async def test_one_export_may_hold_that_many_errors(db: AsyncSession) -> None:
    body = _errors_export(45_000, one_instant=True)
    assert len(body) <= 4 * 1024 * 1024, len(body)
    await OtlpIngestCoreService(db).export_logs(body, OtlpEncoding.PROTOBUF)
    assert await db.scalar(select(func.count()).select_from(ClaudeEvent)) == 45_000


def _errors_of(n: int, *, one_instant: bool) -> list[ErrorLine]:
    return [
        ErrorLine(
            kind=ErrorKind.API_ERROR,
            http_status=500,
            message=f"req_{i:05} failed",
            count=1,
            last=NOON - (timedelta(0) if one_instant else timedelta(milliseconds=i)),
        )
        for i in range(n)
    ]


def _nothing_but(errors: list[ErrorLine]) -> Insights:
    """A day's insights that hold these errors alone."""
    return Insights(
        range=InsightRange.DAY,
        start=NOON - timedelta(days=1),
        stop=NOON,
        days_from=day_start(DAY - timedelta(days=1)),
        series=[],
        compactions=[],
        compactions_in_all=0,
        hooks=[],
        tools=[],
        latency=[],
        subagents=[],
        compaction_kinds=[],
        permissions=[],
        mcp=[],
        skills=[],
        commands=[],
        errors=errors,
    )


@pytest.mark.parametrize(
    "one_instant", [False, True], ids=["control-a-ms-apart", "one-instant"]
)
def test_picking_the_errors_rows_does_not_hold_the_loop(one_instant: bool) -> None:
    """The page's view, built on the event loop, at 2,000, 4,000 and 8,000 errors."""
    request = Request({"type": "http", "app": app, "path": "/insights", "headers": []})
    took = []
    for n in (2_000, 4_000, 8_000):
        found = _nothing_but(_errors_of(n, one_instant=one_instant))
        began = time.monotonic()
        shown = page_view.view(request, found)
        took.append(round(time.monotonic() - began, 3))
        assert len(shown.errors) <= page_view.SHOWN + 2
    assert took[-1] < 2.0, took


# ── 2. The slow day of a snooze ──


async def _hook_and_mark(
    span: InsightRange, now: datetime
) -> tuple[HookLine | None, str | None]:
    insights.InsightsCoreService.forget()
    found = await read(span, now)
    alerts = {
        a.title: a
        for a in thresholds.findings(
            found.hooks,
            found.tools,
            found.mcp,
            found.errors,
            insights.span_days(span),
            span=span,
        )
    }
    mark = alerts[HOOKS].mark if HOOKS in alerts else None
    return (found.hooks[0] if found.hooks else None), mark


@pytest.mark.parametrize("over", [0, 1], ids=["control-none-over", "one-run-over"])
@pytest.mark.parametrize("span", [InsightRange.WEEK, InsightRange.MONTH])
async def test_a_day_the_hook_was_not_slow_brings_no_snooze_back(
    db: AsyncSession, span: InsightRange, over: int
) -> None:
    """Slow on Monday (snoozed on the 7 or 30 day page). Three days later 200 runs of 10 ms, and
    one of 3.5 s: that day's slow run (p90) is 10 ms, so it is no day the hook was slow again."""
    monday = NOON - timedelta(days=3)
    await insert(db, *_runs(monday - timedelta(hours=2), 100, 12_000))
    _, kept = await _hook_and_mark(span, monday)
    await insert(
        db,
        *_runs(NOON - timedelta(hours=2), 200, 10),
        *_runs(NOON - timedelta(hours=1), over, 3_500),
    )
    own_day, no_alert = await _hook_and_mark(InsightRange.TODAY, NOON)
    assert own_day is not None and own_day.p90_ms == 10 and no_alert is None
    _, mark = await _hook_and_mark(span, NOON)
    assert kept is not None and mark is not None
    assert still_snoozed(kept, mark), (kept, mark)


def _snooze(kept: dict[str, int], mark: str) -> dict[str, int]:
    """snooze.js's click: each part of the mark kept, a slow run's seconds as they are and a time
    at the later of the two."""
    script = SNOOZE_JS.read_text()
    assert (
        "kept[part] = SECONDS_PART.test(part) ? at : Math.max(at, kept[part] || 0);"
        in script
    )
    assert r"const SECONDS_PART = / slow, \w+$/;" in script
    return kept | {
        p: at if re.search(r" slow, \w+$", p) else max(at, kept.get(p, 0))
        for p, at in json.loads(mark).items()
    }


@pytest.mark.parametrize("first_ms", [5_000, 12_000], ids=["control-5s", "12s"])
async def test_a_hook_snoozed_at_5_s_comes_back_at_11(
    db: AsyncSession, first_ms: int
) -> None:
    """Snoozed days ago at `first_ms`, recovered; back at 5 s today and snoozed again; then its slow
    run doubles the same day: "a slow hook getting slower" is news."""
    three = NOON - timedelta(days=3)
    await insert(db, *_runs(three - timedelta(hours=2), 100, first_ms))
    _, first = await _hook_and_mark(InsightRange.TODAY, three)
    await insert(db, *_runs(NOON - timedelta(hours=2), 100, 5_000))
    _, again = await _hook_and_mark(InsightRange.TODAY, NOON)
    assert first is not None and again is not None
    kept = _snooze(_snooze({}, first), again)
    await insert(db, *_runs(NOON + timedelta(minutes=1), 400, 11_000))
    _, slower = await _hook_and_mark(InsightRange.TODAY, NOON + timedelta(hours=1))
    assert slower is not None
    assert not still_snoozed(json.dumps(kept), slower), (kept, slower)


# ── 3. Every kind of row, computed here from odd values ──

ODD: list[AttributeValue | None] = [
    None,
    -5,
    -0.0,
    0,
    1e308,
    "1e999",
    "1e-400",
    1e-300,
    "abc",
    "",
    " 8",
    "+7",
    ".5",
    "12.5",
    True,
    [1],
    {"a": 1},
    10**9,
    10**9 + 1,
    "1000000000",
    "999999999999",
    1234.1234567,
    3001,
    45_000,
    10**15,
    10**15 + 1,
]
NUMBER = re.compile(r"[-+]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][-+]?[0-9]{1,3})?")
KINDS = {
    "hook_execution_complete": ("hook_name", "total_duration_ms"),
    "tool_result": ("tool_name", "duration_ms"),
    "mcp_server_connection": ("transport_type", "duration_ms"),
    "api_request": ("model", "duration_ms"),
    "subagent_completed": ("agent_type", "duration_ms"),
    "skill_activated": ("skill.name", None),
    "compaction": ("trigger", None),
}


def _num(value: AttributeValue | None, top: int) -> Decimal | None:
    """The number an attribute is, when in [0, top]."""
    if isinstance(value, bool) or value is None or isinstance(value, list | dict):
        return None
    if isinstance(value, str):
        if not NUMBER.fullmatch(value):
            return None
        number = Decimal(value)
    else:
        number = Decimal(repr(value))
    return number if 0 <= number <= top else None


def _share(values: list[Decimal], share: str) -> float | None:
    if not values:
        return None
    ranked = sorted(values)
    place = Decimal(share) * (len(ranked) - 1)
    low = int(place)
    high = min(low + 1, len(ranked) - 1)
    return float(ranked[low] + (ranked[high] - ranked[low]) * (place - low))


def _attrs(rng: random.Random, name: str, n: int) -> dict[str, AttributeValue]:
    item_key, ms_key = KINDS[name]
    said: dict[str, AttributeValue | None] = {
        "n": n,
        item_key: rng.choice(["A", "B", "", "(none)", None]),
        "success": rng.choice(["true", "false", False, True, None]),
        "status": rng.choice(["failed", "connected", None]),
    }
    if ms_key is not None:
        said[ms_key] = rng.choice(ODD)
    for key in (
        "ttft_ms",
        "num_hooks",
        "num_blocking",
        "num_non_blocking_error",
        "total_tokens",
    ):
        said[key] = rng.choice(ODD)
    return {k: v for k, v in said.items() if v is not None}


def _failed(name: str, attrs: dict[str, AttributeValue]) -> bool:
    if name in ("tool_result", "compaction"):
        return attrs.get("success") in ("false", False)
    if name == "mcp_server_connection":
        return attrs.get("status") == "failed"
    if name == "hook_execution_complete":
        value = attrs.get("num_non_blocking_error")
        if isinstance(value, int | float) and not isinstance(value, bool):
            return value > 0
        return (
            isinstance(value, str)
            and bool(NUMBER.fullmatch(value))
            and Decimal(value) > 0
        )
    return False


def _close(got: float | None, want: float | Decimal | None) -> bool:
    if got is None or want is None:
        return got is None and want is None
    return got == pytest.approx(float(want), rel=1e-9, abs=1e-5)


def _any_value(value: AttributeValue) -> dict[str, object]:
    """An attribute's value as OTLP's JSON writes it."""
    match value:
        case bool():
            return {"boolValue": value}
        case int():
            return {"intValue": str(value)}
        case float():
            return {"doubleValue": value}
        case str():
            return {"stringValue": value}
        case list():
            return {"arrayValue": {"values": [_any_value(v) for v in value]}}
        case dict():
            return {"kvlistValue": {"values": _key_values(value)}}


def _key_values(attrs: dict[str, AttributeValue]) -> list[dict[str, object]]:
    return [{"key": k, "value": _any_value(v)} for k, v in attrs.items()]


def _logs_json(
    rows: list[tuple[datetime, str, dict[str, AttributeValue]]],
) -> dict[str, object]:
    """One export of these events, as OTLP's JSON writes it."""
    tags: dict[str, AttributeValue] = {
        "session.id": "s1",
        "host.name": "host10",
        "vcs.repository.name": "luxtokens",
    }
    records = [
        {
            "timeUnixNano": str(int(at.timestamp() * 1_000_000) * 1000),
            "attributes": _key_values({"event.name": name, **tags, **attrs}),
        }
        for at, name, attrs in rows
    ]
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": records}]}]}


@pytest.mark.parametrize("bounded", [False, True], ids=["stored-before", "bounded"])
@pytest.mark.parametrize("span", list(InsightRange), ids=lambda s: s.name.lower())
async def test_every_kind_of_row_is_the_events_own(
    db: AsyncSession, span: InsightRange, bounded: bool
) -> None:
    rng = random.Random(f"{span}{bounded}")
    start = insights.range_start(span, NOON)
    rows: list[tuple[datetime, str, dict[str, AttributeValue]]] = []
    for name in KINDS:
        for n in range(400):
            at = NOON - (NOON - start) * (rng.random() * 1.2)
            sent = _attrs(rng, name, n)
            rows.append((at, name, sent))
    if bounded:
        body = json.dumps(_logs_json(rows)).encode()
        await OtlpIngestCoreService(db).export_logs(body, OtlpEncoding.JSON)
        stored = select(ClaudeEvent.time, ClaudeEvent.name, ClaudeEvent.attributes)
        rows = [(at, name, attrs) for at, name, attrs in await db.execute(stored)]
    else:
        await insert(db, *(_ev(name, at, **attrs) for at, name, attrs in rows))
    found: Insights = await read(span, NOON)
    shown = await insights.InsightsCoreService.figures(span, NOON)
    for name, (item_key, ms_key) in KINDS.items():
        inside = [(t, a) for t, k, a in rows if k == name and start <= t < NOON]
        for item in ("A", "B", "(none)"):
            own = [(t, a) for t, a in inside if (a.get(item_key) or "(none)") == item]
            times = [
                (t, ms)
                for t, a in own
                if ms_key is not None and (ms := _num(a.get(ms_key), 10**9)) is not None
            ]
            p50 = _share([m for _, m in times], "0.5")
            p90 = _share([m for _, m in times], "0.9")
            total = sum((m for _, m in times), Decimal(0))
            bad = [t for t, a in own if _failed(name, a)]
            where = (name, item)
            match name:
                case "hook_execution_complete":
                    [h] = [x for x in found.hooks if x.hook == item]
                    assert (h.runs, h.errors) == (len(own), len(bad)), where
                    assert _close(h.total_ms, total), where
                    assert _close(h.p50_ms, p50) and _close(h.p90_ms, p90), where
                    slow = [t for t, m in times if m > 30_000]
                    days: dict[datetime, list[bool]] = {}
                    for t, m in times:
                        days.setdefault(day_start(today(t)), []).append(m > 3_000)
                    slow_days = [
                        d
                        for d, over in days.items()
                        if any(over) and 10 * sum(over) >= len(over)
                    ]
                    assert (h.slow_runs, h.last_slow) == (
                        len(slow),
                        max(slow, default=None),
                    ), where
                    assert h.slow_day == max(slow_days, default=None), where
                    assert h.last_run == max((t for t, _ in times), default=None)
                    for got, key in (
                        (h.scripts, "num_hooks"),
                        (h.blocked, "num_blocking"),
                    ):
                        counts = [_num(a.get(key), 10**15) for _, a in own]
                        want = int(
                            sum((c for c in counts if c is not None), Decimal(0))
                        )
                        assert abs(got - want) <= 1, (where, key, got, want)
                    assert _close(sum(r.total_ms for r in h.repos), total), where
                case "tool_result":
                    [u] = [x for x in found.tools if x.tool == item]
                    assert (u.runs, u.failed) == (len(own), len(bad)), where
                    assert u.last_failed == max(bad, default=None), where
                    assert _close(u.total_ms, total), where
                    assert _close(u.p50_ms, p50) and _close(u.p90_ms, p90), where
                case "mcp_server_connection":
                    [m] = [x for x in found.mcp if x.item == item]
                    assert (m.count, m.failures) == (len(own), len(bad)), where
                    assert m.last_failed == max(bad, default=None), where
                case "api_request":
                    [q] = [x for x in found.latency if x.model == item]
                    first = [
                        ms
                        for _, a in own
                        if (ms := _num(a.get("ttft_ms"), 10**9)) is not None
                    ]
                    assert q.requests == len(own), where
                    assert _close(q.took_p50_ms, p50), where
                    assert _close(q.took_p90_ms, p90), where
                    assert _close(q.ttft_p50_ms, _share(first, "0.5")), where
                    assert _close(q.ttft_p90_ms, _share(first, "0.9")), where
                case "subagent_completed":
                    [s] = [x for x in found.subagents if x.agent_type == item]
                    said = [
                        c
                        for _, a in own
                        if (c := _num(a.get("total_tokens"), 10**15)) is not None
                    ]
                    mean = sum(said, Decimal(0)) / len(said) if said else None
                    assert s.runs == len(own), where
                    assert _close(s.avg_tokens, mean), where
                    assert _close(s.p50_ms, p50) and _close(s.p90_ms, p90), where
                case _:
                    tally = (
                        shown.skills
                        if name == "skill_activated"
                        else shown.compaction_kinds
                    )
                    [c2] = [x for x in tally if x.item == item]
                    assert (c2.count, c2.failures) == (len(own), len(bad)), where
    if span is InsightRange.TODAY:
        checks = await insights.InsightsCoreService.today(NOON)
        assert checks is not None
        assert thresholds.today_findings(checks) == thresholds.findings(
            found.hooks, found.tools, found.mcp, found.errors
        )


# ── 4. A retried export ──


async def test_an_export_sent_again_adds_nothing(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The row as the code before the bounds stored it (its time whole, the same key), then the
    same export through the intake."""
    request = ExportLogsServiceRequest()
    record = request.resource_logs.add().scope_logs.add().log_records.add()
    record.time_unix_nano = _nanos(30)
    record.attributes.extend(
        (
            _kv("event.name", "tool_result"),
            _kv("tool_name", "Bash"),
            _kv("duration_ms", 1234.1234567),
        )
    )
    body = request.SerializeToString()
    await _export(client, "logs", body)
    await db.execute(
        text(
            "UPDATE claude_event SET attributes ="
            " jsonb_set(attributes, '{duration_ms}', '1234.1234567')"
        )
    )
    await _export(client, "logs", body)
    assert await db.scalar(text("SELECT count(*) FROM claude_event")) == 1


# ── 5. What one export of 50,000 odd events costs ──


@pytest.mark.parametrize("n", [500, 50_000], ids=["control", "50000"])
async def test_what_one_export_of_odd_hooks_costs(db: AsyncSession, n: int) -> None:
    """Each a hook and repo of its own, every number spelled in 64 characters, each a stall."""
    await db.execute(
        text(
            "INSERT INTO claude_event (time, name, session_id, host_name, repository, model,"
            " body, attributes, series_key)"
            " SELECT CAST(:at AS timestamptz), 'hook_execution_complete', 's' || g, 'h',"
            " 'r' || g, NULL, NULL, jsonb_build_object('hook_name', 'hook' || g,"
            " 'total_duration_ms', '45000.' || repeat('1', 58),"
            " 'num_hooks', '1.' || repeat('1', 62), 'num_blocking', '1.' || repeat('1', 62),"
            " 'num_non_blocking_error', '1.' || repeat('1', 62), 'junk', repeat('x', 200)),"
            " md5(g::text) FROM generate_series(1, CAST(:n AS int)) g"
        ),
        {"at": NOON - timedelta(hours=1), "n": n},
    )
    began = time.monotonic()
    checks = await insights.InsightsCoreService.today(NOON)
    first = time.monotonic() - began
    began = time.monotonic()
    found = await read(InsightRange.MONTH, NOON)
    month = time.monotonic() - began
    assert len(found.hooks) == n
    assert checks is not None and first < 20.0 and month < 20.0, (first, month)


# ── 6. The kind of connection an MCP alert sends the reader to ──


@pytest.mark.parametrize("others", [11, 12], ids=["control-11-others", "12-others"])
async def test_the_failing_connection_is_in_the_mcp_table(
    db: AsyncSession, client: httpx.AsyncClient, others: int
) -> None:
    """Ten failures of one kind, beside `others` kinds that connected 11 times each."""
    at = datetime.now(UTC) - timedelta(minutes=5)
    name = "mcp_server_connection"
    await insert(
        db,
        *(_ev(name, at, transport_type="broken", status="failed") for _ in range(10)),
        *(
            _ev(name, at, transport_type=f"kind{k:02}", status="connected")
            for k in range(others)
            for _ in range(11)
        ),
    )
    html = (await client.get("/insights?range=24h")).text
    assert 'data-alert-key="MCP servers fail to connect"' in html
    assert "broken" in html.split('id="mcp"')[1].split("</section>")[0]
