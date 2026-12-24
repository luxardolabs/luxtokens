"""Adversarial probes, round 3, on the session-layer swap (LUXTOKENS-166): the fixes of rounds 1
and 2. Each test asserts the safe or documented behaviour, so a failure is a break; each family
carries a control that passes."""

import time as real_time
import types
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.crud import admin_bootstrap_crud
from app.main import app
from app.services.core import session_core_service
from tests.canned_rows import seed
from tests.conftest import FakeReader

USERNAME = "deskadmin"
PASSWORD = "test-password"
COOKIE = "__Host-session"
DOCUMENT = {"Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate"}
HTMX = {"HX-Request": "true", "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors"}


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


class _Clock:
    def __init__(self) -> None:
        self.now = real_time.time()

    def time(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr(
        session_core_service, "time", types.SimpleNamespace(time=c.time)
    )
    return c


async def _token(db: AsyncSession, c: httpx.AsyncClient) -> str:
    await admin_bootstrap_crud.add_admin(
        db, USERNAME, hash_password(PASSWORD), must_change_password=False
    )
    await db.flush()
    signed = await c.post("/login", data={"login": USERNAME, "password": PASSWORD})
    token = signed.cookies.get(COOKIE)
    assert token
    return token


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
        follow_redirects=False,
    ) as c:
        token = await _token(db, c)
        c.cookies.clear()
        c.cookies.set(COOKIE, token)
        yield c


async def _get(
    client: httpx.AsyncClient, path: str, headers: dict[str, str]
) -> httpx.Response:
    """A GET as a browser sends it, keeping a re-signed session cookie as a browser would."""
    answer = await client.get(path, headers=headers)
    token = answer.cookies.get(COOKIE)
    if token:
        client.cookies.clear()
        client.cookies.set(COOKIE, token)
    return answer


def _to_login(answer: httpx.Response) -> bool:
    return answer.status_code == 303 and answer.headers["location"].startswith("/login")


# ---- 1. docs/ADMIN.md: "ends after 30 minutes without a page opened" ------------------------


async def test_control_a_session_with_no_page_opened_for_31_minutes_ends(
    client: httpx.AsyncClient, clock: _Clock, reader: FakeReader
) -> None:
    seed(reader)
    clock.now += 31 * 60
    assert _to_login(await _get(client, "/", DOCUMENT))


async def test_todays_own_poll_keeps_the_sign_in_as_docs_admin_says(
    client: httpx.AsyncClient, clock: _Clock, reader: FakeReader
) -> None:
    """Today (`/`) left open polls `/panel` every 30 s (partials/panel.html hx-trigger), and every
    request the site answers is use to the session gate: docs/ADMIN.md says a Today tab left open
    keeps the sign-in, up to its 8 hours. 65 minutes of polls and the session is still honoured."""
    seed(reader)
    assert (await _get(client, "/", DOCUMENT)).status_code == 200
    for _ in range(
        13
    ):  # every 5 minutes for 65 minutes: the tab polls, nobody is there
        clock.now += 5 * 60
        poll = await _get(client, "/panel", HTMX)
        assert poll.status_code == 200, poll.status_code
    assert (await _get(client, "/", DOCUMENT)).status_code == 200


# ---- 2. fragments.py page_for_document --------------------------------------------------------


async def test_control_htmx_poll_gets_the_fragment(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    answer = await client.get("/panel?by=model", headers=HTMX)
    assert answer.status_code == 200
    assert 'id="panel"' in answer.text


async def test_control_a_document_open_of_the_panel_goes_to_today(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    answer = await client.get("/panel?by=model", headers=DOCUMENT)
    assert answer.status_code == 303
    assert answer.headers["location"] == "/?by=model"


async def test_htmx_history_restore_gets_the_fragment(
    client: httpx.AsyncClient,
) -> None:
    answer = await client.get(
        "/releases/content",
        headers={**HTMX, "HX-History-Restore-Request": "true"},
    )
    assert answer.status_code == 200


@pytest.mark.parametrize(
    "query",
    [
        "by=model&next=//evil.example",
        "by=model&x=%0d%0aSet-Cookie:%20x=1",
        "a=%2F%2Fevil.example",
    ],
)
async def test_document_redirect_stays_on_this_site_and_injects_no_header(
    client: httpx.AsyncClient, reader: FakeReader, query: str
) -> None:
    seed(reader)
    answer = await client.get(f"/panel?{query}", headers=DOCUMENT)
    assert answer.status_code == 303
    location = answer.headers["location"]
    assert location.startswith("/?"), location
    assert "\r" not in location and "\n" not in location
    assert answer.cookies.get("x") is None


async def test_raw_crlf_in_the_query_string_is_encoded_in_the_location(
    db: AsyncSession,
) -> None:
    """A raw ASGI scope (what a lax server could pass on) carrying CR LF in the query: the
    Location must not split."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as c:
        token = await _token(db, c)
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/releases/content",
        "raw_path": b"/releases/content",
        "root_path": "",
        "query_string": b"v=1\r\nX-Evil: 1",
        "headers": [
            (b"host", b"localhost"),
            (b"sec-fetch-dest", b"document"),
            (b"cookie", f"{COOKIE}={token}".encode()),
        ],
        "client": ("127.0.0.1", 5555),
        "server": ("localhost", 80),
    }
    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 303, start["status"]
    names = {k.lower() for k, _ in start["headers"]}
    assert b"x-evil" not in names
    location = dict(start["headers"]).get(b"location", b"")
    assert b"\r" not in location and b"\n" not in location, location


# ---- 3. the claim page with the code in the path ----------------------------------------------


async def test_control_a_path_code_prefills(client: httpx.AsyncClient) -> None:
    answer = await client.get("/admin/devices/claim/wx7k3m")
    assert answer.status_code == 200
    assert 'value="WX7K3M"' in answer.text
    assert 'name="prefilled"' in answer.text


@pytest.mark.parametrize(
    "path", ["/admin/devices/claim/%22%3E%3Cb", "/admin/devices/claim/%3Cscript%3E"]
)
async def test_a_path_code_is_escaped(client: httpx.AsyncClient, path: str) -> None:
    answer = await client.get(path)
    assert answer.status_code == 200
    assert '"><B' not in answer.text
    assert "<SCRIP" not in answer.text


async def test_a_code_longer_than_the_form_takes_is_cut_to_it(
    client: httpx.AsyncClient,
) -> None:
    answer = await client.get("/admin/devices/claim/" + "A" * 64)
    assert answer.status_code == 200
    assert 'value="AAAAAA"' in answer.text
    too_long = await client.get("/admin/devices/claim/" + "A" * 65)
    assert too_long.status_code == 422


async def test_the_claim_page_signed_out_goes_to_sign_in() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as c:
        answer = await c.get("/admin/devices/claim/WX7K3M", follow_redirects=False)
    assert _to_login(answer)
