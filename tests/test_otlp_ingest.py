"""The OTLP intake: Claude Code's exports land in the hypertables, once each, and the answer is the
OTLP/HTTP one (an ExportServiceResponse in the request's encoding, a partial success when some
points cannot be stored, 4xx for a request the exporter must not retry)."""

import gzip
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
import pytest_asyncio
from google.protobuf import json_format
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
    ExportLogsServiceResponse,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.metrics.v1.metrics_pb2 import AggregationTemporality
from sqlalchemy import func, select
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


def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.otlp.token.get_secret_value()}"}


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


def cost_export(
    value: float = 0.42,
    *,
    at: datetime = T0,
    temporality: int = AggregationTemporality.AGGREGATION_TEMPORALITY_DELTA,
    model: str = "claude-opus-5-5",
) -> ExportMetricsServiceRequest:
    """One `claude_code.cost.usage` delta point, as Claude Code exports it."""
    request = ExportMetricsServiceRequest()
    resource_metrics = request.resource_metrics.add()
    resource_metrics.resource.attributes.extend(
        [kv("host.name", "host30"), kv("service.name", "claude-code")]
    )
    metric = resource_metrics.scope_metrics.add().metrics.add()
    metric.name = "claude_code.cost.usage"
    metric.unit = "USD"
    metric.sum.aggregation_temporality = temporality
    metric.sum.is_monotonic = True
    point = metric.sum.data_points.add()
    end = int(at.timestamp()) * NS
    point.start_time_unix_nano = end - 60 * NS
    point.time_unix_nano = end
    point.as_double = value
    point.attributes.extend(
        [
            kv("session.id", "s-1"),
            kv("model", model),
            kv("vcs.repository.name", "luxtokens"),
        ]
    )
    return request


def api_request_export(at: datetime = T0) -> ExportLogsServiceRequest:
    """One `api_request` event, as Claude Code exports it."""
    request = ExportLogsServiceRequest()
    resource_logs = request.resource_logs.add()
    resource_logs.resource.attributes.extend([kv("host.name", "host30")])
    record = resource_logs.scope_logs.add().log_records.add()
    record.time_unix_nano = int(at.timestamp()) * NS
    record.body.string_value = "claude_code.api_request"
    record.attributes.extend(
        [
            kv("event.name", "api_request"),
            kv("session.id", "s-1"),
            kv("model", "claude-opus-5-5"),
            kv("cost_usd", 0.42),
            kv("input_tokens", 1200),
            kv("success", True),
        ]
    )
    return request


@pytest.fixture(autouse=True)
def fresh_limits() -> None:
    """Each test starts with no token checks counted."""
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


async def metric_rows(db: AsyncSession) -> list[ClaudeMetric]:
    return list(
        (await db.scalars(select(ClaudeMetric).order_by(ClaudeMetric.time))).all()
    )


async def event_rows(db: AsyncSession) -> list[ClaudeEvent]:
    return list(
        (await db.scalars(select(ClaudeEvent).order_by(ClaudeEvent.time))).all()
    )


async def test_a_protobuf_metrics_export_is_stored_with_its_columns(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    r = await client.post(
        METRICS,
        content=cost_export().SerializeToString(),
        headers={**auth(), "Content-Type": PROTOBUF},
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == PROTOBUF
    answer = ExportMetricsServiceResponse.FromString(r.content)
    assert not answer.HasField("partial_success")

    [row] = await metric_rows(db)
    assert row.name == "claude_code.cost.usage"
    assert row.unit == "USD"
    assert row.value == pytest.approx(0.42)
    assert row.time == T0
    assert row.start_time == datetime(2026, 12, 4, 14, 59, tzinfo=UTC)
    assert (row.session_id, row.host_name, row.repository, row.model, row.type) == (
        "s-1",
        "host30",
        "luxtokens",
        "claude-opus-5-5",
        None,
    )
    assert row.attributes["service.name"] == "claude-code"


async def test_a_retried_export_is_stored_once(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    body = cost_export().SerializeToString()
    headers = {**auth(), "Content-Type": PROTOBUF}
    for _ in range(3):
        assert (
            await client.post(METRICS, content=body, headers=headers)
        ).status_code == 200
    assert await db.scalar(select(func.count()).select_from(ClaudeMetric)) == 1


async def test_two_series_at_one_time_are_both_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    headers = {**auth(), "Content-Type": PROTOBUF}
    for model in ("claude-opus-5-5", "claude-haiku-5-5"):
        body = cost_export(model=model).SerializeToString()
        assert (
            await client.post(METRICS, content=body, headers=headers)
        ).status_code == 200
    assert sorted(r.model or "" for r in await metric_rows(db)) == [
        "claude-haiku-5-5",
        "claude-opus-5-5",
    ]


async def test_a_json_export_is_answered_in_json(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    body = json_format.MessageToJson(cost_export(1.5))
    r = await client.post(
        METRICS,
        content=body,
        headers={**auth(), "Content-Type": f"{JSON}; charset=utf-8"},
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == JSON
    assert r.json() == {}
    [row] = await metric_rows(db)
    assert row.value == pytest.approx(1.5)


async def test_a_gzipped_export_is_inflated(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    r = await client.post(
        METRICS,
        content=gzip.compress(cost_export().SerializeToString()),
        headers={**auth(), "Content-Type": PROTOBUF, "Content-Encoding": "gzip"},
    )
    assert r.status_code == 200
    assert len(await metric_rows(db)) == 1


async def test_cumulative_points_are_a_partial_success_and_not_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    export = cost_export(
        temporality=AggregationTemporality.AGGREGATION_TEMPORALITY_CUMULATIVE
    )
    r = await client.post(
        METRICS,
        content=export.SerializeToString(),
        headers={**auth(), "Content-Type": PROTOBUF},
    )
    assert r.status_code == 200
    answer = ExportMetricsServiceResponse.FromString(r.content)
    assert answer.partial_success.rejected_data_points == 1
    assert "delta temporality" in answer.partial_success.error_message
    assert await metric_rows(db) == []


async def test_a_logs_export_is_stored_as_events(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    body = api_request_export().SerializeToString()
    headers = {**auth(), "Content-Type": PROTOBUF}
    for _ in range(2):
        r = await client.post(LOGS, content=body, headers=headers)
        assert r.status_code == 200
        assert not ExportLogsServiceResponse.FromString(r.content).HasField(
            "partial_success"
        )

    [row] = await event_rows(db)
    assert row.name == "api_request"
    assert row.body == "claude_code.api_request"
    assert row.time == T0
    assert (row.session_id, row.host_name, row.model) == (
        "s-1",
        "host30",
        "claude-opus-5-5",
    )
    assert row.attributes["cost_usd"] == pytest.approx(0.42)
    assert row.attributes["input_tokens"] == 1200
    assert row.attributes["success"] is True


@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer wrong-token-of-sufficient-length-000000", "Basic abc", "Bearer"],
)
async def test_an_export_without_the_token_is_refused_and_stores_nothing(
    client: httpx.AsyncClient, db: AsyncSession, authorization: str | None
) -> None:
    headers = {"Content-Type": PROTOBUF}
    if authorization is not None:
        headers["Authorization"] = authorization
    for path, body in (
        (METRICS, cost_export().SerializeToString()),
        (LOGS, api_request_export().SerializeToString()),
    ):
        r = await client.post(path, content=body, headers=headers)
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == "Bearer"
    assert await metric_rows(db) == []
    assert await event_rows(db) == []


async def test_an_unknown_content_type_is_415(client: httpx.AsyncClient) -> None:
    r = await client.post(
        METRICS, content=b"x", headers={**auth(), "Content-Type": "text/plain"}
    )
    assert r.status_code == 415


@pytest.mark.parametrize("path", [METRICS, LOGS])
async def test_a_wrong_token_with_an_unknown_content_type_is_401_not_415(
    client: httpx.AsyncClient, path: str
) -> None:
    """The token is checked before the Content-Type, so a guess sent with any Content-Type
    is refused by the rate-limited token check and counted."""
    r = await client.post(
        path,
        content=b"x",
        headers={
            "Authorization": "Bearer wrong-token-of-sufficient-length-000000",
            "Content-Type": "text/plain",
        },
    )
    assert r.status_code == 401


@pytest.mark.parametrize(
    ("content_type", "answered"),
    [("Application/JSON; charset=utf-8", JSON), (" APPLICATION/X-PROTOBUF ", PROTOBUF)],
)
async def test_the_content_type_is_matched_without_case_or_parameters(
    client: httpx.AsyncClient, content_type: str, answered: str
) -> None:
    body = b"{}" if answered == JSON else cost_export().SerializeToString()
    r = await client.post(
        METRICS, content=body, headers={**auth(), "Content-Type": content_type}
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == answered


async def test_an_unknown_content_encoding_is_415(client: httpx.AsyncClient) -> None:
    r = await client.post(
        METRICS,
        content=b"x",
        headers={**auth(), "Content-Type": PROTOBUF, "Content-Encoding": "br"},
    )
    assert r.status_code == 415


async def test_a_body_that_is_not_otlp_is_400(client: httpx.AsyncClient) -> None:
    for content_type, body in ((PROTOBUF, b"\xff\xff\xff"), (JSON, b"{not json")):
        r = await client.post(
            LOGS, content=body, headers={**auth(), "Content-Type": content_type}
        )
        assert r.status_code == 400


async def test_a_corrupt_gzip_body_is_400(client: httpx.AsyncClient) -> None:
    r = await client.post(
        METRICS,
        content=b"\x1f\x8b not gzip",
        headers={**auth(), "Content-Type": PROTOBUF, "Content-Encoding": "gzip"},
    )
    assert r.status_code == 400


async def test_a_body_over_the_limit_is_413_before_and_after_inflating(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings.otlp, "max_body_bytes", 64 * 1024)
    big = b"\x00" * (64 * 1024 + 1)
    r = await client.post(
        METRICS, content=big, headers={**auth(), "Content-Type": PROTOBUF}
    )
    assert r.status_code == 413
    bomb = gzip.compress(b"\x00" * (1024 * 1024))
    assert len(bomb) < 64 * 1024
    r = await client.post(
        METRICS,
        content=bomb,
        headers={**auth(), "Content-Type": PROTOBUF, "Content-Encoding": "gzip"},
    )
    assert r.status_code == 413


async def test_guessing_the_token_is_refused_429_once_the_limit_is_spent(
    client: httpx.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings.otlp, "rate_limit", "3/minute")
    guess = {"Authorization": "Bearer " + "x" * 40, "Content-Type": PROTOBUF}
    body = cost_export().SerializeToString()
    for _ in range(3):
        assert (
            await client.post(METRICS, content=body, headers=guess)
        ).status_code == 401
    r = await client.post(METRICS, content=body, headers=guess)
    assert r.status_code == 429
    assert r.json()["error"] == "TOO_MANY_REQUESTS"
    # The right token is refused too until the window passes: the limit counts the client.
    r = await client.post(
        METRICS, content=body, headers={**auth(), "Content-Type": PROTOBUF}
    )
    assert r.status_code == 429
    assert await metric_rows(db) == []


async def test_control_exports_within_the_limit_are_all_stored(
    client: httpx.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings.otlp, "rate_limit", "3/minute")
    headers = {**auth(), "Content-Type": PROTOBUF}
    for minute in range(3):
        at = T0.replace(minute=minute)
        body = cost_export(at=at).SerializeToString()
        assert (
            await client.post(METRICS, content=body, headers=headers)
        ).status_code == 200
    assert len(await metric_rows(db)) == 3


async def test_api_errors_are_the_one_error_model(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/otlp/v1/nowhere")
    assert r.status_code == 404
    assert r.json()["error"] == "NOT_FOUND"
    r = await client.get(METRICS, headers=auth())
    assert r.status_code == 405
    assert r.json()["error"] == "METHOD_NOT_ALLOWED"
    assert set(r.json()) == {"error", "message", "errors", "request_id"}
