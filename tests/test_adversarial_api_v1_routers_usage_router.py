"""The OTLP intake and the usage reads, attacked by a holder of the intake's token, a machine with a
bad clock, and callers with no claimed display's key: one export must not break a page's reads, the
events' rollup or the store, and only a claimed display reads usage."""

import gzip
import random
import string
import zlib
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
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric
from app.schemas.history_schema import Period
from app.services.core import history_core_service as history
from app.services.core import usage_core_service as core
from app.services.core.device_core_service import DeviceCoreService
from tests.conftest import FakeReader, claimed_device_key, signed_in_client
from tests.stalls import loop_held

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
NS = 1_000_000_000
MAC = "70:B8:F6:0D:7E:57"


def kv(key: str, value: str) -> KeyValue:
    return KeyValue(key=key, value=AnyValue(string_value=value))


def headers(*, gzipped: bool = False, kind: str = "x-protobuf") -> dict[str, str]:
    out = {
        "Authorization": f"Bearer {settings.otlp.token.get_secret_value()}",
        "Content-Type": f"application/{kind}",
    }
    if gzipped:
        out["Content-Encoding"] = "gzip"
    return out


def costs(
    points: list[tuple[datetime, float]], name: str = COST, **attrs: str
) -> bytes:
    """Delta cost points, `attrs` ("." written "__") on the resource."""
    request = ExportMetricsServiceRequest()
    rm = request.resource_metrics.add()
    rm.resource.attributes.extend(
        [kv(k.replace("__", "."), v) for k, v in attrs.items()]
    )
    metric = rm.scope_metrics.add().metrics.add()
    metric.name = name
    metric.sum.aggregation_temporality = (
        AggregationTemporality.AGGREGATION_TEMPORALITY_DELTA
    )
    for at, value in points:
        point = metric.sum.data_points.add()
        point.time_unix_nano = int(at.timestamp()) * NS
        point.as_double = value
    return request.SerializeToString()


def log(at: datetime, body: str = "b", **attrs: str) -> bytes:
    request = ExportLogsServiceRequest()
    record = request.resource_logs.add().scope_logs.add().log_records.add()
    record.time_unix_nano = int(at.timestamp()) * NS
    record.body.string_value = body
    record.attributes.extend([kv(k.replace("__", "."), v) for k, v in attrs.items()])
    return request.SerializeToString()


def noise(length: int) -> str:
    """Text that does not compress below an index's limit."""
    return "".join(
        random.Random(7).choices(string.ascii_letters + string.digits, k=length)
    )


def recent() -> datetime:
    return (datetime.now(UTC) - timedelta(seconds=30)).replace(microsecond=0)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    limiter.reset()
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())


@pytest.fixture
async def client(hosts: FakeReader) -> AsyncIterator[httpx.AsyncClient]:
    """The app on the test's own database, a 500 answered as a server answers it."""
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c
    await core.usage_core_service.close()


async def _statuses(client: httpx.AsyncClient, key: str) -> dict[str, int]:
    return {
        r: (
            await client.get(f"{API}/{r}", headers={"Authorization": f"Bearer {key}"})
        ).status_code
        for r in READS
    }


# ── Who may read ────────────────────────────────────────────────────────────────────────────────


async def test_only_a_claimed_display_reads_any_usage_route(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    key = await claimed_device_key(client, db)
    assert set((await _statuses(client, key)).values()) == {200}
    token = settings.otlp.token.get_secret_value()
    for forged in ("", "ltd_" + "x" * 43, token, key[:-1] + "!", key[:12]):
        assert set((await _statuses(client, forged)).values()) == {401}, forged[:4]
    for sent in ({}, {"X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1"}):
        for read in READS:
            assert (await client.get(f"{API}/{read}", headers=sent)).status_code == 401
    in_query = await client.get(f"{API}/overview", params={"api_key": key})
    assert in_query.status_code == 401
    # The same address registering again: a pending key.
    again = await client.post(
        "/api/v1/devices/register",
        json={
            "mac_address": MAC,
            "hardware_model": "d1001",
            "firmware_version": "test",
        },
    )
    pending = again.json()["data"]["api_key"]
    assert pending != key
    assert set((await _statuses(client, pending)).values()) == {403}
    device = (await DeviceCoreService(db).list_devices())[0]
    assert await DeviceCoreService(db).set_enabled(device.id, False)
    await db.flush()
    limiter.reset()
    assert set((await _statuses(client, key)).values()) == {403}


# ── One export against every read ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value", [2.5, 1.7e308], ids=["control", "overflow"])
@pytest.mark.parametrize("read", ["overview", "trends"])
async def test_two_huge_finite_points_do_not_break_the_spend_reads(
    client: httpx.AsyncClient, db: AsyncSession, read: str, value: float
) -> None:
    """One read a test: a failed statement aborts the transaction every read of a test shares."""
    key = await claimed_device_key(client, db)
    at = recent()
    body = costs([(at, value), (at - timedelta(seconds=1), value)], host__name="host10")
    sent = await client.post(METRICS, content=body, headers=headers())
    assert sent.status_code == 200
    answer = await client.get(
        f"{API}/{read}", headers={"Authorization": f"Bearer {key}"}
    )
    assert answer.status_code == 200


@pytest.mark.parametrize("length", [40, 1_000_000], ids=["control", "1MB"])
async def test_a_huge_repo_name_does_not_reach_every_display(
    client: httpx.AsyncClient, db: AsyncSession, length: int
) -> None:
    key = await claimed_device_key(client, db)
    body = costs([(recent(), 1.0)], vcs__repository__name="r" * length)
    sent = await client.post(METRICS, content=body, headers=headers())
    assert sent.status_code == 200
    answer = await client.get(
        f"{API}/breakdown", headers={"Authorization": f"Bearer {key}"}
    )
    assert answer.status_code == 200
    assert len(answer.content) < 100_000


@pytest.mark.parametrize("repos", [5, 5000], ids=["control", "5000"])
async def test_one_export_of_many_repos_does_not_reach_every_display_whole(
    client: httpx.AsyncClient, db: AsyncSession, repos: int
) -> None:
    key = await claimed_device_key(client, db)
    at = recent()
    body = b"".join(
        costs([(at, 1.0)], vcs__repository__name=f"repo-{n:05d}") for n in range(repos)
    )
    sent = await client.post(METRICS, content=body, headers=headers())
    assert sent.status_code == 200
    answer = await client.get(
        f"{API}/breakdown", headers={"Authorization": f"Bearer {key}"}
    )
    rows = answer.json()["data"]["rows"]
    assert len(rows) == min(repos, 50) and len(answer.content) < 100_000
    assert sum(r["usd"] for r in rows) == repos


@pytest.mark.parametrize("pre", ["90000", "1e400"], ids=["control", "1e400"])
async def test_a_huge_compaction_count_does_not_break_insights(
    client: httpx.AsyncClient, db: AsyncSession, pre: str
) -> None:
    body = log(
        recent(),
        event__name="compaction",
        session__id="s-1",
        trigger="auto",
        pre_tokens=pre,
        post_tokens="10",
    )
    assert (await client.post(LOGS, content=body, headers=headers())).status_code == 200
    async with signed_in_client(db, raise_app_exceptions=False) as web:
        answer = await web.get("/insights")
    assert answer.status_code == 200


# ── Text longer than an index row holds ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("length", [40, 6000], ids=["control", "6000"])
@pytest.mark.parametrize("field", ["session.id", "body-as-name"])
async def test_a_long_indexed_text_does_not_lose_the_export(
    client: httpx.AsyncClient, db: AsyncSession, field: str, length: int
) -> None:
    """One export holding an ordinary event and one whose indexed text is long."""
    at = recent()
    request = ExportLogsServiceRequest.FromString(
        log(at, event__name="user_prompt", session__id="s-1")
    )
    bad = (
        log(at, body=noise(length))
        if field == "body-as-name"
        else log(at, event__name="user_prompt", session__id=noise(length))
    )
    request.MergeFromString(bad)
    answer = await client.post(
        LOGS, content=request.SerializeToString(), headers=headers()
    )
    assert answer.status_code in (200, 400)
    if answer.status_code == 200:
        stored = await db.scalar(select(func.count()).select_from(ClaudeEvent))
        assert stored and stored >= 1


@pytest.mark.parametrize("length", [40, 6000], ids=["control", "6000"])
async def test_a_long_tag_does_not_stall_the_daily_rollup(
    client: httpx.AsyncClient, db: AsyncSession, length: int
) -> None:
    """The refresh inserts the partial view's rows into the materialized table, whose group
    columns TimescaleDB indexes: what the hourly policy runs, run here in the transaction."""
    at = recent()
    for body in (
        log(at, event__name="tool_result", tool_name="Bash", duration_ms="5"),
        log(at, event__name="tool_result", tool_name=noise(length), duration_ms="5"),
    ):
        sent = await client.post(LOGS, content=body, headers=headers())
        assert sent.status_code == 200
    partial, table, name = (
        await db.execute(
            text(
                "SELECT c.partial_view_schema || '.' || c.partial_view_name,"
                " h.schema_name || '.' || h.table_name, h.table_name"
                " FROM _timescaledb_catalog.continuous_agg c"
                " JOIN _timescaledb_catalog.hypertable h ON h.id = c.mat_hypertable_id"
                " WHERE c.user_view_name = 'claude_event_daily'"
            )
        )
    ).one()
    columns = ", ".join(
        f'"{c}"'
        for c in await db.scalars(
            text(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name = :t ORDER BY ordinal_position"
            ),
            {"t": name},
        )
    )
    await db.execute(
        text(f"INSERT INTO {table} ({columns}) SELECT {columns} FROM {partial}")
    )


# ── One export against the store and the process ────────────────────────────────────────────────


@pytest.mark.parametrize("weeks", [2, 300, 2500], ids=["control", "300", "2500"])
async def test_one_export_of_scattered_times_does_not_create_hundreds_of_chunks(
    client: httpx.AsyncClient, db: AsyncSession, weeks: int
) -> None:
    count = text(
        "SELECT count(*) FROM timescaledb_information.chunks"
        " WHERE hypertable_name = 'claude_metric'"
    )
    before = await db.scalar(count) or 0
    first = datetime(2030, 1, 1, tzinfo=UTC)
    body = costs([(first + timedelta(weeks=n), 1.0) for n in range(weeks)])
    answer = await client.post(METRICS, content=body, headers=headers())
    made = (await db.scalar(count) or 0) - before
    assert answer.status_code in (200, 400)
    assert made <= 10


async def _longest_stall(
    client: httpx.AsyncClient, path: str, body: bytes, kind: str
) -> tuple[int, float]:
    """The answer's status, and the longest the app held its loop answering it."""
    async with loop_held() as held:
        answer = await client.post(
            path, content=body, headers=headers(gzipped=True, kind=kind)
        )
    return answer.status_code, held.longest


@pytest.mark.parametrize("size", [100, 250_000], ids=["control", "250KB"])
async def test_a_large_resource_attribute_is_not_multiplied_by_every_point(
    client: httpx.AsyncClient, db: AsyncSession, size: int
) -> None:
    at = recent()
    raw = costs([(at - timedelta(seconds=n), 1.0) for n in range(400)], note="n" * size)
    body = gzip.compress(raw)
    status, stall = await _longest_stall(client, METRICS, body, "x-protobuf")
    stored = (
        await db.scalar(
            select(func.sum(func.length(ClaudeMetric.attributes["note"].astext)))
        )
        or 0
    )
    assert stored <= 20 * len(raw)


@pytest.mark.parametrize("count", [100, 1_300_000], ids=["control", "4MB"])
@pytest.mark.parametrize("kind", ["json", "x-protobuf"])
async def test_a_small_gzip_export_does_not_stall_the_app(
    client: httpx.AsyncClient, kind: str, count: int
) -> None:
    raw = (
        b'{"resourceMetrics":[' + b",".join([b"{}"] * count) + b"]}"
        if kind == "json"
        else b"\x0a\x00" * count
    )
    body = gzip.compress(raw)
    status, stall = await _longest_stall(client, METRICS, body, kind)
    # Far more entries than any real export: refused, and nothing else waited for it.
    assert status == (200 if count == 100 else 400)
    assert stall < 1.0


# ── A point that arrives after its day settled ──────────────────────────────────────────────────


@pytest.mark.parametrize("late", [False, True], ids=["control", "late"])
async def test_a_late_point_reaches_the_history_of_its_day(
    client: httpx.AsyncClient, late: bool
) -> None:
    now = datetime.now(UTC)
    day = history.today(now) - timedelta(days=1)
    period = Period(first=day, last=day)
    service = history.HistoryCoreService()
    if late:
        await service.facts(period, now)
    at = history.day_start(day + timedelta(days=1)) - timedelta(minutes=10)
    sent = await client.post(
        METRICS, content=costs([(at, 7.0)], host__name="h"), headers=headers()
    )
    assert sent.status_code == 200
    facts = await service.facts(period, now + timedelta(hours=1))
    assert history.totals(facts, period, {}).usd == 7.0


# ── A gzip body that is not one whole member ────────────────────────────────────────────────────


@pytest.mark.parametrize("shape", ["control", "two-members", "cut"])
async def test_a_gzip_export_is_stored_whole_or_refused(
    client: httpx.AsyncClient, db: AsyncSession, shape: str
) -> None:
    """Two exports' bytes joined are one export of both (protobuf merges repeated fields). Sent as
    two gzip members (RFC 1952 2.2: a gzip file is a series of members), or cut after the first
    half's flush, the answer must not be 200 with half of it stored."""
    at = recent()
    first = costs([(at, 1.0)], host__name="host10")
    second = costs([(at, 2.0)], host__name="host11")
    if shape == "control":
        body = gzip.compress(first + second)
    elif shape == "two-members":
        body = gzip.compress(first) + gzip.compress(second)
    else:
        packer = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
        body = packer.compress(first) + packer.flush(zlib.Z_SYNC_FLUSH)
        assert packer.compress(second) + packer.flush()  # the part that never arrives
    answer = await client.post(METRICS, content=body, headers=headers(gzipped=True))
    stored = await db.scalar(select(func.count()).select_from(ClaudeMetric))
    assert (answer.status_code, stored) in ((200, 2), (400, 0))
