"""Attacks on the session gate (app/web/session_gate.py) over every signed-in router: a session
signed out on the server, or one on a forced password change, reaches no page, partial or form
POST, and the OTLP intake's Content-Type check answers after its token check. Each test asserts
the safe behaviour, so a failure is a break."""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.crud import admin_bootstrap_crud
from app.main import app

USERNAME = "deskadmin"
PASSWORD = "test-password"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://localhost",
        follow_redirects=False,
    ) as c:
        yield c


async def _sign_in(
    client: httpx.AsyncClient, db: AsyncSession, *, must_change: bool = False
) -> str:
    await admin_bootstrap_crud.add_admin(
        db, USERNAME, hash_password(PASSWORD), must_change_password=must_change
    )
    await db.flush()
    answer = await client.post("/login", data={"login": USERNAME, "password": PASSWORD})
    token = answer.cookies.get("__Host-session")
    assert token, answer.status_code
    client.cookies.clear()
    client.cookies.set("__Host-session", token)
    return token


async def _revoked(client: httpx.AsyncClient, db: AsyncSession) -> None:
    """Signed in, then signed out on the server; the copied cookie is sent again."""
    stolen = await _sign_in(client, db)
    assert (await client.get("/admin/")).status_code == 200
    assert (await client.post("/logout")).status_code < 400
    client.cookies.clear()
    client.cookies.set("__Host-session", stolen)


def _sent_to_sign_in(answer: httpx.Response) -> bool:
    """The session gate's refusal: a GET redirected (303) to the sign-in, an HTMX request's 401
    with HX-Redirect to it, or any other request's plain 401."""
    if answer.headers.get("hx-redirect", "").startswith("/login"):
        return answer.status_code == 401
    if answer.status_code == 401:
        return True
    target = answer.headers.get("location", "")
    return answer.status_code == 303 and target.startswith("/login")


# Ids no row has. Fixed: they are in each test's name, which every worker must give the same.
DEVICE = "2c9e7b14-6d3f-4a85-b0c7-1e5f8a9d3b42"
PLAYLIST = "8a4d2f60-9b1c-4e73-a5d8-3c7e0b6f9142"

# Every signed-in router's pages, HTMX partials and form POSTs, the irreversible ones included.
REVOKED_REQUESTS = [
    ("GET", "/", None),
    ("GET", "/panel", None),
    ("GET", "/trends", None),
    ("GET", "/insights", None),
    ("GET", "/releases", None),
    ("GET", "/releases/content", None),
    ("GET", "/releases/change-logs", None),
    ("GET", "/releases/change-logs/content", None),
    ("GET", "/docs", None),
    ("GET", "/docs/ADMIN", None),
    ("GET", "/account/password", None),
    (
        "POST",
        "/account/password",
        {
            "current_password": PASSWORD,
            "new_password": "an-attacker-password-1",
            "new_password_confirm": "an-attacker-password-1",
        },
    ),
    ("GET", "/admin/", None),
    ("GET", "/admin/database", None),
    ("GET", "/admin/playlists", None),
    ("GET", f"/admin/devices/{DEVICE}", None),
    ("POST", f"/admin/devices/{DEVICE}", {"name": "x"}),
    ("POST", f"/admin/devices/{DEVICE}/delete", {}),
    ("POST", f"/admin/devices/{DEVICE}/disable", {}),
    ("POST", f"/admin/devices/{DEVICE}/key", {}),
    ("POST", "/admin/devices/claim", {"code": "ABCDEF"}),
    ("POST", "/admin/playlists", {"name": "attacker"}),
    ("POST", f"/admin/playlists/{PLAYLIST}", {"name": "attacker"}),
    ("POST", f"/admin/playlists/{PLAYLIST}/delete", {}),
    ("POST", "/logout", None),
]


@pytest.mark.parametrize(("method", "path", "form"), REVOKED_REQUESTS)
async def test_a_revoked_session_reaches_nothing(
    client: httpx.AsyncClient,
    db: AsyncSession,
    method: str,
    path: str,
    form: dict[str, str] | None,
) -> None:
    await _revoked(client, db)
    for hx in ({}, {"HX-Request": "true"}):
        answer = await client.request(method, path, data=form, headers=hx)
        assert _sent_to_sign_in(answer), (path, hx, answer.status_code, answer.headers)


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/admin"), ("GET", "/docs/"), ("HEAD", "/admin/"), ("OPTIONS", "/admin/")],
)
async def test_a_revoked_session_gets_no_page_by_a_path_variant(
    client: httpx.AsyncClient, db: AsyncSession, method: str, path: str
) -> None:
    await _revoked(client, db)
    answer = await client.request(method, path)
    assert answer.status_code != 200 or "<h1>" not in answer.text, (
        path,
        answer.status_code,
    )


FORCED_CHANGE_REQUESTS = [
    ("GET", "/"),
    ("GET", "/panel"),
    ("GET", "/trends"),
    ("GET", "/insights"),
    ("GET", "/releases/content"),
    ("GET", "/docs"),
    ("GET", "/admin/"),
    ("POST", "/admin/playlists"),
    ("POST", f"/admin/devices/{DEVICE}/delete"),
]


@pytest.mark.parametrize(("method", "path"), FORCED_CHANGE_REQUESTS)
async def test_a_forced_change_is_sent_to_the_form_everywhere(
    client: httpx.AsyncClient, db: AsyncSession, method: str, path: str
) -> None:
    await _sign_in(client, db, must_change=True)
    answer = await client.request(
        method, path, data={"name": "x"} if method == "POST" else None
    )
    target = answer.headers.get("location", "")
    # A page is sent to the change form; a POST, which cannot be redirected, is refused (403).
    sent = answer.status_code == 303 and target.startswith("/account/password")
    refused = method == "POST" and answer.status_code == 403
    assert sent or refused, (
        path,
        answer.status_code,
        answer.headers,
    )


async def test_control_a_forced_change_can_open_the_form(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _sign_in(client, db, must_change=True)
    assert (await client.get("/account/password")).status_code == 200


# ---- OTLP: the token first, then the Content-Type ---------------------------------------------


def _bearer() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.otlp.token.get_secret_value()}"}


@pytest.mark.parametrize("path", ["/api/v1/otlp/v1/metrics", "/api/v1/otlp/v1/logs"])
@pytest.mark.parametrize(
    ("content_type", "refused"),
    [
        (None, True),
        ("", True),
        ("text/plain", True),
        ("application/x-protobuf-evil", True),
        ("application/x-protobuf", False),
        ("Application/X-Protobuf; charset=utf-8", False),
        ("  application/json  ", False),
        ("APPLICATION/JSON;foo=bar", False),
    ],
)
async def test_otlp_content_type_answers_as_before(
    client: httpx.AsyncClient, path: str, content_type: str | None, refused: bool
) -> None:
    headers = _bearer()
    body = b"{}" if content_type and "json" in content_type.lower() else b""
    request = client.build_request("POST", path, headers=headers, content=body)
    if content_type is None:
        request.headers.pop("content-type", None)
    else:
        request.headers["Content-Type"] = content_type
    answer = await client.send(request)
    assert (answer.status_code == 415) is refused, (content_type, answer.status_code)


async def test_otlp_unknown_type_without_token_is_401_not_415(
    client: httpx.AsyncClient,
) -> None:
    answer = await client.post(
        "/api/v1/otlp/v1/metrics",
        headers={"Authorization": "Bearer wrong", "Content-Type": "text/plain"},
        content=b"",
    )
    assert answer.status_code == 401
