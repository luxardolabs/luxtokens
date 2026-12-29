"""The admin sign-in (FLEET-ADMIN-BOOTSTRAP-STANDARD, FLEET-AUTH-SESSION-STANDARD), ported from
luxcapital's tests/routes (test_auth_middleware_gate, test_logout_revocation,
test_password_change_enforced, test_admin_bootstrap_routes, test_request_origin_guards,
test_login_rate_limit), on luxtokens' paths: /admin/, /account/ and logout need a session, and
the usage page and the JSON API stay open."""

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.crud import admin_bootstrap_crud
from app.main import app
from app.models.user_model import User
from app.services.core import admin_bootstrap_core_service as core_module

USERNAME = "deskadmin"
PASSWORD = "test-password"  # low entropy on purpose: gitleaks reads fixtures too


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", follow_redirects=False
    ) as c:
        yield c


async def _admin(db: AsyncSession, *, must_change: bool = False) -> None:
    await admin_bootstrap_crud.add_admin(
        db, USERNAME, hash_password(PASSWORD), must_change_password=must_change
    )
    await db.flush()


async def _sign_in(
    client: httpx.AsyncClient, password: str = PASSWORD
) -> httpx.Response:
    answer = await client.post("/login", data={"login": USERNAME, "password": password})
    token = answer.cookies.get("__Host-session")
    if token:
        client.cookies.set("__Host-session", token)
    return answer


def _session_cookie(client: httpx.AsyncClient) -> str:
    values = {c.value for c in client.cookies.jar if c.name == "__Host-session"}
    assert len(values) == 1, values
    return values.pop()


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/admin/"), ("GET", "/account/password"), ("POST", "/logout")],
)
async def test_the_admin_s_pages_send_a_stranger_to_sign_in(
    client: httpx.AsyncClient, method: str, path: str
) -> None:
    answer = await client.request(method, path)
    # A page opened by a link is sent to sign in and returns there; a POST is refused.
    if method == "GET":
        assert answer.status_code == 303
        assert answer.headers["location"] == f"/login?{urlencode({'next_path': path})}"
    else:
        assert answer.status_code == 401


async def test_a_cookie_that_is_no_token_is_not_trusted(
    client: httpx.AsyncClient,
) -> None:
    client.cookies.set("__Host-session", "not-a-jwt")
    answer = await client.get("/admin/")
    assert (answer.status_code, answer.headers["location"]) == (
        303,
        "/login?next_path=%2Fadmin%2F",
    )


async def test_every_page_needs_a_session(client: httpx.AsyncClient) -> None:
    """Every page signs in (luxcapital's gate): the usage pages too. Public: the login page,
    /setup, the health probes, /static and the JSON API, which checks its own credential."""
    for path in ("/", "/panel", "/trends", "/administrator", "/accounts"):
        answer = await client.get(path)
        assert (answer.status_code, answer.headers["location"]) == (
            303,
            f"/login?{urlencode({'next_path': path})}",
        ), path
    assert (await client.get("/login")).status_code in (200, 303)
    assert (await client.get("/health/live")).status_code == 200
    assert (await client.get("/api/v1/usage/overview")).status_code == 401


async def test_signing_in_lands_on_the_usage_page(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    answer = await _sign_in(client)
    assert (answer.status_code, answer.headers["location"]) == (303, "/")
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    page = await client.get("/admin/")
    assert page.status_code == 200
    assert "<h1>displays</h1>" in page.text and USERNAME in page.text


async def test_a_wrong_password_and_an_unknown_user_answer_alike(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    wrong = await _sign_in(client, password="not-the-password")
    unknown = await client.post(
        "/login", data={"login": "nobody", "password": PASSWORD}
    )
    assert wrong.status_code == unknown.status_code == 401
    assert (
        "__Host-session" not in wrong.cookies
        and "__Host-session" not in unknown.cookies
    )
    assert "Wrong login or password." in wrong.text
    assert "Wrong login or password." in unknown.text


async def test_a_copied_cookie_is_refused_after_logout(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    await _sign_in(client)
    copied = _session_cookie(client)
    assert (await client.get("/admin/")).status_code == 200
    assert (await client.post("/logout")).status_code == 303
    client.cookies.clear()
    client.cookies.set("__Host-session", copied)
    answer = await client.get("/admin/")
    assert (answer.status_code, answer.headers["location"]) == (
        303,
        "/login?next_path=%2Fadmin%2F",
    )
    # htmx names the page it was sent from, and sign-in returns there.
    htmx = await client.get(
        "/admin/",
        headers={"HX-Request": "true", "HX-Current-URL": "http://localhost/admin/"},
    )
    assert htmx.status_code == 401
    assert htmx.headers.get("hx-redirect") == "/login?next_path=%2Fadmin%2F"


async def test_a_seeded_password_reaches_only_the_change_form(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db, must_change=True)
    answer = await _sign_in(client)
    assert answer.headers["location"] == "/account/password"
    held = await client.get("/admin/")
    assert (held.status_code, held.headers["location"]) == (303, "/account/password")
    assert (await client.get("/account/password")).status_code == 200


async def test_changing_the_password_ends_other_sessions_and_the_new_one_works(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db, must_change=True)
    await _sign_in(client)
    old_cookie = _session_cookie(client)
    new = "a-new-longer-password"
    answer = await client.post(
        "/account/password",
        data={
            "current_password": PASSWORD,
            "new_password": new,
            "new_password_confirm": new,
        },
    )
    # This session is issued again; every other one has ended.
    assert (answer.status_code, answer.headers["location"]) == (303, "/")
    assert answer.cookies.get("__Host-session")
    client.cookies.clear()
    client.cookies.set("__Host-session", old_cookie)
    assert (await client.get("/admin/")).headers[
        "location"
    ] == "/login?next_path=%2Fadmin%2F"
    client.cookies.clear()
    assert (await _sign_in(client, password=new)).headers["location"] == "/"
    assert (await client.get("/admin/")).status_code == 200


async def test_setup_is_gone_once_an_admin_exists(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    assert (await client.get("/setup")).status_code == 404
    assert (await client.get("/login")).status_code == 200


async def test_with_no_admin_the_login_page_opens_setup(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await db.execute(delete(User))
    answer = await client.get("/login")
    assert (answer.status_code, answer.headers["location"]) == (303, "/setup")
    assert (await client.get("/setup")).status_code == 200


async def test_a_cross_site_sign_in_is_refused(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    answer = await client.post(
        "/login",
        data={"login": USERNAME, "password": PASSWORD},
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert answer.status_code == 403
    assert "__Host-session" not in answer.cookies


async def test_guessing_passwords_is_limited(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    statuses = [
        (await _sign_in(client, password=f"guess-{n}")).status_code for n in range(12)
    ]
    assert statuses[:10] == [401] * 10
    assert statuses[10:] == [429, 429]


async def test_setup_refuses_a_wrong_token(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The first admin needs the one-time token from the server's log."""
    await db.execute(delete(User))
    answer = await client.post(
        "/setup",
        data={
            "token": "not-the-token",
            "login": USERNAME,
            "password": "a-long-enough-password",
            "password_confirm": "a-long-enough-password",
        },
    )
    assert answer.status_code == 403
    assert (await db.execute(select(User))).first() is None


async def test_setup_with_the_logged_token_creates_the_first_admin(
    client: httpx.AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """luxcapital's test_admin_bootstrap_routes: the token the server logged opens /setup once."""
    token = "the-token-printed-in-the-log"
    path = tmp_path / "admin-setup-token"
    path.write_text(token)
    path.chmod(0o600)  # /setup trusts only this process's private token file
    monkeypatch.setattr(core_module, "SETUP_TOKEN_FILE", path)
    await db.execute(delete(User))
    answer = await client.post(
        "/setup",
        data={
            "token": token,
            "login": USERNAME,
            "password": "a-long-enough-password",
            "password_confirm": "a-long-enough-password",
        },
    )
    assert (answer.status_code, answer.headers["location"]) == (303, "/login")
    user = await admin_bootstrap_crud.get_by_login_for_update(db, USERNAME)
    assert user is not None and user.must_change_password is False
    assert (await client.get("/setup")).status_code == 404


async def test_the_sign_in_pages_let_a_form_post_name_its_origin(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The policy luxcapital sends names this site's origin on its own posts and only the origin
    elsewhere. Under `Referrer-Policy: no-referrer` a browser posts a form with `Origin: null`: the
    cross-site guard takes it only on the browser's own word that the form is this site's."""
    await db.execute(delete(User))
    for path in ("/setup", "/login"):
        page = await client.get(path, follow_redirects=True)
        assert page.headers["referrer-policy"] == "strict-origin-when-cross-origin", (
            path
        )
    form = {"login": USERNAME, "password": PASSWORD}
    for said in ({}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
        refused = await client.post(
            "/login", data=form, headers={"Origin": "null", **said}
        )
        assert refused.status_code == 403, said
    judged = await client.post(
        "/login",
        data=form,
        headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"},
    )
    assert judged.status_code == 401  # this site's own form: the sign-in answers it
