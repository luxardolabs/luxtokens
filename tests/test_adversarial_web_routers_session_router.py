"""Attacks on how the app wires sign-in, sign-out and the gate (LUXTOKENS-221, slice
web/routers/session_router). Each test asserts the safe behaviour, so a failure is a break; the
controls pass."""

import logging
import tracemalloc
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.crud import admin_bootstrap_crud
from app.main import app
from app.web import session_gate

USERNAME = "deskadmin"
PASSWORD = "test-password"
COOKIE = "__Host-session"
MIB = 1024 * 1024
# Far more than any sign-in form: a login, a password and a path.
FORM_LIMIT = MIB
URLENCODED = "application/x-www-form-urlencoded"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


def _client(address: str = "127.0.0.1") -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=app, raise_app_exceptions=False, client=(address, 50000)
        ),
        base_url="http://localhost",
        follow_redirects=False,
    )


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with _client() as c:
        yield c


async def _admin(db: AsyncSession, *, must_change: bool = False) -> None:
    await admin_bootstrap_crud.add_admin(
        db, USERNAME, hash_password(PASSWORD), must_change_password=must_change
    )
    await db.flush()


class Body:
    """A streamed request body that counts the bytes the app drew from it."""

    def __init__(self, chunks: Iterator[bytes]) -> None:
        self.chunks = chunks
        self.read = 0

    async def stream(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            self.read += len(chunk)
            yield chunk


def _fields(count: int) -> Iterator[bytes]:
    """A sign-in form with no password, and `count` more fields of just under 1 MiB each."""
    yield b"login=x"
    for n in range(count):
        yield b"&f%d=" % n
        yield b"a" * (MIB - 16)


def _file(size: int) -> Iterator[bytes]:
    yield (
        b'--b\r\nContent-Disposition: form-data; name="f"; filename="f"\r\n'
        b"Content-Type: application/octet-stream\r\n\r\n"
    )
    for _ in range(size // MIB):
        yield b"a" * MIB
    yield b"\r\n--b--\r\n"


# ---- 1. an anonymous form body of any size -------------------------------------------------------


@pytest.mark.parametrize("path", ["/login", "/setup"])
async def test_an_anonymous_form_is_not_held_in_memory_past_a_form_s_size(
    client: httpx.AsyncClient, db: AsyncSession, path: str
) -> None:
    await _admin(db)
    body = Body(_fields(64))
    tracemalloc.start()
    answer = await client.post(
        path, content=body.stream(), headers={"Content-Type": URLENCODED}
    )
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert body.read <= FORM_LIMIT, (
        f"{path}: read {body.read / MIB:.0f} MiB, peak {peak / MIB:.0f} MiB, "
        f"answered {answer.status_code}"
    )


async def test_an_anonymous_upload_is_not_spooled_past_a_form_s_size(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    body = Body(_file(64 * MIB))
    answer = await client.post(
        "/login",
        content=body.stream(),
        headers={"Content-Type": "multipart/form-data; boundary=b"},
    )
    # The client's first chunk (1 MiB) is read before its size is known, and nothing after it.
    assert answer.status_code == 413 and body.read <= 2 * MIB, (
        f"read {body.read / MIB:.0f} MiB, answered {answer.status_code}"
    )


async def test_large_bodies_from_one_address_are_rate_limited(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    read = 0
    statuses = []
    for _ in range(12):
        body = Body(_fields(4))
        answer = await client.post(
            "/login", content=body.stream(), headers={"Content-Type": URLENCODED}
        )
        read += body.read
        statuses.append(answer.status_code)
    assert read <= 12 * FORM_LIMIT or 429 in statuses, (read // MIB, statuses)


async def test_control_the_device_api_refuses_a_large_body(
    client: httpx.AsyncClient,
) -> None:
    body = Body(_fields(64))
    answer = await client.post(
        "/api/v1/devices/register",
        content=body.stream(),
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 413
    assert body.read <= FORM_LIMIT


async def test_control_the_gate_refuses_a_signed_out_form_unread(
    client: httpx.AsyncClient,
) -> None:
    body = Body(_fields(64))
    answer = await client.post(
        "/account/password",
        content=body.stream(),
        headers={"Content-Type": URLENCODED},
    )
    assert answer.status_code == 401
    assert body.read <= FORM_LIMIT


async def test_control_a_normal_form_signs_in(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    answer = await client.post("/login", data={"login": USERNAME, "password": PASSWORD})
    assert answer.status_code == 303
    assert answer.cookies.get(COOKIE)


# ---- 2. the gate with the database away, and a forged Host ---------------------------------------


async def test_the_gate_fails_closed_and_quiet_with_the_database_away(
    client: httpx.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _admin(db)
    signed = await client.post("/login", data={"login": USERNAME, "password": PASSWORD})
    token = signed.cookies.get(COOKIE)
    client.cookies.clear()

    def away() -> None:
        raise OperationalError("SELECT secret-sql", None, ConnectionRefusedError("x"))

    monkeypatch.setattr(session_gate, "get_db_context", away)
    answer = await client.get("/", headers={"Cookie": f"{COOKIE}={token}"})
    assert answer.status_code == 500
    assert "secret-sql" not in answer.text and str(token) not in answer.text
    assert answer.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in answer.headers["content-security-policy"]


@pytest.mark.parametrize(
    "host",
    ["localhost/account/password?", "localhost/account/password#", "localhost\\"],
)
async def test_a_forged_host_does_not_skip_the_forced_change(
    client: httpx.AsyncClient, db: AsyncSession, host: str
) -> None:
    await _admin(db, must_change=True)
    signed = await client.post("/login", data={"login": USERNAME, "password": PASSWORD})
    token = signed.cookies.get(COOKIE)
    client.cookies.clear()
    answer = await client.get(
        "/admin/", headers={"Host": host, "Cookie": f"{COOKIE}={token}"}
    )
    assert answer.status_code in (303, 400, 421), answer.status_code


@pytest.mark.parametrize("charset", ["unicode_escape", "utf-7", "utf-16"])
async def test_a_multipart_charset_makes_no_500(
    client: httpx.AsyncClient,
    db: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    charset: str,
) -> None:
    await _admin(db)
    caplog.set_level(logging.DEBUG)
    part = '--b\r\nContent-Disposition: form-data; name="{}"\r\n\r\n{}\r\n'
    content = (
        part.format("login", "\\ud800x")
        + part.format("password", "typed-secret\\ud800")
        + part.format("next_path", "/\\ud800")
        + "--b--\r\n"
    )
    answer = await client.post(
        "/login",
        content=content.encode(),
        headers={"Content-Type": f"multipart/form-data; boundary=b; charset={charset}"},
    )
    assert answer.status_code in (401, 422), answer.status_code
    assert "typed-secret" not in caplog.text


async def test_a_refused_sign_in_says_so_on_a_page(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    for _ in range(11):
        answer = await client.post(
            "/login",
            data={"login": USERNAME, "password": "wrong"},
            headers={"Accept": "text/html"},
        )
        if answer.status_code == 429:
            break
    assert answer.status_code == 429
    assert int(answer.headers["retry-after"]) > 0
    assert answer.headers["content-type"].startswith("text/html"), answer.text[:200]
