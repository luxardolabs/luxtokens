"""What the intake makes of every OTLP shape: every value kind an attribute can take, gauges and
integer points, the metric shapes it cannot store, points and records with no time, and the
partial-success answer in either encoding. Driven through the intake's own routes."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
import pytest_asyncio
from google.protobuf import json_format
from google.protobuf.message import Message
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
    ExportLogsServiceResponse,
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
NS = 1_000_000_000
T0 = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
END = int(T0.timestamp()) * NS


@pytest.fixture(autouse=True)
def fresh_limits() -> None:
    """Each test starts with no token checks counted."""
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


def headers(content_type: str = PROTOBUF) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.otlp.token.get_secret_value()}",
        "Content-Type": content_type,
    }


def any_value(**kind: object) -> AnyValue:
    value = AnyValue()
    json_format.ParseDict(kind, value)
    return value


async def post(
    client: httpx.AsyncClient, path: str, message: Message
) -> httpx.Response:
    r = await client.post(path, content=message.SerializeToString(), headers=headers())
    assert r.status_code == 200, r.text
    return r


def every_kind() -> list[KeyValue]:
    return [
        KeyValue(key="s", value=any_value(stringValue="x")),
        KeyValue(key="b", value=any_value(boolValue=True)),
        KeyValue(key="i", value=any_value(intValue="7")),
        KeyValue(key="d", value=any_value(doubleValue=1.5)),
        KeyValue(key="raw", value=AnyValue(bytes_value=b"\x01\xff")),
        KeyValue(
            key="list",
            value=any_value(
                arrayValue={"values": [{"stringValue": "a"}, {}, {"intValue": "2"}]}
            ),
        ),
        KeyValue(
            key="map",
            value=any_value(
                kvlistValue={"values": [{"key": "k", "value": {"boolValue": False}}]}
            ),
        ),
        KeyValue(key="empty", value=AnyValue()),
        KeyValue(key="s", value=any_value(stringValue="later wins")),
        KeyValue(key="type", value=any_value(boolValue=True)),
    ]


async def test_gauges_integer_points_and_every_value_kind_are_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    request = ExportMetricsServiceRequest()
    gauge = request.resource_metrics.add().scope_metrics.add().metrics.add()
    gauge.name = "claude_code.active_time"
    point = gauge.gauge.data_points.add()
    point.time_unix_nano = END
    point.as_int = 42
    point.attributes.extend(every_kind())
    await post(client, METRICS, request)

    [row] = (await db.scalars(select(ClaudeMetric))).all()
    assert (row.name, row.value, row.time, row.start_time) == (
        "claude_code.active_time",
        42.0,
        T0,
        None,
    )
    assert row.attributes == {
        "s": "later wins",
        "b": True,
        "i": 7,
        "d": 1.5,
        "raw": "01ff",
        "list": ["a", 2],
        "map": {"k": False},
        "type": True,
    }
    # A bool `type` is kept as text in its column.
    assert row.type == "true"


async def test_shapes_with_no_single_value_and_untimed_points_are_a_partial_success(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    request = ExportMetricsServiceRequest()
    scope = request.resource_metrics.add().scope_metrics.add()
    gauge = scope.metrics.add()
    gauge.name = "g"
    gauge.gauge.data_points.add().as_int = 1  # no time
    gauge.gauge.data_points.add().time_unix_nano = END  # no value
    histogram = scope.metrics.add()
    histogram.name = "h"
    histogram.histogram.data_points.add()
    histogram.histogram.data_points.add()
    summary = scope.metrics.add()
    summary.name = "s"
    summary.summary.data_points.add()
    exponential = scope.metrics.add()
    exponential.name = "e"
    exponential.exponential_histogram.data_points.add()
    scope.metrics.add().name = "no data"

    r = await post(client, METRICS, request)
    answer = ExportMetricsServiceResponse.FromString(r.content)
    assert answer.partial_success.rejected_data_points == 6
    assert answer.partial_success.error_message == (
        "points with no time or no finite value, and records with no time, are not stored; "
        "histogram, exponential histogram and summary points are not stored"
    )
    assert (await db.scalars(select(ClaudeMetric))).all() == []


async def test_a_log_record_takes_its_observed_time_and_an_untimed_one_is_rejected(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    request = ExportLogsServiceRequest()
    scope = request.resource_logs.add().scope_logs.add()
    observed = scope.log_records.add()
    observed.observed_time_unix_nano = END
    observed.body.CopyFrom(
        any_value(kvlistValue={"values": [{"key": "a", "value": {"intValue": "1"}}]})
    )
    scope.log_records.add()  # no time at all
    nameless = scope.log_records.add()
    nameless.time_unix_nano = END + NS

    r = await post(client, LOGS, request)
    answer = ExportLogsServiceResponse.FromString(r.content)
    assert answer.partial_success.rejected_log_records == 1
    rows = (await db.scalars(select(ClaudeEvent).order_by(ClaudeEvent.time))).all()
    assert [(e.time, e.name, e.body) for e in rows] == [
        (T0, '{"a": 1}', '{"a": 1}'),
        (datetime(2026, 12, 4, 15, 0, 1, tzinfo=UTC), "(none)", None),
    ]


async def test_a_json_export_with_a_partial_success_is_answered_in_json(
    client: httpx.AsyncClient,
) -> None:
    request = ExportLogsServiceRequest()
    request.resource_logs.add().scope_logs.add().log_records.add()  # no time
    r = await client.post(
        LOGS, content=json_format.MessageToJson(request), headers=headers(JSON)
    )
    assert r.status_code == 200
    answer = json_format.Parse(r.text, ExportLogsServiceResponse())
    assert answer.partial_success.rejected_log_records == 1


async def test_a_json_body_that_is_not_utf8_is_400(client: httpx.AsyncClient) -> None:
    r = await client.post(METRICS, content=b"\xff\xfe", headers=headers(JSON))
    assert r.status_code == 400
