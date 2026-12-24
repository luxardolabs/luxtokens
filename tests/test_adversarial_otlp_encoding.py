"""Adversarial probes of the OTLP intake's Content-Type handling (LUXTOKENS-50): the token check
counts every guess whatever the representation headers, the encoding reaching the decoder is the
right one, and no header shape turns into a 500."""

import gzip
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from google.protobuf import json_format
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceResponse,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric
from tests.test_otlp_ingest import (
    JSON,
    LOGS,
    METRICS,
    PROTOBUF,
    api_request_export,
    auth,
    cost_export,
)

WRONG = "Bearer " + "y" * 40


@pytest.fixture(autouse=True)
def fresh_limits() -> None:
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


async def metric_count(db: AsyncSession) -> int:
    return len(list((await db.scalars(select(ClaudeMetric))).all()))


async def event_count(db: AsyncSession) -> int:
    return len(list((await db.scalars(select(ClaudeEvent))).all()))


# CONTROL: a protobuf export under an odd-case, padded Content-Type reaches the protobuf decoder
# (the decoder compares with `is OtlpEncoding.PROTOBUF`, so a bare str would be read as JSON).
@pytest.mark.parametrize(
    "content_type", [" APPLICATION/X-PROTOBUF ", "application/x-protobuf; foo=bar"]
)
async def test_control_odd_case_protobuf_is_stored(
    client: httpx.AsyncClient, db: AsyncSession, content_type: str
) -> None:
    r = await client.post(
        METRICS,
        content=cost_export().SerializeToString(),
        headers={**auth(), "Content-Type": content_type},
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == PROTOBUF
    assert await metric_count(db) == 1
    r = await client.post(
        LOGS,
        content=api_request_export().SerializeToString(),
        headers={**auth(), "Content-Type": content_type},
    )
    assert r.status_code == 200
    assert await event_count(db) == 1


async def test_json_logs_under_odd_case_are_stored_and_answered_in_json(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    body = json_format.MessageToJson(api_request_export()).encode()
    r = await client.post(
        LOGS, content=body, headers={**auth(), "Content-Type": "Application/Json ;x=1"}
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == JSON
    json_format.Parse(r.text, ExportLogsServiceResponse())
    assert await event_count(db) == 1


# Every guess counts, whatever its Content-Type: three wrong guesses with hostile representation
# headers spend a 3/minute limit, so a fourth with a clean Content-Type is 429.
@pytest.mark.parametrize(
    "extra",
    [
        [],  # no Content-Type at all
        [("Content-Type", "text/plain")],
        [("Content-Type", "")],
        [("Content-Type", "multipart/form-data; boundary=x")],
        [("Content-Type", "application/x-www-form-urlencoded")],
        [("Content-Type", b"application/json\xff")],
        [("Content-Type", "text/plain"), ("Content-Type", JSON)],
        [("Content-Type", PROTOBUF), ("Content-Encoding", "br")],
        [("Content-Type", "text/plain"), ("Content-Encoding", "gzip")],
    ],
)
async def test_every_guess_counts_whatever_its_content_type(
    client: httpx.AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    extra: list[tuple[str, str | bytes]],
) -> None:
    monkeypatch.setattr(settings.otlp, "rate_limit", "3/minute")
    for path in (METRICS, LOGS, METRICS):
        headers = httpx.Headers([("Authorization", WRONG), *extra])
        r = await client.post(path, content=b"\x1f\x8bzz" * 10, headers=headers)
        assert r.status_code == 401, (extra, r.status_code, r.text)
    r = await client.post(
        LOGS,
        content=api_request_export().SerializeToString(),
        headers={**auth(), "Content-Type": PROTOBUF},
    )
    assert r.status_code == 429
    assert await event_count(db) == 0


async def test_a_guess_with_a_body_over_the_limit_is_401_not_413(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings.otlp, "max_body_bytes", 1024)
    r = await client.post(
        METRICS,
        content=gzip.compress(b"\x00" * 100_000) + b"\x00" * 2048,
        headers={
            "Authorization": WRONG,
            "Content-Type": "text/html",
            "Content-Encoding": "gzip",
        },
    )
    assert r.status_code == 401


# With the right token, a hostile Content-Type is a 4xx, never a 500, and nothing is stored.
@pytest.mark.parametrize(
    "extra",
    [
        [("Content-Type", b"application/json\xff")],
        [("Content-Type", b"application/\xe9json")],
        [("Content-Type", "text/plain"), ("Content-Type", JSON)],
        [("Content-Type", ";")],
        [("Content-Type", "application/json,application/x-protobuf")],
    ],
)
async def test_a_hostile_content_type_is_415_not_500(
    client: httpx.AsyncClient, db: AsyncSession, extra: list[tuple[str, str | bytes]]
) -> None:
    headers = httpx.Headers([*auth().items(), *extra])
    r = await client.post(
        METRICS, content=cost_export().SerializeToString(), headers=headers
    )
    assert r.status_code == 415, (extra, r.status_code, r.text)
    assert await metric_count(db) == 0


# The first of two Content-Types decides, and the body is read by that decoder alone.
async def test_duplicate_content_types_use_the_first(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    headers = httpx.Headers(
        [*auth().items(), ("Content-Type", PROTOBUF), ("Content-Type", JSON)]
    )
    r = await client.post(
        METRICS, content=cost_export().SerializeToString(), headers=headers
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == PROTOBUF
    assert await metric_count(db) == 1


# A body in the other encoding than its label is a 400 and stores nothing.
@pytest.mark.parametrize("path", [METRICS, LOGS])
async def test_a_mislabelled_body_is_400(
    client: httpx.AsyncClient, db: AsyncSession, path: str
) -> None:
    message = cost_export() if path == METRICS else api_request_export()
    r = await client.post(
        path,
        content=message.SerializeToString(),
        headers={**auth(), "Content-Type": JSON},
    )
    assert r.status_code == 400
    r = await client.post(
        path,
        content=json_format.MessageToJson(message).encode(),
        headers={**auth(), "Content-Type": PROTOBUF},
    )
    assert r.status_code == 400, (path, r.status_code, r.text)
    assert await metric_count(db) == 0
    assert await event_count(db) == 0


async def test_the_token_never_reaches_an_answer(client: httpx.AsyncClient) -> None:
    secret = settings.otlp.token.get_secret_value()
    for headers in (
        {**auth(), "Content-Type": "text/plain"},
        {**auth(), "Content-Type": PROTOBUF, "Content-Encoding": "br"},
        {**auth(), "Content-Type": JSON},
    ):
        r = await client.post(METRICS, content=b"{not json", headers=headers)
        assert r.status_code in (400, 415)
        assert secret not in r.text
        assert all(secret not in v for v in r.headers.values())
