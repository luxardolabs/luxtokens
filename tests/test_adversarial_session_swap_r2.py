"""Adversarial probes, round 2, on the session-layer swap (LUXTOKENS-166). Each test asserts the
safe or intended behaviour, so a failure is a break; each family carries a control that passes."""

import re
from collections.abc import AsyncIterator, Iterator
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pytest_asyncio
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.crud import admin_bootstrap_crud
from app.main import app

USERNAME = "deskadmin"
PASSWORD = "test-password"
COOKIE = "__Host-session"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
        follow_redirects=False,
    ) as c:
        yield c


async def _admin(db: AsyncSession) -> None:
    await admin_bootstrap_crud.add_admin(
        db, USERNAME, hash_password(PASSWORD), must_change_password=False
    )
    await db.flush()


async def _sign_in_from(client: httpx.AsyncClient, location: str) -> str:
    """Follow a sign-in redirect as a browser does: open the login page it names, post the form
    with the next_path that page carries, and return where the sign-in sends the browser."""
    form = await client.get(location)
    assert form.status_code == 200, (location, form.status_code)
    found = re.search(r'name="next_path" value="([^"]*)"', form.text)
    next_path = found.group(1) if found else ""
    signed = await client.post(
        "/login",
        data={"login": USERNAME, "password": PASSWORD, "next_path": next_path},
    )
    assert signed.status_code == 303, signed.status_code
    token = signed.cookies.get(COOKIE)
    assert token
    client.cookies.clear()
    client.cookies.set(COOKIE, token)
    return signed.headers["location"]


# ---- 1. the display's QR link through a signed-out phone ---------------------------------------


async def test_the_display_qr_link_keeps_its_code_through_sign_in(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The display's QR opens `<server>/admin/devices/claim/<code>` (the code in the path: the
    session gate carries a page's path through sign-in and never its query), docs/ADMIN.md: "sign
    in first if asked; you come back to the page"."""
    await _admin(db)
    sent = await client.get("/admin/devices/claim/abc123")
    assert sent.status_code == 303, sent.status_code
    back = await _sign_in_from(client, sent.headers["location"])
    page = await client.get(back)
    assert page.status_code == 200, (back, page.status_code)
    assert 'value="ABC123"' in page.text, (back, "the claim code was lost")


async def test_control_the_qr_link_signed_in_fills_the_code(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    await _sign_in_from(client, "/login")
    page = await client.get("/admin/devices/claim?code=ABC123")
    assert page.status_code == 200 and 'value="ABC123"' in page.text


# ---- 2. Today's htmx poll when the session ends -----------------------------------------------


@pytest.mark.parametrize(
    "fragment", ["/panel", "/releases/content", "/releases/change-logs/content"]
)
async def test_an_expired_session_on_today_s_poll_returns_to_a_page_not_a_fragment(
    client: httpx.AsyncClient, db: AsyncSession, fragment: str
) -> None:
    """Today's panel polls /panel every 30 s with htmx (partials/panel.html). When the session
    ends (8 h at most), the poll is sent to sign in; signing in must land on a whole page. The
    browser opens where sign-in sends it as a document (Sec-Fetch-Dest: document)."""
    await _admin(db)
    polled = await client.get(fragment, headers={"HX-Request": "true"})
    assert polled.status_code == 401, polled.status_code
    target = polled.headers["hx-redirect"]
    back = await _sign_in_from(client, target)
    page = await client.get(
        back, headers={"Sec-Fetch-Dest": "document"}, follow_redirects=True
    )
    assert page.status_code == 200, (back, page.status_code)
    assert "<html" in page.text.lower(), (back, "lands on the bare panel fragment")


async def test_control_a_signed_out_page_returns_to_a_whole_page(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    sent = await client.get("/trends")
    back = await _sign_in_from(client, sent.headers["location"])
    page = await client.get(back)
    assert page.status_code == 200 and "<html" in page.text.lower(), back


# ---- 3. every route of the real table, signed out -----------------------------------------------

PUBLIC = {"auth.login_page", "admin.setup", "health.live", "health.ready"}
# The only /api route that takes no credential: a display's first contact (rate-limited).
OPEN_API = {"api.devices.register"}


# An id no row has. Fixed: it is in each test's name, which every worker must give the same.
UNKNOWN_ID = "5f0c1e9a-3b7d-4c62-9e18-7a2d4b6c8e01"


def _filled(path: str) -> str:
    def one(m: re.Match[str]) -> str:
        name = m.group(1).split(":")[0]
        if name.endswith("id"):
            return UNKNOWN_ID
        if name == "code":
            return "ABC123"
        return "x1"

    return re.sub(r"\{([^}]+)\}", one, path)


def _routes() -> list[tuple[str, str, str]]:
    """Every route the app serves, through include_router's wrappers (Starlette 1.x keeps them
    unflattened, the prefix on the wrapper's include_context), as conftest's walk reads them."""
    out: list[tuple[str, str, str]] = []

    def walk(routes: list[object], prefix: str) -> None:
        for r in routes:
            inner = getattr(r, "original_router", None)
            if inner is not None:
                ctx = getattr(r, "include_context", None)
                walk(list(inner.routes), prefix + (getattr(ctx, "prefix", "") or ""))
                continue
            if isinstance(r, APIRoute):
                for m in sorted(r.methods):
                    out.append((r.name, m, _filled(prefix + r.path)))

    walk(list(app.routes), "")
    return out


ROUTES = _routes()


def test_the_route_table_is_read() -> None:
    names = {n for n, _, _ in ROUTES}
    assert {
        "api.devices.register",
        "web.dashboard",
        "admin.devices.claim_code",
    } <= names


@pytest.mark.parametrize(("name", "method", "path"), ROUTES)
async def test_no_route_serves_a_signed_out_caller(
    client: httpx.AsyncClient, db: AsyncSession, name: str, method: str, path: str
) -> None:
    await _admin(db)
    if name in PUBLIC or name in OPEN_API:
        return
    answer = await client.request(
        method, path, json={}, headers={"Origin": "http://localhost"}
    )
    assert not 200 <= answer.status_code < 300, (name, method, path, answer.status_code)
    if not path.startswith("/api"):
        assert answer.status_code in (303, 401), (
            name,
            method,
            path,
            answer.status_code,
        )
        if answer.status_code == 303:
            assert answer.headers["location"].startswith("/login"), answer.headers


async def test_control_register_is_open_and_a_page_is_shut(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    reg = await client.post(
        "/api/v1/devices/register",
        json={
            "mac_address": "70:B8:F6:0D:7E:58",
            "hardware_model": "d1001",
            "firmware_version": "t",
        },
    )
    assert reg.status_code == 201, reg.text
    assert (await client.get("/admin/")).status_code == 303


# ---- 4. the login's return target -------------------------------------------------------------

REDIRECTS = [
    "//evil.example/",
    "/\\evil.example/",
    "\\\\evil.example",
    "/%2F/evil.example",
    "/\t/evil.example",
    "https://evil.example/",
    "/%5Cevil.example",
    "///evil.example",
    " //evil.example",
    "/api/v1/../../\\evil.example",
]


@pytest.mark.parametrize("target", REDIRECTS)
async def test_sign_in_never_leaves_the_site(
    client: httpx.AsyncClient, db: AsyncSession, target: str
) -> None:
    await _admin(db)
    signed = await client.post(
        "/login", data={"login": USERNAME, "password": PASSWORD, "next_path": target}
    )
    assert signed.status_code == 303
    loc = signed.headers["location"]
    parts = urlsplit(loc)
    assert not parts.netloc and not parts.scheme, loc
    assert (
        loc.startswith("/") and not loc.startswith(("//", "/\\")) and "\\" not in loc
    ), loc


async def test_control_sign_in_returns_to_a_page_of_the_site(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    signed = await client.post(
        "/login", data={"login": USERNAME, "password": PASSWORD, "next_path": "/trends"}
    )
    assert signed.headers["location"] == "/trends"


# ---- 5. cross-site POSTs on the new forms ----------------------------------------------------

CROSS = [
    {"Origin": "null"},
    {"Origin": "https://evil.example"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site", "Origin": "https://evil.localhost"},
    {"Referer": "https://evil.example/x"},
]


@pytest.mark.parametrize("headers", CROSS)
async def test_a_cross_site_login_sets_no_session(
    client: httpx.AsyncClient, db: AsyncSession, headers: dict[str, str]
) -> None:
    await _admin(db)
    answer = await client.post(
        "/login", data={"login": USERNAME, "password": PASSWORD}, headers=headers
    )
    assert answer.status_code == 403, answer.status_code
    assert COOKIE not in answer.headers.get("set-cookie", ""), answer.headers


@pytest.mark.parametrize("headers", CROSS)
async def test_a_cross_site_logout_or_change_ends_nothing(
    client: httpx.AsyncClient, db: AsyncSession, headers: dict[str, str]
) -> None:
    await _admin(db)
    await _sign_in_from(client, "/login")
    out = await client.post("/logout", headers=headers)
    assert out.status_code == 403, out.status_code
    changed = await client.post(
        "/account/password",
        data={
            "current_password": PASSWORD,
            "new_password": "another-long-password",
            "new_password_confirm": "another-long-password",
        },
        headers=headers,
    )
    assert changed.status_code == 403, changed.status_code
    assert (await client.get("/trends")).status_code == 200


async def test_control_a_same_origin_logout_ends_the_session(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    await _sign_in_from(client, "/login")
    out = await client.post("/logout", headers={"Origin": "http://localhost"})
    assert out.status_code == 303
    assert (await client.get("/trends")).status_code == 303


# ---- 6. the next_path the gate builds is the one the form carries -----------------------------


async def test_a_signed_out_link_with_a_query_drops_only_the_query(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    sent = await client.get("/trends?range=90d&measure=tokens")
    qs = parse_qs(urlsplit(sent.headers["location"]).query)
    assert qs.get("next_path") == ["/trends"], qs
