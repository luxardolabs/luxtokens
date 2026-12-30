"""Attacks on how the app wires the emitted session layer (slice
web/routers/session_router). Each test asserts the safe or documented behaviour, so a failure is a
break; the tests named test_control_* pass."""

import time as real_time
import types
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from argon2 import PasswordHasher
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.core.app_logging import masked
from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.crud import admin_bootstrap_crud
from app.main import app
from app.models.user_model import User
from app.services.core import session_core_service
from app.services.core.admin_bootstrap_core_service import (
    SIGN_IN_ACCOUNT_MAX_FAILURES,
    sign_in_count_failed,
)

USERNAME = "deskadmin"
PASSWORD = "test-password"
COOKIE = "__Host-session"
BROWSER = {
    "Accept": "text/html,application/xhtml+xml",
    "Origin": "http://localhost",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Site": "same-origin",
}
EDGE = "172.30.1.2"
ROOT = Path(__file__).resolve().parents[1]
DEVICE_ID = "00000000-0000-4000-8000-000000000001"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


class _Clock:
    def __init__(self) -> None:
        self.ahead = 0.0

    def time(self) -> float:
        return real_time.time() + self.ahead


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr(
        session_core_service, "time", types.SimpleNamespace(time=c.time)
    )
    return c


def _client(
    target: ASGIApp = app, address: str = "127.0.0.1", cookie: str = ""
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=target, client=(address, 50000)),
        base_url="http://localhost",
        follow_redirects=False,
        cookies={COOKIE: cookie} if cookie else None,
    )


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with _client() as c:
        yield c


async def _admin(db: AsyncSession, stored: str = "") -> User:
    user = await admin_bootstrap_crud.add_admin(
        db, USERNAME, stored or hash_password(PASSWORD), must_change_password=False
    )
    await db.flush()
    return user


async def _sign_in(c: httpx.AsyncClient, next_path: str = "") -> httpx.Response:
    """A real sign-in; the client then holds only the new session's cookie."""
    answer = await c.post(
        "/login",
        data={"login": USERNAME, "password": PASSWORD, "next_path": next_path},
    )
    assert answer.status_code == 303, answer.status_code
    token = answer.cookies.get(COOKIE)
    assert token
    c.cookies.clear()
    c.cookies.set(COOKIE, token)
    return answer


# ---- 1. every closed route, by every kind of dead cookie ----------------------------------------


def _closed_routes() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []

    def walk(routes: list[object], prefix: str) -> None:
        for r in routes:
            inner = getattr(r, "original_router", None)
            if inner is not None:
                ctx = getattr(r, "include_context", None)
                walk(list(inner.routes), prefix + (getattr(ctx, "prefix", "") or ""))
            elif isinstance(r, APIRoute):
                path = prefix + r.path
                for name in r.param_convertors:
                    path = path.replace(f"{{{name}:path}}", "web/today.webp")
                    path = path.replace(f"{{{name}}}", DEVICE_ID)
                if not path.startswith(("/api", "/health", "/login", "/setup")):
                    out.extend((m, path) for m in sorted(r.methods))

    walk(list(app.routes), "")
    return out


async def test_no_closed_route_takes_a_dead_forged_or_doubled_cookie(
    db: AsyncSession, clock: _Clock
) -> None:
    await _admin(db)
    async with _client() as first:
        await _sign_in(first)
        live = first.cookies[COOKIE]
    body, _, signature = live.partition(".")
    routes = _closed_routes()
    assert len(routes) > 30, routes
    cases = {
        "junk": (0.0, f"{COOKIE}=junk"),
        "another signature": (0.0, f"{COOKIE}={body}.{signature[::-1]}"),
        "twice": (0.0, f"{COOKIE}={live}; {COOKIE}={live}"),
        "without its prefix": (0.0, f"session={live}"),
        "idle": (31 * 60.0, f"{COOKIE}={live}"),
        "over": (8 * 3600.0 + 1, f"{COOKIE}={live}"),
    }
    wrong = []
    async with _client() as c:
        for case, (ahead, cookie) in cases.items():
            clock.ahead = ahead
            for method, path in routes:
                for extra in ({}, {"HX-Request": "true"}):
                    answer = await c.request(
                        method, path, headers={"Cookie": cookie, **extra}
                    )
                    # A refused sign-out drops the dead cookie; nothing else touches it.
                    set_cookie = answer.headers.get("set-cookie", "")
                    dropped = set_cookie.startswith(f'{COOKIE}="";') and (
                        "Max-Age=0" in set_cookie
                    )
                    expected = dropped if path == "/logout" else not set_cookie
                    if answer.status_code not in (303, 401) or not expected:
                        wrong.append((case, method, path, answer.status_code))
    assert not wrong, wrong


async def test_control_the_live_cookie_opens_a_page(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    await _sign_in(client)
    assert (await client.get("/docs")).status_code == 200


# ---- 2. the client's address behind the edge ----------------------------------------------------


@pytest.mark.parametrize(
    ("peer", "forwarded"),
    [(EDGE, "10.9.{n}.7, 192.0.2.50"), ("192.0.2.50", "10.9.{n}.7")],
    ids=["through_the_edge", "past_the_edge"],
)
async def test_a_forged_forwarded_address_does_not_reset_the_sign_in_limit(
    db: AsyncSession, peer: str, forwarded: str
) -> None:
    await _admin(db)
    behind = ProxyHeadersMiddleware(app, trusted_hosts=EDGE)
    statuses = []
    async with _client(behind, peer) as c:
        for n in range(11):
            answer = await c.post(
                "/login",
                data={"login": f"nobody{n}", "password": "x"},
                headers={"X-Forwarded-For": forwarded.format(n=n)},
            )
            statuses.append(answer.status_code)
    assert statuses[-1] == 429, statuses


async def test_control_addresses_through_the_edge_have_a_budget_each(
    db: AsyncSession,
) -> None:
    await _admin(db)
    behind = ProxyHeadersMiddleware(app, trusted_hosts=EDGE)
    async with _client(behind, EDGE) as c:
        for n in range(11):
            answer = await c.post(
                "/login",
                data={"login": f"nobody{n}", "password": "x"},
                headers={"X-Forwarded-For": f"10.{n}.0.7"},
            )
            assert answer.status_code == 401


# ---- 3. a page whose session ended, and the way back ---------------------------------------------


@pytest.mark.parametrize("path", ["/logout", f"/admin/devices/{DEVICE_ID}/enable"])
async def test_a_button_pressed_after_the_session_ended_leads_back_to_a_page(
    client: httpx.AsyncClient, db: AsyncSession, path: str
) -> None:
    """Trends left open 31 minutes, then a form's button: the browser is now at the form's own
    address, or, after a sign-out, at the sign-in page. Loading the form's address again and signing
    in must end on a page."""
    await _admin(db)
    pressed = await client.post(path, headers=BROWSER)
    assert (pressed.status_code, pressed.headers.get("location")) == (
        (303, "/login") if path == "/logout" else (401, None)
    )
    again = await client.get(path, headers=BROWSER)
    assert again.status_code == 303
    next_path = str(httpx.URL(again.headers["location"]).params["next_path"])
    signed = await _sign_in(client, next_path)
    landed = await client.get(
        signed.headers["location"], headers=BROWSER, follow_redirects=True
    )
    assert (landed.status_code, landed.url.path) == (200, "/")
    assert "text/html" in landed.headers["content-type"]


async def test_a_form_sent_where_no_form_is_taken_is_still_refused(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """Only a page asked for goes to Today: a wrong method that changes something is a 405."""
    await _admin(db)
    await _sign_in(client)
    assert (await client.post("/docs", headers=BROWSER)).status_code == 405


async def test_control_signing_in_from_a_page_ends_on_it(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    asked = await client.get("/docs", headers=BROWSER)
    next_path = str(httpx.URL(asked.headers["location"]).params["next_path"])
    signed = await _sign_in(client, next_path)
    landed = await client.get(signed.headers["location"], headers=BROWSER)
    assert landed.status_code == 200 and landed.url.path == "/docs"


# ---- 4. what a locked-out owner is told ------------------------------------------------------------


async def test_a_locked_out_right_password_is_told_what_the_guide_quotes(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/guides/troubleshooting.md, "I cannot sign in", quotes what the form says."""
    user = await _admin(db)
    for guess in range(SIGN_IN_ACCOUNT_MAX_FAILURES):
        await sign_in_count_failed(f"account:{user.id}", f"guess-{guess}")
    answer = await client.post("/login", data={"login": USERNAME, "password": PASSWORD})
    assert answer.status_code != 303
    alert = answer.text.partition('role="alert"')[2].partition(">")[2].partition("<")[0]
    guide = (ROOT / "docs/guides/troubleshooting.md").read_text()
    section = guide.split("## I cannot sign in")[1].split("\n## ")[0]
    assert alert.strip() and f'"{alert.strip()}"' in section, alert


# ---- 5. a stored hash of older parameters ---------------------------------------------------------


async def test_a_sign_in_that_rehashes_gives_a_session_that_works(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db, PasswordHasher(time_cost=1, memory_cost=8192).hash(PASSWORD))
    await _sign_in(client)
    assert (await client.get("/docs")).status_code == 200


# ---- 6. an address in the log ----------------------------------------------------------------------


def test_control_an_encoded_address_in_a_link_is_masked() -> None:
    assert "owner" not in masked("GET /trends?user=owner%40example.com")


@pytest.mark.parametrize(
    "line",
    [
        "GET /login?next_path=%2Ftrends%3Fuser%3Downer%2540example.com",
        "GET /login?next_path=%2Flogin%3Fnext_path%3Downer%252540example%25252Ecom",
        "GET /trends?user=owner%2Btag%40ex%2Dample%2Ecom",
    ],
    ids=["twice", "three-times", "escapes-inside"],
)
def test_an_address_encoded_again_inside_a_link_is_masked(line: str) -> None:
    """`next_path` holds a page's address, so an address in its query is encoded twice."""
    said = masked(line)
    assert "owner" not in said and "example" not in said, said


@pytest.mark.parametrize("line", ["50%25 of 40 files at 10:40", "size=4096%2540"])
def test_a_line_with_no_address_is_left_as_it_is(line: str) -> None:
    assert masked(line) == line


@pytest.mark.parametrize("unit", ["@", "%40", "%2540", "%25", "a@a", "a%2540a."])
def test_a_long_line_is_masked_in_linear_time(unit: str) -> None:
    """The access log is written on the event loop, whatever a client asked for."""
    began = real_time.perf_counter()
    masked(unit * (64_000 // len(unit)))
    assert real_time.perf_counter() - began < 0.25
