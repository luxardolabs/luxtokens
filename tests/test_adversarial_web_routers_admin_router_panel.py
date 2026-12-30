"""Attacks on Today's live panel (`/panel`, shared with `/`): what one export to the OTLP intake, or
one slow history read, makes it answer. Every row goes in through the real intake (the token, the
decoder, the insert) and every panel comes out through the real sign-in, on the test's database."""

import asyncio
import math
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser

import httpx
import pytest
import pytest_asyncio
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.metrics.v1.metrics_pb2 import AggregationTemporality
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.crud.usage_crud import Row
from app.main import app
from app.models.enum_model import BreakdownDimension
from app.services.core import otlp_ingest_core_service as ingest
from app.services.core import usage_core_service as core
from app.services.core import usage_store_core_service as store_mod
from app.services.core.insights_core_service import InsightsCoreService
from app.services.core.usage_store_core_service import Params, StoreRead
from tests.conftest import FakeReader, signed_in_client
from tests.stalls import loop_held

COST = "claude_code.cost.usage"


@pytest.fixture(autouse=True)
def _stored_before_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """The intake refuses a value past VALUE_MAX; a store may hold one from before it did, so
    these reads meet such points as stored. The day's reads are waited for: a test's reads share
    one connection, which one cut short would break."""
    monkeypatch.setattr(core, "DAY_WAIT_S", 60.0)
    monkeypatch.setattr(ingest.decode, "VALUE_MAX", math.inf)


TOKENS = "claude_code.token.usage"
OPUS = "claude-opus-5-5"
Value = str | int | float | bool


@pytest_asyncio.fixture
async def client(
    db: AsyncSession, hosts: FakeReader
) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


def _kv(key: str, value: Value) -> KeyValue:
    held = AnyValue()
    if isinstance(value, bool):
        held.bool_value = value
    elif isinstance(value, int):
        held.int_value = value
    elif isinstance(value, float):
        held.double_value = value
    else:
        held.string_value = value
    return KeyValue(key=key, value=held)


def _nanos(seconds_ago: float) -> int:
    at = datetime.now(UTC) - timedelta(seconds=seconds_ago)
    return int(at.timestamp() * 1_000_000) * 1000


async def _export(client: httpx.AsyncClient, signal: str, body: bytes) -> None:
    assert len(body) <= settings.otlp.max_body_bytes, len(body)
    answer = await client.post(
        f"/api/v1/otlp/v1/{signal}",
        content=body,
        headers={
            "Authorization": f"Bearer {settings.otlp.token.get_secret_value()}",
            "Content-Type": "application/x-protobuf",
        },
    )
    assert answer.status_code == 200, answer.text
    assert answer.content == b"", "the intake refused a point"


async def send_points(
    client: httpx.AsyncClient, name: str, points: list[tuple[float, dict[str, Value]]]
) -> None:
    """One metrics export: each (value, attributes) a delta point of `name`, seconds ago."""
    request = ExportMetricsServiceRequest()
    metric = request.resource_metrics.add().scope_metrics.add().metrics.add()
    metric.name = name
    metric.sum.aggregation_temporality = (
        AggregationTemporality.AGGREGATION_TEMPORALITY_DELTA
    )
    at = _nanos(5)
    for i, (value, attrs) in enumerate(points):
        point = metric.sum.data_points.add()
        point.time_unix_nano = at - i * 1000
        point.as_double = value
        point.attributes.extend(_kv(k, v) for k, v in attrs.items())
    await _export(client, "metrics", request.SerializeToString())


async def send_events(
    client: httpx.AsyncClient, events: list[tuple[str, dict[str, Value]]]
) -> None:
    """One logs export: each (event name, attributes), seconds ago."""
    request = ExportLogsServiceRequest()
    scope = request.resource_logs.add().scope_logs.add()
    at = _nanos(4)
    for i, (name, attrs) in enumerate(events):
        record = scope.log_records.add()
        record.time_unix_nano = at - i * 1000
        record.attributes.extend(
            [_kv("event.name", name), *(_kv(k, v) for k, v in attrs.items())]
        )
    await _export(client, "logs", request.SerializeToString())


# ── 1. One event attribute takes the page down ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("event", "key", "value"),
    [
        ("tool_result", "duration_ms", "12.5"),
        ("tool_result", "duration_ms", "1e400"),
        ("tool_result", "duration_ms", "1e-400"),
        ("api_request", "ttft_ms", "1e-400"),
        ("hook_execution_complete", "total_duration_ms", "1e-400"),
    ],
    ids=["control-sane", "control-too-big", "tool-tiny", "ttft-tiny", "hook-tiny"],
)
async def test_one_events_tiny_time_does_not_take_today_down(
    client: httpx.AsyncClient, event: str, key: str, value: str
) -> None:
    await send_events(client, [(event, {key: value, "tool_name": "Bash"})])
    panel = await client.get("/panel")
    page = await client.get("/")
    assert (panel.status_code, page.status_code) == (200, 200)


# ── 2. Two finite cost points whose sum overflows ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("values", "shown"),
    [([1.25, 2.5], "$3.75"), ([1.7e308], "–"), ([1.7e308, 1.7e308], "–")],
    ids=["control-sane", "control-one-huge", "two-huge"],
)
async def test_two_huge_finite_costs_do_not_take_today_down(
    client: httpx.AsyncClient, values: list[float], shown: str
) -> None:
    await send_points(client, COST, [(v, {"model": OPUS}) for v in values])
    panel = await client.get("/panel")
    assert panel.status_code == 200
    assert f'<span class="stat-value">{shown}</span>' in panel.text


@pytest.mark.parametrize("huge", [False, True], ids=["control", "two-huge"])
async def test_two_huge_finite_costs_do_not_freeze_a_held_board(
    client: httpx.AsyncClient, huge: bool
) -> None:
    """A board is held; two points arrive, then a new request. The board must go on reading. It is
    asked for directly: the suite's one shared connection cannot serve a page after a failed
    statement, which production's pool can."""
    await send_points(client, COST, [(1.0, {"model": OPUS})])
    assert 'live-word">live<' in (await client.get("/panel")).text
    if huge:
        await send_points(client, COST, [(1.7e308, {"n": 1}), (1.7e308, {"n": 2})])
    await send_events(client, [("api_request", {"model": "claude-late-1"})])
    await core.usage_core_service.read_now()
    snap, stale = await core.usage_core_service.snapshot(BreakdownDimension.REPO)
    assert (stale, [r.model for r in snap.requests]) == (False, ["claude-late-1"])


# ── 3. The panel waits behind the history's reads ─────────────────────────────────────────────────

HELD_S = 8.0


@pytest.mark.parametrize("history", [False, True], ids=["control-free", "history-busy"])
async def test_busy_history_reads_do_not_hold_the_panel(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, history: bool
) -> None:
    """Two history reads in flight (Trends' and Insights' long scans; the app's own limit is two)
    and a panel refresh: its board is held already, so it should answer at once."""
    monkeypatch.setattr(store_mod, "HISTORY_PARALLEL", 2)  # the app's own value
    monkeypatch.setattr(store_mod.store, "_gates", {})
    assert (await client.get("/panel")).status_code == 200
    InsightsCoreService.forget()  # TODAY_TTL (one minute) has passed

    async def scan(_db: AsyncSession, _p: Params) -> list[Row]:
        await asyncio.sleep(HELD_S)
        return []

    slow = [
        asyncio.create_task(
            store_mod.store.query(StoreRead("long scan", scan, history=True))
        )
        for _ in range(2 if history else 0)
    ]
    await asyncio.sleep(0.2)
    began = time.monotonic()
    answer = await client.get("/panel")
    waited = time.monotonic() - began
    await asyncio.gather(*slow)
    assert answer.status_code == 200
    assert waited < core.VIEWER_WAIT_S + 1, f"the panel waited {waited:.1f} s"


# ── 4. One export's cardinality and sizes ─────────────────────────────────────────────────────────

POINTS = 10_000


@pytest.mark.parametrize("distinct", [False, True], ids=["control-one", "distinct"])
async def test_one_export_of_many_models_does_not_stall_the_app(
    client: httpx.AsyncClient, distinct: bool
) -> None:
    await send_points(
        client,
        COST,
        [
            (0.01, {"model": f"m{i}" if distinct else "m", "n": i})
            for i in range(POINTS)
        ],
    )
    began = time.monotonic()
    async with loop_held() as held:
        panel = await client.get("/panel", params={"by": "model"}, timeout=60)
    took = time.monotonic() - began
    said = f"{took:.1f} s, stalled {held.longest:.1f} s, {len(panel.content):,} bytes"
    assert panel.status_code == 200
    assert held.longest < 1.0 and len(panel.content) < 1_000_000, said


@pytest.mark.parametrize("length", [20, 1_000_000], ids=["control", "megabyte"])
async def test_a_long_repo_name_does_not_fill_the_panel(
    client: httpx.AsyncClient, length: int
) -> None:
    repo = "r" * length
    await send_points(client, COST, [(1.0, {"vcs.repository.name": repo})])
    await send_events(
        client,
        [
            ("api_request", {"vcs.repository.name": repo, "model": OPUS, "n": i})
            for i in range(3)
        ],
    )
    panel = await client.get("/panel")
    assert panel.status_code == 200
    assert len(panel.content) < 1_000_000, f"{len(panel.content):,} bytes"


@pytest.mark.parametrize("size", [20, 3_000_000], ids=["control", "three-megabytes"])
async def test_a_few_big_requests_do_not_stall_the_app(
    client: httpx.AsyncClient, size: int
) -> None:
    """Twenty api_request events, each with one long attribute the panel never shows."""
    for i in range(20):
        await send_events(
            client,
            [
                (
                    "api_request",
                    {
                        "model": OPUS,
                        "session.id": "s1",
                        "query_source": "repl_main_thread",
                        "n": i,
                        "junk": "j" * size,
                    },
                )
            ],
        )
    began = time.monotonic()
    async with loop_held() as held:
        panel = await client.get("/panel", timeout=60)
    took = time.monotonic() - began
    said = f"{took:.1f} s, stalled {held.longest:.2f} s"
    assert panel.status_code == 200
    assert held.longest < 1.0, said


# ── 5. Figures the panel gives for what the store holds ───────────────────────────────────────────


@pytest.mark.parametrize("as_text", [False, True], ids=["control-number", "text"])
async def test_a_request_whose_numbers_are_strings_shows_its_figures(
    client: httpx.AsyncClient, as_text: bool
) -> None:
    """The store's reads take a number spelled as a string; the ticker reads the same event."""
    figures: dict[str, Value] = {
        "cost_usd": 0.061,
        "input_tokens": 1000,
        "cache_read_tokens": 140_000,
        "cache_creation_tokens": 0,
        "output_tokens": 555,
    }
    if as_text:
        figures = {k: str(v) for k, v in figures.items()}
    await send_events(client, [("api_request", {"model": OPUS, **figures})])
    text = (await client.get("/panel")).text
    assert '<span class="num dim">140k</span>' in text  # the cache table counts it
    ticker = text.split('<ul class="rows ticker">')[1].split("</ul>")[0]
    assert "$0.061" in ticker and "141.0k" in ticker


@pytest.mark.parametrize("split", [True, False], ids=["control-split", "total-only"])
async def test_cache_writes_sent_as_one_total_count_in_the_hit_rate(
    client: httpx.AsyncClient, split: bool
) -> None:
    """100k read and 100k written: 50% from cache, whichever way the writes were reported."""
    attrs: dict[str, Value] = {
        "model": OPUS,
        "input_tokens": 0,
        "cache_read_tokens": 100_000,
        "cache_creation_tokens": 100_000,
    }
    if split:
        attrs["cache_creation_5m_tokens"] = 100_000
    await send_events(client, [("api_request", attrs)])
    text = (await client.get("/panel")).text
    assert "50.0% from cache" in text, text.split(" from cache")[0][-8:]


@pytest.mark.parametrize("typed", [True, False], ids=["control-typed", "untyped"])
async def test_tokens_with_no_type_are_in_tokens_today(
    client: httpx.AsyncClient, typed: bool
) -> None:
    attrs: dict[str, Value] = {"type": "input"} if typed else {}
    await send_points(client, TOKENS, [(5000.0, attrs)])
    text = (await client.get("/panel")).text
    assert '<span class="stat-value">5.0k</span>' in text


# ── 6. Held: every stored value is text on the page ───────────────────────────────────────────────


class _Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.bad: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"evil", "script"} or any(k.startswith("on") for k, _ in attrs):
            self.bad.append(f"{tag} {attrs}")
        for key, value in attrs:
            if key in {"href", "hx-get"} and not (value or "").startswith("/"):
                self.bad.append(f"{key}={value}")


@pytest.mark.parametrize("detail", ["cache", "latency", "tools", "code"])
@pytest.mark.parametrize("by", ["repo", "host", "model", "skill", "mcp", "user"])
async def test_every_stored_value_is_escaped(
    client: httpx.AsyncClient, by: str, detail: str
) -> None:
    bad = "\"'><evil onload=x>{{7*7}}</title></svg><script>x</script>"
    tags: dict[str, Value] = {
        "vcs.repository.name": bad,
        "host.name": bad,
        "model": bad,
        "session.id": "s1",
        "skill.name": bad,
        "mcp_server.name": bad,
        "user.email": bad,
        "query_source": bad,
        "effort": bad,
    }
    await send_points(client, COST, [(1.0, tags)])
    await send_points(client, "claude_code.lines_of_code.count", [(9.0, tags)])
    main: dict[str, Value] = {**tags, "query_source": "repl_main_thread"}
    sub: dict[str, Value] = {**tags, "query_source": "agent:x", "agent.name": bad}
    failed: dict[str, Value] = {
        **tags,
        "tool_name": bad,
        "success": "false",
        "duration_ms": 9,
    }
    hook: dict[str, Value] = {
        **tags,
        "hook_name": bad,
        "total_duration_ms": 900_000,
        "num_hooks": 1,
    }
    await send_events(
        client,
        [
            ("api_request", main),
            ("api_request", sub),
            *(("tool_result", {**failed, "n": i}) for i in range(60)),
            *(("hook_execution_complete", {**hook, "n": i}) for i in range(60)),
            *(("api_error", {"error": bad, "n": i}) for i in range(60)),
        ],
    )
    answer = await client.get("/panel", params={"by": by, "detail": detail})
    assert answer.status_code == 200
    assert "&lt;evil" in answer.text and 'class="alert ' in answer.text
    assert "{{7*7}}" in answer.text
    found = _Tags()
    found.feed(answer.text)
    assert found.bad == []


async def test_signed_out_the_panel_gives_no_figures(hosts: FakeReader) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        for headers in ({}, {"HX-Request": "true"}, {"X-Forwarded-For": "127.0.0.1"}):
            answer = await c.get("/panel", headers=headers)
            assert "stat-value" not in answer.text
