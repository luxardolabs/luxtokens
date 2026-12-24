"""Attacks on the sign-in's settings and messages: guessable secret keys, the locked password
change, hostile usernames and device strings on the admin's page. Each test asserts the safe
behaviour, so a failure is a break; the controls must pass."""

import secrets
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.crud import admin_bootstrap_crud
from app.main import app
from app.services.core import admin_bootstrap_core_service as bootstrap_core

USERNAME = "deskadmin"
PASSWORD = "test-password"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    # The change lockout counts per stored hash: each test's admin has a fresh argon2 hash
    # (its own salt), so no test inherits another's count.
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


async def _sign_in(client: httpx.AsyncClient) -> str:
    answer = await client.post("/login", data={"login": USERNAME, "password": PASSWORD})
    token = answer.cookies.get("__Host-session")
    assert token, answer.status_code
    client.cookies.clear()
    client.cookies.set("__Host-session", token)
    return token


def _with_secret(value: str) -> None:
    """Validate `value` as SECRET_KEY through the Settings model's own field validation."""
    Settings.__pydantic_validator__.validate_assignment(
        settings.model_copy(), "SECRET_KEY", value
    )


# ---- 1. the SECRET_KEY fix: it refuses whitespace, but not a key anyone can guess ---------------


def test_control_secret_key_random_accepted() -> None:
    _with_secret(secrets.token_urlsafe(32))


def test_control_secret_key_whitespace_refused() -> None:
    with pytest.raises(ValidationError):
        _with_secret(" " * 40)


@pytest.mark.parametrize(
    "guessable",
    [
        "a" * 32,
        "changemechangemechangemechangeme",
        "0" * 64,
    ],
)
def test_secret_key_guessable_refused(guessable: str) -> None:
    """A key of one repeated character or a placeholder phrase is a key anyone can guess, and with
    it anyone on the LAN forges an admin session cookie (HS256)."""
    with pytest.raises(ValidationError):
        _with_secret(guessable)


# ---- 2. the change's lockout: a locked account is told its correct password is wrong ----------


async def _change(client: httpx.AsyncClient, current: str) -> httpx.Response:
    limiter.reset()  # the route's 5/minute is not what this probes
    return await client.post(
        "/account/password",
        data={
            "current_password": current,
            "new_password": "a-brand-new-password-1",
            "new_password_confirm": "a-brand-new-password-1",
        },
    )


@pytest.mark.asyncio
async def test_control_change_with_right_password_works(
    db: AsyncSession, client: httpx.AsyncClient
) -> None:
    await _admin(db)
    await _sign_in(client)
    answer = await _change(client, PASSWORD)
    assert answer.status_code == 303, answer.text


@pytest.mark.asyncio
async def test_locked_change_does_not_say_wrong_password(
    db: AsyncSession, client: httpx.AsyncClient
) -> None:
    """After CHANGE_ATTEMPTS wrong current passwords the change is refused UNCHECKED
    (CurrentPasswordLockedError). The view catches it as its parent CurrentPasswordError and tells
    the admin who typed the RIGHT password that it 'is not correct'."""
    await _admin(db)
    await _sign_in(client)
    for _ in range(bootstrap_core.CHANGE_ATTEMPTS):
        wrong = await _change(client, "not-the-password-at-all")
        assert wrong.status_code == 400
    answer = await _change(client, PASSWORD)
    assert answer.status_code != 303  # locked: refused, as the standard says
    assert "current password is not correct" not in answer.text, (
        "a locked change tells the admin their correct password is wrong"
    )


# ---- 3. the gate compares the FULL path, the router the path below root_path -------------------


@pytest.mark.asyncio
async def test_admin_gate_holds_under_root_path(db: AsyncSession) -> None:
    """Served under a root path (uvicorn --root-path, an edge that mounts the app at a prefix), the
    router matches /admin/ beneath it, while AuthMiddleware and require_current_session compare
    request.url.path, which keeps the prefix."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, root_path="/lt"),
        base_url="http://localhost",
        follow_redirects=False,
    ) as anonymous:
        answer = await anonymous.get("/lt/admin/")
    assert answer.status_code in (303, 401, 404), (
        f"anonymous reached the admin page under a root path: {answer.status_code}"
    )
    assert "<h1>displays</h1>" not in answer.text


@pytest.mark.asyncio
async def test_control_admin_gate_holds_without_root_path(
    client: httpx.AsyncClient,
) -> None:
    answer = await client.get("/admin/")
    assert answer.status_code == 303


# ---- 4. controls: hostile login bytes and device strings -----------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("username", ["desk\x00admin", "\x00", "a" * 5000])
async def test_control_hostile_username_is_a_plain_refusal(
    db: AsyncSession, client: httpx.AsyncClient, username: str
) -> None:
    await _admin(db)
    answer = await client.post("/login", data={"login": username, "password": PASSWORD})
    assert answer.status_code == 401


@pytest.mark.asyncio
async def test_control_device_firmware_string_is_escaped_on_admin_page(
    db: AsyncSession, client: httpx.AsyncClient
) -> None:
    await _admin(db)
    registered = await client.post(
        "/api/v1/devices/register",
        json={
            "mac_address": "70:B8:F6:0D:00:01",
            "hardware_model": "d1001",
            "firmware_version": "<img src=x onerror=alert(1)>",
        },
    )
    await _sign_in(client)
    page = await client.get("/admin/")
    assert page.status_code == 200
    assert "<img src=x" not in page.text, registered.status_code
