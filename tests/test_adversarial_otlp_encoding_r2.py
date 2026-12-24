"""Adversarial probes of the OTLP intake's Content-Type wiring, round 2 (LUXTOKENS-50): the
OpenAPI contract, the logs route for every shape round 1 tried only on metrics, the answer's media
type per path, the rate-limit bucket the two routes share, and methods other than POST."""

import json
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceResponse,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceResponse,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.api.deps import otlp_encoding
from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.enum_model import OtlpEncoding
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

WRONG = "Bearer " + "z" * 40
REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def fresh_limits() -> None:
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


def body_for(path: str) -> bytes:
    message = cost_export() if path == METRICS else api_request_export()
    return message.SerializeToString()


def bare_request(content_type: str | None) -> Request:
    headers = (
        []
        if content_type is None
        else [(b"content-type", content_type.encode("latin-1"))]
    )
    return Request({"type": "http", "method": "POST", "path": "/", "headers": headers})


# CONTROL: a protobuf logs export is stored and answered as a protobuf ExportLogsServiceResponse.
async def test_control_protobuf_logs_are_stored_and_answered_in_protobuf(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    r = await client.post(
        LOGS, content=body_for(LOGS), headers={**auth(), "Content-Type": PROTOBUF}
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == PROTOBUF
    ExportLogsServiceResponse.FromString(r.content)
    assert len(list((await db.scalars(select(ClaudeEvent))).all())) == 1


# The dependency hands the handler exactly the enum's values, and each converts to its member.
@pytest.mark.parametrize(
    ("content_type", "member"),
    [
        ("application/x-protobuf", OtlpEncoding.PROTOBUF),
        ("Application/X-Protobuf; charset=x", OtlpEncoding.PROTOBUF),
        ("  application/json\t", OtlpEncoding.JSON),
        ("APPLICATION/JSON;", OtlpEncoding.JSON),
    ],
)
def test_the_dependency_value_converts_to_the_member(
    content_type: str, member: OtlpEncoding
) -> None:
    value = otlp_encoding(bare_request(content_type))
    assert type(value) is str
    assert OtlpEncoding(value) is member


@pytest.mark.parametrize(
    "content_type",
    [
        None,
        "",
        "application/x-protobuf2",
        "application/jsonx",
        "application/x-protobuf,json",
        "application/ json",
        "application\x00/json",
    ],
)
def test_near_misses_are_415(content_type: str | None) -> None:
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as e:
        otlp_encoding(bare_request(content_type))
    assert e.value.status_code == 415


# The routes' OpenAPI is what the committed spec holds: the dependency's type change reaches no
# parameter, body or response of the contract. (openapi/v1.json still lists the header parameters
# 578c1ab removed, before this change.)
@pytest.mark.parametrize("spec", ["openapi.json"])
@pytest.mark.parametrize("path", [METRICS, LOGS])
def test_the_routes_openapi_is_unchanged(spec: str, path: str) -> None:
    committed = json.loads((REPO / spec).read_text(encoding="utf-8"))["paths"][path]
    generated = app.openapi()["paths"][path]
    assert json.loads(json.dumps(generated, sort_keys=True)) == committed


# The logs route, for each shape round 1 tried on metrics only.
@pytest.mark.parametrize(
    "content_type", ["text/plain", "", "multipart/form-data; boundary=x"]
)
async def test_logs_unknown_content_type_with_the_token_is_415_and_stores_nothing(
    client: httpx.AsyncClient, db: AsyncSession, content_type: str
) -> None:
    r = await client.post(
        LOGS, content=body_for(LOGS), headers={**auth(), "Content-Type": content_type}
    )
    assert r.status_code == 415
    assert set(r.json()) == {"error", "message", "errors", "request_id"}
    assert list((await db.scalars(select(ClaudeEvent))).all()) == []


@pytest.mark.parametrize(
    ("path", "content_type", "answered"),
    [
        (METRICS, "application/json; charset=utf-8", JSON),
        (LOGS, "application/json; charset=utf-8", JSON),
        (METRICS, "Application/X-Protobuf", PROTOBUF),
        (LOGS, "Application/X-Protobuf", PROTOBUF),
    ],
)
async def test_each_route_answers_in_the_request_encoding(
    client: httpx.AsyncClient, path: str, content_type: str, answered: str
) -> None:
    body = b"{}" if answered == JSON else body_for(path)
    r = await client.post(
        path, content=body, headers={**auth(), "Content-Type": content_type}
    )
    assert r.status_code == 200
    assert r.headers["content-type"] == answered
    if answered == PROTOBUF:
        parser = (
            ExportMetricsServiceResponse
            if path == METRICS
            else ExportLogsServiceResponse
        )
        parser.FromString(r.content)
    else:
        assert isinstance(r.json(), dict)


# One bucket: guesses spread across both routes are counted together, so a guesser gains nothing
# by alternating routes; a 415 with the right token counts too.
async def test_both_routes_share_one_bucket(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings.otlp, "rate_limit", "3/minute")
    guess = {"Authorization": WRONG, "Content-Type": PROTOBUF}
    assert (await client.post(METRICS, content=b"x", headers=guess)).status_code == 401
    assert (await client.post(LOGS, content=b"x", headers=guess)).status_code == 401
    r = await client.post(
        LOGS, content=b"x", headers={**auth(), "Content-Type": "text/plain"}
    )
    assert r.status_code == 415
    assert (await client.post(METRICS, content=b"x", headers=guess)).status_code == 429
    assert (await client.post(LOGS, content=b"x", headers=guess)).status_code == 429


# Other methods are 405 in the one error model, with or without a token, and store nothing.
@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "PATCH"])
@pytest.mark.parametrize("path", [METRICS, LOGS])
async def test_other_methods_are_405(
    client: httpx.AsyncClient, db: AsyncSession, method: str, path: str
) -> None:
    for headers in ({**auth(), "Content-Type": PROTOBUF}, {"Authorization": WRONG}):
        r = await client.request(method, path, content=body_for(path), headers=headers)
        assert r.status_code == 405
        assert r.json()["error"] == "METHOD_NOT_ALLOWED"
        assert settings.otlp.token.get_secret_value() not in r.text
    assert list((await db.scalars(select(ClaudeMetric))).all()) == []
    assert list((await db.scalars(select(ClaudeEvent))).all()) == []


@pytest.mark.parametrize("method", ["HEAD", "OPTIONS"])
@pytest.mark.parametrize("path", [METRICS, LOGS])
async def test_head_and_options_are_not_a_500(
    client: httpx.AsyncClient, method: str, path: str
) -> None:
    r = await client.request(method, path, headers={**auth(), "Content-Type": PROTOBUF})
    assert r.status_code in (200, 204, 405)
    assert r.status_code < 500
