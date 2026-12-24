"""Inputs a real exporter sends that PostgreSQL cannot store as sent (NUL, a lone surrogate, NaN), malformed OTLP/JSON, and retried or repeated points: each export is stored, de-duplicated or refused 400, never lost to a 500."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
import pytest_asyncio
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric

METRICS = "/api/v1/otlp/v1/metrics"
LOGS = "/api/v1/otlp/v1/logs"
PROTOBUF = "application/x-protobuf"
JSON = "application/json"
T0 = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
NS = 1_000_000_000


def headers(content_type: str = PROTOBUF) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.otlp.token.get_secret_value()}",
        "Content-Type": content_type,
    }


def kv(key: str, value: str | int | float | bool) -> KeyValue:
    any_value = AnyValue()
    if isinstance(value, bool):
        any_value.bool_value = value
    elif isinstance(value, int):
        any_value.int_value = value
    elif isinstance(value, float):
        any_value.double_value = value
    else:
        any_value.string_value = value
    return KeyValue(key=key, value=any_value)


def prompt_events(*prompts: str) -> ExportLogsServiceRequest:
    """`user_prompt` events, one per prompt, a second apart, as Claude Code exports them."""
    request = ExportLogsServiceRequest()
    resource_logs = request.resource_logs.add()
    resource_logs.resource.attributes.extend([kv("host.name", "host30")])
    scope = resource_logs.scope_logs.add()
    for i, prompt in enumerate(prompts):
        record = scope.log_records.add()
        record.time_unix_nano = (int(T0.timestamp()) + i) * NS
        record.body.string_value = "claude_code.user_prompt"
        record.attributes.extend(
            [
                kv("event.name", "user_prompt"),
                kv("session.id", "s-1"),
                kv("prompt", prompt),
            ]
        )
    return request


def gauge_export(*, start_ns: int, value: float = 3.0) -> ExportMetricsServiceRequest:
    """One gauge point (Claude Code's gauges carry no start time: start_time_unix_nano 0)."""
    request = ExportMetricsServiceRequest()
    rm = request.resource_metrics.add()
    rm.resource.attributes.extend([kv("host.name", "host30")])
    metric = rm.scope_metrics.add().metrics.add()
    metric.name = "claude_code.session.count"
    metric.gauge.data_points.add()
    point = metric.gauge.data_points[0]
    point.start_time_unix_nano = start_ns
    point.time_unix_nano = int(T0.timestamp()) * NS
    point.as_double = value
    point.attributes.extend([kv("session.id", "s-1")])
    return request


@pytest.fixture(autouse=True)
def fresh_limits() -> None:
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


async def events(db: AsyncSession) -> list[ClaudeEvent]:
    return list(
        (await db.scalars(select(ClaudeEvent).order_by(ClaudeEvent.time))).all()
    )


async def metrics(db: AsyncSession) -> list[ClaudeMetric]:
    return list((await db.scalars(select(ClaudeMetric))).all())


# ── Controls ───────────────────────────────────────────────────────────────────────────────────────


async def test_control_two_ordinary_prompts_are_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    r = await client.post(
        LOGS,
        content=prompt_events("fix the build", "and the tests").SerializeToString(),
        headers=headers(),
    )
    assert r.status_code == 200
    assert len(await events(db)) == 2


async def test_control_a_gauge_with_a_start_time_retried_is_stored_once(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    body = gauge_export(start_ns=(int(T0.timestamp()) - 60) * NS).SerializeToString()
    for _ in range(2):
        r = await client.post(METRICS, content=body, headers=headers())
        assert r.status_code == 200
    assert len(await metrics(db)) == 1


# ── Probes ─────────────────────────────────────────────────────────────────────────────────────────


async def test_a_prompt_holding_a_nul_character_does_not_lose_the_export(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """A prompt or tool output with U+0000 (pasted binary, a NUL-separated `find -print0`) is valid
    OTLP: the export must be stored (or that one record reported), not fail as a whole."""
    r = await client.post(
        LOGS,
        content=prompt_events(
            "fix the build", "split on \x00 please"
        ).SerializeToString(),
        headers=headers(),
    )
    assert r.status_code == 200, r.text
    assert len(await events(db)) >= 1


async def test_a_json_prompt_with_a_lone_surrogate_does_not_lose_the_export(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """JavaScript's JSON.stringify writes a string cut mid-emoji as a lone `\\ud83d` escape:
    Claude Code's http/json exporter sends it. The export must not fail as a whole."""
    body = json.dumps(
        {
            "resourceLogs": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "host.name", "value": {"stringValue": "host30"}}
                        ]
                    },
                    "scopeLogs": [
                        {
                            "logRecords": [
                                {
                                    "timeUnixNano": str(int(T0.timestamp()) * NS),
                                    "body": {"stringValue": "claude_code.user_prompt"},
                                    "attributes": [
                                        {
                                            "key": "event.name",
                                            "value": {"stringValue": "user_prompt"},
                                        },
                                        {
                                            "key": "prompt",
                                            "value": {"stringValue": "cut here \ud83d"},
                                        },
                                    ],
                                }
                            ]
                        }
                    ],
                }
            ]
        }
    )
    assert "\\ud83d" in body
    r = await client.post(LOGS, content=body.encode(), headers=headers(JSON))
    assert r.status_code == 200, r.text
    assert len(await events(db)) == 1


async def test_a_nan_attribute_does_not_lose_the_export(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """A double attribute that is NaN (a buggy exporter's 0/0) is valid OTLP."""
    request = prompt_events("fix the build")
    request.resource_logs[0].scope_logs[0].log_records[0].attributes.extend(
        [kv("cost_usd", float("nan"))]
    )
    r = await client.post(LOGS, content=request.SerializeToString(), headers=headers())
    assert r.status_code == 200, r.text
    assert len(await events(db)) == 1


async def test_a_gauge_with_no_start_time_retried_is_stored_once(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """start_time NULL: the unique index is NULLS NOT DISTINCT, so a retry must be skipped."""
    body = gauge_export(start_ns=0).SerializeToString()
    for _ in range(2):
        r = await client.post(METRICS, content=body, headers=headers())
        assert r.status_code == 200
    assert len(await metrics(db)) == 1


async def test_one_export_carrying_the_same_point_twice_is_stored_once(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    request = gauge_export(start_ns=0)
    rm = request.resource_metrics.add()
    rm.CopyFrom(request.resource_metrics[0])
    r = await client.post(
        METRICS, content=request.SerializeToString(), headers=headers()
    )
    assert r.status_code == 200, r.text
    assert len(await metrics(db)) == 1


@pytest.mark.parametrize(
    "record",
    [
        {"timeUnixNano": "1", "body": {"bytesValue": "!!not base64!!"}},
        {"timeUnixNano": "-5"},
        {"timeUnixNano": "1", "body": {"intValue": "99999999999999999999999"}},
        {"timeUnixNano": "1", "body": {"doubleValue": "not a number"}},
        {"timeUnixNano": 1.5},
        {"timeUnixNano": "1", "attributes": "not a list"},
    ],
)
async def test_a_malformed_json_record_is_400_never_500(
    client: httpx.AsyncClient, record: dict[str, object]
) -> None:
    body = json.dumps({"resourceLogs": [{"scopeLogs": [{"logRecords": [record]}]}]})
    r = await client.post(LOGS, content=body.encode(), headers=headers(JSON))
    assert r.status_code == 400, (r.status_code, r.text)


async def test_unstorable_text_is_kept_with_u_fffd_and_its_values_survive(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    request = prompt_events("split on \x00 please")
    record = request.resource_logs[0].scope_logs[0].log_records[0]
    record.attributes.extend([kv("ses\x00sion", "x"), kv("cost_usd", float("inf"))])
    r = await client.post(LOGS, content=request.SerializeToString(), headers=headers())
    assert r.status_code == 200, r.text
    [event] = await events(db)
    assert event.attributes["prompt"] == "split on � please"
    assert event.attributes["ses�sion"] == "x"
    assert event.attributes["cost_usd"] == "inf"


async def test_a_metric_name_and_column_holding_nul_are_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    request = gauge_export(start_ns=0)
    metric = request.resource_metrics[0].scope_metrics[0].metrics[0]
    metric.name = "claude_code.\x00count"
    metric.gauge.data_points[0].attributes.extend([kv("session.id", "s\x002")])
    r = await client.post(
        METRICS, content=request.SerializeToString(), headers=headers()
    )
    assert r.status_code == 200, r.text
    [row] = await metrics(db)
    assert (row.name, row.session_id) == ("claude_code.�count", "s�2")


async def test_a_nan_point_is_refused_so_no_sum_turns_nan(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    r = await client.post(
        METRICS,
        content=gauge_export(start_ns=0, value=float("nan")).SerializeToString(),
        headers=headers(),
    )
    assert r.status_code == 200, r.text
    answer = ExportMetricsServiceResponse.FromString(r.content)
    assert answer.partial_success.rejected_data_points == 1
    assert await metrics(db) == []
