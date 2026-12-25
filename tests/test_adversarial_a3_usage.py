"""The OTLP intake and the usage reads, by a caller with no display key and by a holder of the
intake's token: what one export makes the store, the loop and every display hold."""

import gzip
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.metrics.v1.metrics_pb2 import AggregationTemporality
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import Row
from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.telemetry_model import ClaudeMetric
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, claimed_device_key
from tests.stalls import loop_held
from tests.test_usage_fits_the_display import LIMITS

METRICS = "/api/v1/otlp/v1/metrics"
LOGS = "/api/v1/otlp/v1/logs"
API = "/api/v1/usage"
READS = (
    "overview",
    "sessions",
    "insights",
    "requests",
    "breakdown",
    "hosts",
    "today",
    "trends",
)
COST = "claude_code.cost.usage"
LINES = "claude_code.lines_of_code.count"
NS = 1_000_000_000


def kv(key: str, value: str | list[str]) -> KeyValue:
    if isinstance(value, str):
        return KeyValue(key=key, value=AnyValue(string_value=value))
    out = KeyValue(key=key)
    for v in value:
        out.value.array_value.values.add().string_value = v
    return out


def intake() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.otlp.token.get_secret_value()}",
        "Content-Type": "application/x-protobuf",
        "Content-Encoding": "gzip",
    }


def metric(
    at: datetime,
    each: list[dict[str, str | list[str]]],
    *,
    name: str = COST,
    unit: str = "USD",
) -> bytes:
    """One export of one metric: a point of 1.0 per entry of `each`, a microsecond apart."""
    request = ExportMetricsServiceRequest()
    m = request.resource_metrics.add().scope_metrics.add().metrics.add()
    m.name, m.unit = name, unit
    m.sum.aggregation_temporality = AggregationTemporality.AGGREGATION_TEMPORALITY_DELTA
    for i, attrs in enumerate(each):
        point = m.sum.data_points.add()
        point.time_unix_nano = int(at.timestamp()) * NS + i * 1000
        point.as_double = 1.0
        point.attributes.extend([kv(k, v) for k, v in attrs.items()])
    return request.SerializeToString()


def logs(
    at: datetime,
    each: list[dict[str, str | list[str]]],
    resource: dict[str, str | list[str]] | None = None,
) -> bytes:
    request = ExportLogsServiceRequest()
    rl = request.resource_logs.add()
    rl.resource.attributes.extend([kv(k, v) for k, v in (resource or {}).items()])
    scope = rl.scope_logs.add()
    for i, attrs in enumerate(each):
        record = scope.log_records.add()
        record.time_unix_nano = int(at.timestamp()) * NS + i * 1000
        record.attributes.extend([kv(k, v) for k, v in attrs.items()])
    return request.SerializeToString()


def recent() -> datetime:
    return (datetime.now(UTC) - timedelta(seconds=30)).replace(microsecond=0)


@pytest.fixture(autouse=True)
def _fresh() -> None:
    limiter.reset()


@pytest.fixture
async def client(hosts: FakeReader) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c
    await core.usage_core_service.close()


async def send(client: httpx.AsyncClient, path: str, body: bytes) -> int:
    answer = await client.post(path, content=gzip.compress(body), headers=intake())
    return answer.status_code


async def read(
    client: httpx.AsyncClient, key: str, route: str, **params: str
) -> httpx.Response:
    answer = await client.get(
        f"{API}/{route}", params=params, headers={"Authorization": f"Bearer {key}"}
    )
    assert answer.status_code == 200, answer.text[:300]
    return answer


# ── Who may read, and who may write ─────────────────────────────────────────────────────────────


async def test_no_caller_without_a_claimed_key_reads_or_writes(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    key = await claimed_device_key(client, db)
    other = await client.post(
        "/api/v1/devices/register",
        json={
            "mac_address": "70:B8:F6:0D:7E:58",
            "hardware_model": "d1001",
            "firmware_version": "test",
        },
    )
    unclaimed = other.json()["data"]["api_key"]
    token = settings.otlp.token.get_secret_value()
    callers = {
        "none": ({}, 401),
        "empty": ({"Authorization": "Bearer "}, 401),
        "basic": ({"Authorization": f"Basic {key}"}, 401),
        "prefix": ({"Authorization": f"Bearer {key[:12]}{'A' * (len(key) - 12)}"}, 401),
        "otlp token": ({"Authorization": f"Bearer {token}"}, 401),
        "unclaimed": ({"Authorization": f"Bearer {unclaimed}"}, 403),
        "claimed": ({"Authorization": f"Bearer {key}"}, 200),
    }
    for who, (sent, status) in callers.items():
        limiter.reset()
        for route in READS:
            answer = await client.get(f"{API}/{route}", headers=sent)
            assert answer.status_code == status, (who, route)
    for path in (METRICS, LOGS):
        for value in ("", f"Bearer {key}", f"Basic {token}", f"Bearer {token}x"):
            answer = await client.post(
                path, content=b"", headers={**intake(), "Authorization": value}
            )
            assert answer.status_code == 401, (path, value[:7])


# ── One export multiplied by its points ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("size", [3, 100_000], ids=["control", "100KB"])
async def test_a_large_unit_is_not_multiplied_by_every_point(
    client: httpx.AsyncClient, db: AsyncSession, size: int
) -> None:
    """Every row holds its unit: 500 whole copies of a 100 KB one would be 50 MB from a 100 KB
    body, past the 32 MB one export's rows may hold."""
    body = metric(recent(), [{}] * 500, unit="u" * size)
    assert await send(client, METRICS, body) == 200
    held = await db.scalar(select(func.sum(func.length(ClaudeMetric.unit)))) or 0
    assert held <= 32 * 1024 * 1024


@pytest.mark.parametrize("size", [3, 1_000_000], ids=["control", "1MB"])
async def test_a_large_metric_name_does_not_hold_a_decoder(
    client: httpx.AsyncClient, size: int
) -> None:
    """The name is cleaned and hashed once, not again for each of its 1,000 points."""
    body = metric(recent(), [{}] * 1000, name="n" * size)
    began = time.process_time()
    assert await send(client, METRICS, body) == 200
    assert time.process_time() - began < 1.5


# ── A tag that is not a string ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("shape", ["string", "array"])
@pytest.mark.parametrize("route", ["overview", "today"])
async def test_a_tag_sent_as_an_array_is_bounded_as_a_string_is(
    client: httpx.AsyncClient, db: AsyncSession, route: str, shape: str
) -> None:
    """The same 200 KB value as a string (control: cut to 512 bytes) and as a one-item array."""
    key = await claimed_device_key(client, db)
    long = "x" * 200_000
    value: str | list[str] = long if shape == "string" else [long]
    if route == "overview":
        sent = await send(client, METRICS, metric(recent(), [{"query_source": value}]))
    else:
        sent = await send(
            client,
            LOGS,
            logs(recent(), [{"event.name": "tool_result", "tool_name": value}]),
        )
    assert sent == 200
    answer = await read(client, key, route)
    assert len(answer.content) <= LIMITS[route]


# ── Many values of one tag ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("count", [5, 2000], ids=["control", "2000"])
@pytest.mark.parametrize("what", ["share", "tools", "code", "latency", "sessions"])
async def test_one_export_of_many_values_leaves_every_answer_readable(
    client: httpx.AsyncClient, db: AsyncSession, what: str, count: int
) -> None:
    """The display refuses an answer past its buffer (fetch_*.yaml), so its screen stops."""
    key = await claimed_device_key(client, db)
    at, n = recent(), range(count)
    route = {"share": "overview", "sessions": "sessions"}.get(what, "today")
    if what == "share":
        body = metric(at, [{"query_source": f"source-{i}"} for i in n])
    elif what == "sessions":
        body = metric(at, [{"session.id": f"session-{i}"} for i in n])
    elif what == "code":
        body = metric(at, [{"vcs.repository.name": f"repo-{i}"} for i in n], name=LINES)
    elif what == "tools":
        body = logs(
            at, [{"event.name": "tool_result", "tool_name": f"t-{i}"} for i in n]
        )
    else:
        body = logs(
            at,
            [
                {"event.name": "api_request", "model": f"m-{i}", "duration_ms": "5"}
                for i in n
            ],
        )
    path = LOGS if what in ("tools", "latency") else METRICS
    assert await send(client, path, body) == 200
    answer = await read(client, key, route)
    assert len(answer.content) <= LIMITS[route]


# ── What the live board reads whole ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("exports", "size"),
    [(6, 2), (3, 20_000), (4, 20_000), (6, 20_000)],
    ids=["control", "3x100KB", "4x100KB", "6x100KB"],
)
async def test_stored_requests_do_not_hold_the_loop_at_every_board_read(
    client: httpx.AsyncClient, db: AsyncSession, exports: int, size: int
) -> None:
    """A few exports, each within the intake's bounds (300 requests, one resource attribute, a list): the
    board's context read takes every api_request of 15 minutes with all its attributes and
    parses them on the event loop, every 15 seconds."""
    key = await claimed_device_key(client, db)
    for n in range(exports):
        body = logs(
            recent() - timedelta(seconds=n),
            [
                {
                    "event.name": "api_request",
                    "session.id": "s",
                    "query_source": "repl_main_thread",
                }
            ]
            * 300,
            {"note": ["a"] * size},
        )
        assert await send(client, LOGS, body) == 200
    async with loop_held() as held:
        await read(client, key, "overview")
    assert held.longest < 1.0


# ── Figures ─────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("asked", [25, 100])
async def test_requests_answers_as_many_as_its_limit(
    client: httpx.AsyncClient, db: AsyncSession, asked: int
) -> None:
    """docs/API.md: `limit` 1-100. A hundred requests in the last minute."""
    key = await claimed_device_key(client, db)
    each: list[dict[str, str | list[str]]] = [
        {"event.name": "api_request", "n": str(i)} for i in range(100)
    ]
    assert await send(client, LOGS, logs(recent(), each)) == 200
    answer = await read(client, key, "requests", limit=str(asked))
    assert len(answer.json()["data"]["requests"]) == asked


@pytest.mark.parametrize("hours", [23, 25], ids=["control", "25h"])
async def test_a_session_s_cost_so_far_counts_its_first_day(
    client: httpx.AsyncClient, db: AsyncSession, hours: int
) -> None:
    """A session left open over a day: its cost is every delta the store holds for it."""
    key = await claimed_device_key(client, db)
    for at in (recent() - timedelta(hours=hours), recent()):
        body = metric(at, [{"session.id": "s-1"}] * 5)
        assert await send(client, METRICS, body) == 200
    answer = await read(client, key, "sessions")
    assert [s["usd"] for s in answer.json()["data"]["sessions"]] == [10.0]


# ── A host that went off ────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("minutes", [14, 16], ids=["reporting", "off"])
@pytest.mark.parametrize("sort", ["name", "cpu", "mem"])
@pytest.mark.parametrize("span", ["1h", "24h"])
async def test_a_host_silent_for_15_minutes_is_off_in_every_answer(
    client: httpx.AsyncClient,
    db: AsyncSession,
    hosts: FakeReader,
    minutes: int,
    sort: str,
    span: str,
) -> None:
    key = await claimed_device_key(client, db)
    name = settings.metric_hosts[0]
    at = datetime.now(UTC) - timedelta(minutes=minutes)

    def row(measurement: str, field: str, value: float) -> Row:
        return {
            "_time": at,
            "host": name,
            "_measurement": measurement,
            "_field": field,
            "_value": value,
        }

    hosts.answer(core.Q_HOST_CPU, [row("cpu", "usage_user", 50.0)])
    hosts.answer(
        core.Q_HOST_MEM, [row("mem", "used_percent", 40.0), row("mem", "cached", 25.0)]
    )
    hosts.answer(
        core.Q_HOST_NOW,
        [
            row("cpu", "usage_user", 50.0),
            row("system", "n_cpus", 8),
            row("mem", "used", 40),
            row("mem", "total", 100),
        ],
    )
    found = (await read(client, key, "hosts", sort=sort, span=span)).json()["data"]
    host = next(h for h in found["hosts"] if h["host"] == name)
    on = minutes < 15
    assert host["reporting"] is on
    assert (host["cores"], host["mem_used_bytes"], host["mem_total_bytes"]) == (
        (8, 40, 100) if on else (None, None, None)
    )
    # What it sent before it went off stays charted, against the total it had.
    assert [v for v in host["mem"]["cache"]["values"] if v is not None] == [25.0]
    assert [v for v in host["cpu"]["user"]["values"] if v is not None] == [50.0]
