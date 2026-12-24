"""Adversarial probes on the session-layer swap (LUXTOKENS-166). Each test asserts the safe
behaviour, so a failure is a break; each family carries a control that must pass."""

import logging
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.crud import admin_bootstrap_crud
from app.main import app
from app.models.user_model import User
from tests.test_admin_device import display, row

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


async def _admin(db: AsyncSession, *, must_change: bool = False) -> User:
    await admin_bootstrap_crud.add_admin(
        db, USERNAME, hash_password(PASSWORD), must_change_password=must_change
    )
    await db.flush()
    return (
        await db.execute(select(User).where(User.username == USERNAME))
    ).scalar_one()


async def _sign_in(client: httpx.AsyncClient) -> httpx.Response:
    answer = await client.post("/login", data={"login": USERNAME, "password": PASSWORD})
    token = answer.cookies.get(COOKIE)
    assert token, answer.status_code
    client.cookies.clear()
    client.cookies.set(COOKIE, token)
    return answer


PAGES = [
    "/",
    "/trends",
    "/breakdowns",
    "/insights",
    "/report",
    "/releases",
    "/docs",
    "/admin/",
    "/admin/devices/claim",
    "/admin/devices/claim/ABC123",
    "/admin/devices/claim/ABC123/",
    "/admin/devices/claim/verify",
    "/admin/devices/claim/%2e%2e",
    "/admin/devices/claim/ABC%2F123",
    "/admin/install/lxcfg.bin",
    "/admin/firmware",
    "/admin/database",
    "/account/password",
    "/static/../admin/",
    "/api/../admin/",
    "/api/v1/../../admin/",
    "/health/live/../../admin/",
]


# ---- 1. no page without a session, any method --------------------------------------------------


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
@pytest.mark.parametrize("path", PAGES)
async def test_no_page_answers_200_without_a_session(
    client: httpx.AsyncClient, db: AsyncSession, method: str, path: str
) -> None:
    await _admin(db)
    answer = await client.request(method, path)
    assert answer.status_code != 200, (
        method,
        path,
        answer.status_code,
        answer.text[:200],
    )


async def test_control_the_claim_code_page_serves_signed_in(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    await _sign_in(client)
    answer = await client.get("/admin/devices/claim/ABC123")
    assert answer.status_code == 200 and 'value="ABC123"' in answer.text, answer.text[
        :300
    ]


async def test_signed_out_claim_link_returns_with_its_code(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    sent = await client.get("/admin/devices/claim/ABC123")
    assert sent.status_code == 303, sent.status_code
    location = sent.headers["location"]
    assert location.startswith("/login?"), location
    form = await client.get(location)
    assert form.status_code == 200, form.status_code
    import re

    hidden = re.search(r'name="next_path" value="([^"]*)"', form.text)
    assert hidden, form.text[:500]
    login = await client.post(
        "/login",
        data={"login": USERNAME, "password": PASSWORD, "next_path": hidden.group(1)},
    )
    assert login.headers["location"] == "/admin/devices/claim/ABC123", login.headers


# ---- 2. what the old users table holds ---------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/trends",
        "/docs",
        "/admin/devices/claim/ABC123",
        "/admin/install/lxcfg.bin",
    ],
)
async def test_a_seeded_password_reaches_no_page_but_the_change_form(
    client: httpx.AsyncClient, db: AsyncSession, path: str
) -> None:
    await _admin(db, must_change=True)
    await _sign_in(client)
    answer = await client.get(path)
    assert answer.status_code in (303, 307), (path, answer.status_code)
    assert answer.headers["location"].startswith("/account/password"), answer.headers


async def test_a_disabled_user_s_live_session_ends(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    user = await _admin(db)
    await _sign_in(client)
    assert (await client.get("/admin/")).status_code == 200  # control
    user.is_active = False
    await db.flush()
    answer = await client.get("/admin/")
    assert answer.status_code != 200, answer.status_code


async def test_an_old_revocation_stamp_does_not_lock_the_admin_out(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    user = await _admin(db)
    user.sessions_valid_after = datetime.now(UTC) - timedelta(days=3)
    await db.flush()
    await _sign_in(client)
    assert (await client.get("/admin/")).status_code == 200


# ---- 3. the irreversible POSTs -----------------------------------------------------------------


@pytest.mark.parametrize("action", ["delete", "key", "disable"])
async def test_a_cross_site_post_with_a_session_changes_no_display(
    client: httpx.AsyncClient, db: AsyncSession, action: str
) -> None:
    await _admin(db)
    device_id, _ = await display(client, db)
    await _sign_in(client)
    answer = await client.post(
        f"/admin/devices/{device_id}/{action}",
        data={"confirmed": "1"},
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert answer.status_code in (403, 400), answer.status_code
    device = await row(db, device_id)
    assert device is not None and device.name == "desk"


@pytest.mark.parametrize("action", ["delete", "key", "disable"])
async def test_a_post_without_a_session_changes_no_display(
    client: httpx.AsyncClient, db: AsyncSession, action: str
) -> None:
    await _admin(db)
    device_id, _ = await display(client, db)
    answer = await client.post(
        f"/admin/devices/{device_id}/{action}", data={"confirmed": "1"}
    )
    assert answer.status_code in (401, 403, 303), answer.status_code
    device = await row(db, device_id)
    assert device is not None and device.name == "desk"


async def test_control_a_same_site_delete_with_a_session_works(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    device_id, _ = await display(client, db)
    await _sign_in(client)
    answer = await client.post(
        f"/admin/devices/{device_id}/delete", data={"confirmed": "1"}
    )
    assert answer.status_code == 303, answer.status_code
    assert await row(db, device_id) is None


async def test_setup_creates_no_second_admin(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    answer = await client.post(
        "/setup",
        data={"login": "intruder", "password": "x" * 20, "password_confirm": "x" * 20},
    )
    assert answer.status_code != 200 or "intruder" not in answer.text
    assert await admin_bootstrap_crud.count_users(db) == 1


# ---- 1b. secrets in logs and responses ---------------------------------------------------------


async def test_no_password_token_or_key_reaches_a_log_line(
    client: httpx.AsyncClient, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    await _admin(db)
    caplog.set_level(logging.DEBUG)
    await client.post(
        "/login", data={"login": USERNAME, "password": "wrong-" + PASSWORD}
    )
    limiter.reset()
    answer = await _sign_in(client)
    token = answer.cookies.get(COOKIE)
    await client.get("/admin/devices/claim/ABC123")
    await client.post("/logout")
    text = "\n".join(r.getMessage() + repr(r.__dict__) for r in caplog.records)
    assert caplog.records, "control: something was logged"
    assert PASSWORD not in text
    assert token and token not in text
    assert settings.SECRET_KEY not in text


async def test_no_secret_reaches_a_page(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    await _sign_in(client)
    for path in ("/", "/admin/", "/docs", "/admin/database", "/account/password"):
        answer = await client.get(path)
        assert answer.status_code == 200, (path, answer.status_code)
        assert settings.SECRET_KEY not in answer.text, path
        assert client.cookies.get(COOKIE) not in answer.text, path


# ---- 5. a key the documented generators draw starts the app -------------------------------------
# docs/ADMIN.md's generator, token_urlsafe(48), and the token_urlsafe(32) of earlier runbooks. A hex
# key (16 characters) is no documented generator, but one token_hex(32) can draw starts the app too:
# the session layer's SecretKey refuses a key over half one character, never an honest draw.


def test_a_hex_key_with_one_character_seventeen_times_is_accepted() -> None:
    from app.core.session_secret import secret_key_problem

    # 64 hex characters, 16 of them distinct, "0" in 17 places: token_hex(32) draws such a key
    # about once in 230,000.
    assert secret_key_problem("0" * 17 + "123456789abcdef" * 3 + "12") == ""


@pytest.mark.parametrize("size", [32, 48])
def test_generated_keys_are_accepted(size: int) -> None:
    import secrets

    from app.core.session_secret import secret_key_problem

    refused = []
    for _ in range(20000):
        key = secrets.token_urlsafe(size)
        problem = secret_key_problem(key)
        if problem:
            refused.append(problem)
    assert not refused, (len(refused), sorted(set(refused)))


# ---- 4. the 401 handler: an API caller gets JSON, never the login page -------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/usage/today"),
        ("POST", "/api/v1/otlp/v1/metrics"),
        ("GET", "/api/v1/devices/00000000-0000-0000-0000-000000000000/config"),
    ],
)
@pytest.mark.parametrize("htmx", [False, True])
async def test_an_api_401_is_json_not_a_sign_in_redirect(
    client: httpx.AsyncClient, method: str, path: str, htmx: bool
) -> None:
    headers = {"Authorization": "Bearer not-a-real-credential"}
    if htmx:
        headers["HX-Request"] = "true"
    answer = await client.request(method, path, headers=headers, content=b"")
    assert answer.status_code in (401, 403, 404), (path, answer.status_code)
    assert "hx-redirect" not in answer.headers, answer.headers
    assert "location" not in answer.headers, answer.headers
    assert answer.headers["content-type"].startswith("application/json"), answer.headers


async def test_a_signed_out_htmx_request_is_sent_to_sign_in(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    answer = await client.get(
        "/admin/devices/claim/ABC123", headers={"HX-Request": "true"}
    )
    assert answer.status_code != 200
    target = answer.headers.get("hx-redirect") or answer.headers.get("location") or ""
    assert target.startswith("/login"), answer.headers
