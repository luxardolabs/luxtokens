"""Dirty numbers and weird 200 answers never turn the page into a 500: JSON Python will not
hold, NaN / Infinity, huge gauges and
+Inf sums, rows without a usable time, broken encodings and bodies from a proxy, and a redirect
that must not carry the token. Each case has a control."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import InfluxReader
from app.core.config import settings
from app.models.enum_model import HostSpan
from app.services.core import usage_core_service as core
from tests.canned_rows import seed
from tests.conftest import NOW, PROBE_FLUX, FakeReader, signed_in_client
from tests.test_cache_and_context import ROW
from tests.test_shared_cache_read import REPO, _reset


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    # raise_app_exceptions=False: the test sees the status the browser would (a 500), not the
    # exception, so every case asserts the same thing: the panel answers 200.
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


def _attrs_row(raw: str) -> dict[str, object]:
    """One api_request row whose attributes field is `raw`, as stored (a JSON string)."""
    return {
        "_time": NOW - timedelta(minutes=1),
        "host.name": "host10.example.net",
        "_value": raw,
    }


GOOD = (
    '{"model": "claude-opus-5-5", "cost_usd": 0.06, "output_tokens": 555,'
    ' "duration_ms": 6106, "input_tokens": %s, "cache_read_tokens": 140000,'
    ' "cache_creation_tokens": 3000}'
)

# Each is JSON that Python's json.loads either accepts or rejects with something other than
# JSONDecodeError: one such row in the last hour of api_request events.
DIRTY = {
    # Valid JSON (RFC 8259 sets no limit on a number's digits): json.loads raises ValueError
    # ("Exceeds the limit (4300 digits)"), not JSONDecodeError, so _attrs does not catch it.
    "5000-digit-int": GOOD % ("1" * 5000),
    # Valid JSON: json.loads raises RecursionError.
    "deep-nesting": '{"model": "x", "deep": ' + "[" * 100_000 + "]" * 100_000 + "}",
    # Valid JSON grammar, out of float range: inf, and _int(inf) raises OverflowError.
    "1e400": GOOD % "1e400",
    # Not JSON, but Python's json.loads accepts it: _int(nan) raises ValueError.
    "NaN": GOOD % "NaN",
    # Parses and validates; the template's ktokens (int / 1000) raises OverflowError.
    "400-digit-int": GOOD % ("9" * 400),
}


@pytest.mark.parametrize("name", list(DIRTY))
async def test_a_dirty_api_request_row_is_not_a_500(
    client: httpx.AsyncClient, reader: FakeReader, name: str
) -> None:
    seed(reader)
    reader.answer(core.Q_REQUESTS, [_attrs_row(DIRTY[name])])
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200, f"{name}: {r.status_code}"


async def test_control_a_clean_api_request_row_renders(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    reader.answer(core.Q_REQUESTS, [_attrs_row(GOOD % "2")])
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    assert "$0.060" in r.text


async def test_control_a_not_json_row_is_dropped(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    reader.answer(core.Q_REQUESTS, [_attrs_row("not json {")])
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200


async def test_a_dirty_row_with_a_held_snapshot_shows_it_stale(
    reader: FakeReader,
) -> None:
    """Even with a good snapshot held, the dirty row is not an InfluxDB error, so snapshot()
    raises instead of showing the last snapshot."""
    seed(reader)
    held, _ = await core.usage_core_service.snapshot(REPO, now=NOW)
    reader.answer(
        core.Q_CONTEXTS, [_attrs_row(DIRTY["5000-digit-int"]) | {"session.id": "s1"}]
    )
    snap, _ = await core.usage_core_service.snapshot(REPO, now=NOW)
    assert snap.spend == held.spend


# --- a cost gauge point large enough that a percent overflows ---------------------------------


@pytest.mark.parametrize("usd", [1e307, 1e6], ids=["1e307", "control-1e6"])
async def test_a_huge_cost_point_is_not_a_500(
    client: httpx.AsyncClient, reader: FakeReader, usd: float
) -> None:
    """_percent(1e307, 1e307) = 100 * 1e307 / 1e307 = inf; the template's `| round(0) | int`
    raises OverflowError (Jinja's int filter catches only TypeError/ValueError)."""
    seed(reader)
    reader.answer(core.Q_SHARE, [{"query_source": "main", "_value": usd}])
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200, r.status_code


# --- the real reader on a weird 200 answer (or a broken one) from a proxy -----------------------


async def _raw(response: bytes) -> AsyncIterator[str]:
    """A raw TCP server answering every request with exactly `response`, then closing."""

    async def handle(rd: asyncio.StreamReader, wr: asyncio.StreamWriter) -> None:
        try:
            head = await rd.readuntil(b"\r\n\r\n")
            length = 0
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1])
            await rd.readexactly(length)
            wr.write(response)
            await wr.drain()
        except ConnectionError, asyncio.IncompleteReadError:
            pass
        finally:
            wr.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.close()
        await server.wait_closed()


def _http(body: bytes, *headers: bytes, length: int | None = None) -> bytes:
    n = len(body) if length is None else length
    return (
        b"HTTP/1.1 200 OK\r\nContent-Type: text/csv\r\n"
        + b"".join(h + b"\r\n" for h in headers)
        + b"Content-Length: "
        + str(n).encode()
        + b"\r\nConnection: close\r\n\r\n"
        + body
    )


CSV = (
    b"#datatype,string,long,dateTime:RFC3339,double,string\r\n"
    b"#group,false,false,false,false,true\r\n"
    b"#default,_result,,,,\r\n"
    b",result,table,_time,_value,model\r\n"
    b",,0,2026-11-20T21:00:00Z,1.5,claude-opus-5-5\r\n\r\n"
)

ANSWERS = {
    "control-good-csv": _http(CSV),
    "gzip-garbage": _http(b"not gzip at all", b"Content-Encoding: gzip"),
    "deflate-garbage": _http(b"not deflate", b"Content-Encoding: deflate"),
    "br-garbage": _http(b"not brotli", b"Content-Encoding: br"),
    "zstd-garbage": _http(b"not zstd", b"Content-Encoding: zstd"),
    "unknown-encoding": _http(CSV, b"Content-Encoding: x-weird"),
    "short-body": _http(CSV[:40], length=4000),
    "truncated-chunked": (
        b"HTTP/1.1 200 OK\r\nContent-Type: text/csv\r\nTransfer-Encoding: chunked\r\n"
        b"Connection: close\r\n\r\n400\r\n" + CSV[:50]
    ),
    "bad-chunk-size": (
        b"HTTP/1.1 200 OK\r\nContent-Type: text/csv\r\nTransfer-Encoding: chunked\r\n"
        b"Connection: close\r\n\r\nzz\r\nabc\r\n0\r\n\r\n"
    ),
    "huge-header": _http(CSV, b"X-Pad: " + b"a" * 20_000),
    "garbage-status-line": b"HTXP/9 ok\r\n\r\n" + CSV,
    "bad-utf8": _http(CSV.replace(b"claude-opus-5-5", b"\xff\xfe\xfd")),
    "nul-byte": _http(CSV.replace(b"claude-opus", b"claude\x00opus")),
    "time-of-unknown-type": _http(CSV.replace(b"dateTime:RFC3339", b"dateTime:Unix")),
    "empty-time": _http(CSV.replace(b"2026-11-20T21:00:00Z", b"")),
    "naive-time": _http(CSV.replace(b"21:00:00Z", b"21:00:00")),
    "huge-double": _http(CSV.replace(b",1.5,", b",1e400,")),
    "empty-body": _http(b""),
    "short-group-row": _http(
        CSV.replace(b"#group,false,false,false,false,true", b"#group")
    ),
}


@pytest.mark.parametrize("name", list(ANSWERS))
async def test_a_weird_answer_with_a_held_snapshot_is_never_a_500(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The real InfluxReader against a raw server: the page is the current snapshot or the held
    one marked stale. Any exception out of snapshot() fails the test: it would be a 500."""
    fake = FakeReader()
    _reset(monkeypatch, fake)
    fake.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    held, _ = await svc.snapshot(REPO, now=NOW)
    await svc.close()
    svc._day = None
    svc._day_read = None
    async for url in _raw(ANSWERS[name]):
        monkeypatch.setattr(settings.influx, "url", url)
        real = InfluxReader()
        monkeypatch.setattr(core, "influx", real)
        svc._last[REPO, HostSpan.H6] = held
        try:
            snap, stale = await svc.snapshot(REPO, now=NOW)
        finally:
            await svc.close()
            await real.close()
        assert snap is not None and isinstance(stale, bool)


async def _recorder() -> AsyncIterator[tuple[str, list[bytes]]]:
    """A raw server that records each request's head and answers a good CSV."""
    heads: list[bytes] = []

    async def handle(rd: asyncio.StreamReader, wr: asyncio.StreamWriter) -> None:
        try:
            head = await rd.readuntil(b"\r\n\r\n")
            heads.append(head)
            wr.write(_http(CSV))
            await wr.drain()
        except ConnectionError, asyncio.IncompleteReadError:
            pass
        finally:
            wr.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}", heads
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.parametrize(
    "status", [b"307 Temporary Redirect", b"308 Permanent Redirect"]
)
async def test_a_redirect_to_another_origin_does_not_carry_the_token(
    monkeypatch: pytest.MonkeyPatch, status: bytes
) -> None:
    """A proxy in front of InfluxDB redirecting the query elsewhere: the READ token must not
    follow it to the other origin."""
    async for elsewhere, heads in _recorder():
        redirect = (
            b"HTTP/1.1 "
            + status
            + b"\r\nLocation: "
            + elsewhere.encode()
            + b"/api/v2/query\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        )
        async for url in _raw(redirect):
            monkeypatch.setattr(settings.influx, "url", url)
            real = InfluxReader()
            try:
                await real.query(PROBE_FLUX, {"bucket": "system", "start": NOW})
            finally:
                await real.close()
        token = settings.influx.token.get_secret_value().encode()
        assert heads, "the redirect was not followed"
        assert all(token not in h for h in heads)


async def test_control_json_loads_edge_cases() -> None:
    """The primitives behind r8_1, in the test's own interpreter."""
    with pytest.raises(ValueError, match="4300"):
        json.loads("1" * 5000)
    assert json.loads("1e400") == float("inf")
