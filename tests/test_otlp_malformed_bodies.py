"""Bodies a real exporter can send that are not plain OTLP: a protobuf string carrying a lone surrogate, a
valid surrogate pair, and malformed or non-object OTLP/JSON. A storable export is stored; any other is
refused 400, never a 500 and never a false 200."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime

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
JSON = "application/json"
T0 = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
NS = 1_000_000_000


def headers(content_type: str = PROTOBUF) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.otlp.token.get_secret_value()}",
        "Content-Type": content_type,
    }


def kv(key: str, value: str) -> KeyValue:
    return KeyValue(key=key, value=AnyValue(string_value=value))


def prompt_events(*prompts: str) -> ExportLogsServiceRequest:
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


def json_prompt(prompt_json: str) -> bytes:
    """One user_prompt record as OTLP/JSON, the prompt's value spliced in as raw JSON text."""
    return (
        '{"resourceLogs":[{"scopeLogs":[{"logRecords":[{"timeUnixNano":"'
        + str(int(T0.timestamp()) * NS)
        + '","attributes":[{"key":"event.name","value":{"stringValue":"user_prompt"}},'
        + '{"key":"prompt","value":{"stringValue":'
        + prompt_json
        + "}}]}]}]}]}"
    ).encode()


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


# ── Controls ───────────────────────────────────────────────────────────────────────────────────


async def test_control_a_valid_surrogate_pair_escape_is_kept_as_the_emoji(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """JSON.stringify writes an astral emoji raw, but an exporter may escape it as a pair."""
    r = await client.post(
        LOGS, content=json_prompt('"ok \\ud83d\\ude00"'), headers=headers(JSON)
    )
    assert r.status_code == 200, r.text
    [event] = await events(db)
    assert event.attributes["prompt"] == "ok \U0001f600"


async def test_control_a_protobuf_prompt_with_an_emoji_is_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    r = await client.post(
        LOGS,
        content=prompt_events("ok \U0001f600").SerializeToString(),
        headers=headers(),
    )
    assert r.status_code == 200, r.text
    assert len(await events(db)) == 1


# ── Probes ─────────────────────────────────────────────────────────────────────────────────────


async def test_a_protobuf_prompt_with_a_lone_surrogate_does_not_lose_the_export(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """protobufjs (OTel JS's OTLP/protobuf serializer) writes a string under 40 chars with its own
    utf8.write, which encodes a lone surrogate as its 3-byte form ED A0 BD (WTF-8): the same
    cut-mid-emoji prompt the JSON fix covers, sent as http/protobuf. The fix says it is stored."""
    marker = "cut here XYZ"
    body = prompt_events("fix the build", marker).SerializeToString()
    wtf8 = body.replace(b"XYZ", b"\xed\xa0\xbd")
    assert len(wtf8) == len(body)
    r = await client.post(LOGS, content=wtf8, headers=headers())
    assert r.status_code == 200, (r.status_code, r.text)
    stored = [e.attributes["prompt"] for e in await events(db)]
    assert stored == ["fix the build", "cut here �"]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            b'{"resourceLogs":[{"scopeLogs":[{"logRecords":[{"timeUnixNano":'
            + b"1" * 5000
            + b"}]}]}]}",
            id="int-over-4300-digits",
        ),
        pytest.param(b"[]", id="top-level-array"),
        pytest.param(b'"resourceLogs"', id="top-level-string"),
        pytest.param(b"null", id="top-level-null"),
        pytest.param(b"1", id="top-level-number"),
        pytest.param(
            b'{"resourceLogs":[{"scopeLogs":[{"logRecords":[{"timeUnixNano":NaN}]}]}]}',
            id="nan-literal-time",
        ),
        pytest.param(
            b'{"resourceLogs":[{"scopeLogs":[{"logRecords":[{"timeUnixNano":Infinity}]}]}]}',
            id="infinity-literal-time",
        ),
        pytest.param(b"[" * 50000 + b"]" * 50000, id="deep-nesting"),
    ],
)
async def test_a_malformed_json_body_is_400_never_500(
    client: httpx.AsyncClient, body: bytes
) -> None:
    r = await client.post(LOGS, content=body, headers=headers(JSON))
    assert r.status_code == 400, (r.status_code, r.text[:300])
