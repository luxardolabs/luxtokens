"""A protobuf export whose string carries a lone surrogate (protobufjs writes one cut mid-emoji as
WTF-8, ED A0..BF xx) is read again with U+FFFD inside its string fields only: a fixed64 time, a
varint and a double holding the same bytes elsewhere in the export are stored as sent."""

import struct
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.telemetry_model import ClaudeEvent

LOGS = "/api/v1/otlp/v1/logs"
PROTOBUF = "application/x-protobuf"
T0 = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
NS = 1_000_000_000
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

# A record time whose little-endian fixed64 starts ED A0 80 (moves T0 by under 17 ms).
TIME_NS = ((int(T0.timestamp()) * NS) >> 24 << 24) | 0x80A0ED
# A varint whose bytes are ED A0 80 01: 2101357 (e.g. a duration_ms of 35 minutes).
DURATION = 0x6D | (0x20 << 7) | (0x00 << 14) | (1 << 21)
# A cost whose little-endian double carries ED A0 80 in its mantissa bytes 3..5.
_raw = bytearray(struct.pack("<d", 0.05))
_raw[3:6] = b"\xed\xa0\x80"
COST: float = struct.unpack("<d", bytes(_raw))[0]


def headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.otlp.token.get_secret_value()}",
        "Content-Type": PROTOBUF,
    }


def kv(key: str, value: str | int | float) -> KeyValue:
    any_value = AnyValue()
    if isinstance(value, int):
        any_value.int_value = value
    elif isinstance(value, float):
        any_value.double_value = value
    else:
        any_value.string_value = value
    return KeyValue(key=key, value=any_value)


def export(second_prompt: str) -> bytes:
    """An api_request event (time, duration_ms, cost_usd) and a user_prompt event, one export."""
    request = ExportLogsServiceRequest()
    resource_logs = request.resource_logs.add()
    resource_logs.resource.attributes.extend([kv("host.name", "host30")])
    scope = resource_logs.scope_logs.add()
    api = scope.log_records.add()
    api.time_unix_nano = TIME_NS
    api.body.string_value = "claude_code.api_request"
    api.attributes.extend(
        [
            kv("event.name", "api_request"),
            kv("session.id", "s-1"),
            kv("duration_ms", DURATION),
            kv("cost_usd", COST),
        ]
    )
    prompt = scope.log_records.add()
    prompt.time_unix_nano = (int(T0.timestamp()) + 5) * NS
    prompt.body.string_value = "claude_code.user_prompt"
    prompt.attributes.extend(
        [
            kv("event.name", "user_prompt"),
            kv("session.id", "s-1"),
            kv("prompt", second_prompt),
        ]
    )
    return request.SerializeToString()


def with_lone_surrogate() -> bytes:
    """The same export as protobufjs writes it when the prompt was cut mid-emoji."""
    body = export("cut here XYZ")
    wtf8 = body.replace(b"XYZ", b"\xed\xa0\xbd")
    assert len(wtf8) == len(body)
    return wtf8


@pytest.fixture(autouse=True)
def fresh_limits() -> None:
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


async def api_request(db: AsyncSession) -> ClaudeEvent:
    return (
        await db.scalars(select(ClaudeEvent).where(ClaudeEvent.name == "api_request"))
    ).one()


def sent_time() -> datetime:
    return EPOCH + timedelta(microseconds=TIME_NS // 1000)


# ── Control ────────────────────────────────────────────────────────────────────────────────────


async def test_control_the_numbers_are_stored_as_sent_without_a_lone_surrogate(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    body = export("cut here")
    assert body.count(b"\xed\xa0\x80") == 3
    r = await client.post(LOGS, content=body, headers=headers())
    assert r.status_code == 200, r.text
    event = await api_request(db)
    assert event.time == sent_time()
    assert event.attributes["duration_ms"] == DURATION
    assert event.attributes["cost_usd"] == COST


# ── Probes ─────────────────────────────────────────────────────────────────────────────────────


async def test_a_lone_surrogate_elsewhere_in_the_export_leaves_the_record_time_alone(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    r = await client.post(LOGS, content=with_lone_surrogate(), headers=headers())
    assert r.status_code == 200, r.text
    assert (await api_request(db)).time == sent_time()


async def test_a_lone_surrogate_elsewhere_in_the_export_leaves_an_int_attribute_alone(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    r = await client.post(LOGS, content=with_lone_surrogate(), headers=headers())
    assert r.status_code == 200, r.text
    assert (await api_request(db)).attributes["duration_ms"] == DURATION


async def test_a_lone_surrogate_elsewhere_in_the_export_leaves_a_double_attribute_alone(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    r = await client.post(LOGS, content=with_lone_surrogate(), headers=headers())
    assert r.status_code == 200, r.text
    assert (await api_request(db)).attributes["cost_usd"] == COST


async def test_the_cut_prompt_is_stored_with_u_fffd_and_a_bytes_attribute_as_sent(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    request = ExportLogsServiceRequest.FromString(export("cut here XYZ"))
    record = request.resource_logs[0].scope_logs[0].log_records[0]
    record.attributes.append(
        KeyValue(key="raw", value=AnyValue(bytes_value=b"\xed\xa0\xbd"))
    )
    body = request.SerializeToString().replace(b"XYZ", b"\xed\xa0\xbd")
    r = await client.post(LOGS, content=body, headers=headers())
    assert r.status_code == 200, r.text
    assert (await api_request(db)).attributes["raw"] == "eda0bd"
    prompt = (
        await db.scalars(select(ClaudeEvent).where(ClaudeEvent.name == "user_prompt"))
    ).one()
    assert prompt.attributes["prompt"] == "cut here �"
