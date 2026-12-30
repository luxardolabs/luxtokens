"""Attacks on the sign-in: forged and altered session tokens, paths around the gate, sessions after a
logout, a password change or a reset, cross-site posts and leaks. Each test asserts the safe
behaviour, so a failure is a break."""

import base64
import hashlib
import hmac
import json
import logging
from collections.abc import AsyncIterator, Iterator
from urllib.parse import urlencode
from uuid import uuid4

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
from app.services.core.admin_bootstrap_core_service import AdminBootstrapCoreService

USERNAME = "deskadmin"
PASSWORD = "test-password"
NEW_PASSWORD = "an-adversarial-new-password-1"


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


async def _sign_in(client: httpx.AsyncClient, password: str = PASSWORD) -> str:
    answer = await client.post("/login", data={"login": USERNAME, "password": password})
    token = answer.cookies.get("__Host-session")
    assert token, answer.status_code
    client.cookies.clear()
    client.cookies.set("__Host-session", token)
    return token


def _b64(obj: dict[str, object]) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


# ---- 1. paths that might slip the gate ---------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/admin"),
        ("GET", "//admin/"),
        ("GET", "/admin//"),
        ("GET", "/ADMIN/"),
        ("GET", "/%61dmin/"),
        ("GET", "/admin/%2e%2e/admin/"),
        ("GET", "/admin/?x=1"),
        ("GET", "/admin/;x"),
        ("HEAD", "/admin/"),
        ("GET", "/account/password/"),
        ("GET", "/account//password"),
        ("GET", "/%61ccount/password"),
        ("POST", "/logout/"),
        ("POST", "/%6cogout"),
        ("GET", "/static/../admin/"),
    ],
)
async def test_no_path_variant_serves_an_admin_page_without_a_session(
    client: httpx.AsyncClient, db: AsyncSession, method: str, path: str
) -> None:
    await _admin(db)
    answer = await client.request(method, path)
    assert answer.status_code != 200 or "<h1>displays</h1>" not in answer.text, (
        path,
        answer.text[:200],
    )
    assert (
        "Change password" not in answer.text and "current_password" not in answer.text
    )


# ---- 2. forged tokens --------------------------------------------------------------------------


async def test_forged_tokens_are_refused(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    real = await _sign_in(client)
    body, _, signature = real.partition(".")
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    other = _b64({**claims, "sub": str(uuid4())})
    forged = {
        "other_key": body
        + "."
        + base64.urlsafe_b64encode(
            hmac.new(b"x" * 40, body.encode(), hashlib.sha256).digest()
        )
        .rstrip(b"=")
        .decode(),
        "alg_none": _b64({"alg": "none", "typ": "JWT"}) + "." + _b64(claims) + ".",
        "other_user": f"{other}.{signature}",
        "truncated": real[:-1],
        "doubled": real + real,
        "empty": "",
    }
    for name, token in forged.items():
        client.cookies.clear()
        client.cookies.set("__Host-session", token)
        answer = await client.get("/admin/")
        assert answer.status_code in (303,), (name, answer.status_code)
        assert answer.headers["location"] == "/login?next_path=%2Fadmin%2F", name
    # Control: the token the real sign-in issued is honoured.
    client.cookies.clear()
    client.cookies.set("__Host-session", real)
    assert (await client.get("/admin/")).status_code == 200


# ---- 3. cross-site POSTs with a live session ---------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        {"Origin": "https://evil.example"},
        {"Referer": "https://evil.example/x"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
    ],
)
async def test_cross_site_posts_with_a_session_are_refused(
    client: httpx.AsyncClient, db: AsyncSession, headers: dict[str, str]
) -> None:
    await _admin(db)
    await _sign_in(client)
    out = await client.post("/logout", headers=headers)
    assert out.status_code == 403, out.status_code
    change = await client.post(
        "/account/password",
        data={
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "new_password_confirm": NEW_PASSWORD,
        },
        headers=headers,
    )
    assert change.status_code == 403, change.status_code
    # Control: the session is still good, same-origin.
    assert (await client.get("/admin/")).status_code == 200


# ---- 4. a password echoed or logged -----------------------------------------------------------


async def test_a_bad_change_form_does_not_echo_the_passwords(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    await _sign_in(client)
    answer = await client.post(
        "/account/password",
        data={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert answer.status_code in (400, 422), answer.status_code
    assert PASSWORD not in answer.text and NEW_PASSWORD not in answer.text, answer.text[
        :500
    ]


async def test_no_password_or_token_reaches_the_log(
    client: httpx.AsyncClient,
    db: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    await _admin(db)
    await client.post(
        "/login", data={"login": USERNAME, "password": "wrong-secret-guess"}
    )
    token = await _sign_in(client)
    await client.post(
        "/account/password",
        data={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
    )
    await client.post(
        "/account/password",
        data={
            "current_password": "wrong-current-pw",
            "new_password": NEW_PASSWORD,
            "new_password_confirm": NEW_PASSWORD,
        },
    )
    await client.post(
        "/account/password",
        data={
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "new_password_confirm": NEW_PASSWORD,
        },
    )
    out = capsys.readouterr()
    text = caplog.text + out.out + out.err
    for secret in (
        "wrong-secret-guess",
        PASSWORD,
        NEW_PASSWORD,
        "wrong-current-pw",
        token,
        settings.SECRET_KEY,
    ):
        assert secret not in text, secret


# ---- 5. sessions that must not survive ---------------------------------------------------------


async def test_a_token_from_before_a_password_change_cannot_act(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    stolen = await _sign_in(client)
    answer = await client.post(
        "/account/password",
        data={
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "new_password_confirm": NEW_PASSWORD,
        },
    )
    assert answer.status_code == 303
    client.cookies.clear()
    client.cookies.set("__Host-session", stolen)
    for method, path in (
        ("GET", "/admin/"),
        ("GET", "/account/password"),
        ("POST", "/logout"),
    ):
        refused = await client.request(method, path)
        assert (refused.status_code, refused.headers.get("location")) == (
            (303, f"/login?{urlencode({'next_path': path})}")
            if method == "GET"
            else (303, "/login")
        ), path
    again = await client.post(
        "/account/password",
        data={
            "current_password": NEW_PASSWORD,
            "new_password": PASSWORD + "-x",
            "new_password_confirm": PASSWORD + "-x",
        },
    )
    assert again.status_code == 401
    client.cookies.clear()
    # Control: the new password still signs in (the stolen token changed nothing).
    await _sign_in(client, password=NEW_PASSWORD)
    assert (await client.get("/admin/")).status_code == 200


async def test_a_token_from_before_a_reset_is_refused(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    stolen = await _sign_in(client)
    assert (await client.get("/admin/")).status_code == 200
    await AdminBootstrapCoreService().reset_password(db, USERNAME)
    await db.flush()
    client.cookies.clear()
    client.cookies.set("__Host-session", stolen)
    answer = await client.get("/admin/")
    assert (answer.status_code, answer.headers.get("location")) == (
        303,
        "/login?next_path=%2Fadmin%2F",
    )


async def test_a_deactivated_user_s_token_is_refused(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    user = await _admin(db)
    await _sign_in(client)
    user.is_active = False
    await db.flush()
    answer = await client.get("/admin/")
    assert (answer.status_code, answer.headers.get("location")) == (
        303,
        "/login?next_path=%2Fadmin%2F",
    )


async def test_logout_then_sign_in_again_works(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """Control for the revocation cut-off: a sign-in right after a logout is not refused."""
    await _admin(db)
    await _sign_in(client)
    assert (await client.post("/logout")).status_code == 303
    await _sign_in(client)
    assert (await client.get("/admin/")).status_code == 200


# ---- 6. the forced change cannot be skipped ----------------------------------------------------


@pytest.mark.parametrize("path", ["/admin/", "/admin/?next_path=/x", "/admin"])
async def test_a_seeded_password_cannot_skip_the_change_form(
    client: httpx.AsyncClient, db: AsyncSession, path: str
) -> None:
    await _admin(db, must_change=True)
    await _sign_in(client)
    answer = await client.get(path)
    assert answer.status_code in (303, 307), answer.status_code
    assert "<h1>displays</h1>" not in answer.text


async def test_login_redirect_is_never_off_site(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _admin(db)
    for query in (
        "?next_path=https://evil.example",
        "?next_path=//evil.example",
        "?redirect=//evil",
    ):
        answer = await client.post(
            "/login" + query, data={"login": USERNAME, "password": PASSWORD}
        )
        assert answer.headers["location"] == "/", answer.headers["location"]
        limiter.reset()


# ---- 7. the real stack -------------------------------------------------------------------------


async def test_a_browser_on_the_tls_edge_can_sign_in(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """Behind the edge the browser's Origin is https while the app (without X-Forwarded-Proto)
    sees http: does the same-origin gate still let the admin sign in?"""
    await _admin(db)
    answer = await client.post(
        "/login",
        data={"login": USERNAME, "password": PASSWORD},
        headers={"Origin": "https://localhost", "Sec-Fetch-Site": "same-origin"},
    )
    assert answer.status_code == 303, answer.status_code


@pytest.mark.parametrize(
    "argv",
    [
        ["-m", "app.cli", "--help"],
        ["-m", "app.scripts.dev_sync", "--help"],
        ["-m", "app.scripts.device_frames", "--help"],
        ["-m", "app.scripts.device_crashes", "--help"],
    ],
)
def test_standalone_entry_points_import(argv: list[str]) -> None:
    import subprocess
    import sys

    done = subprocess.run(
        [sys.executable, *argv], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr[-2000:]


@pytest.mark.parametrize(
    "key",
    [
        pytest.param("x" * 31, id="control-31-chars"),
        pytest.param(" " * 40, id="whitespace-only"),
        pytest.param("\t" * 32, id="tabs-only"),
    ],
)
def test_a_weak_secret_key_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    from pydantic import ValidationError

    from app.core.config import Settings

    monkeypatch.setenv("SECRET_KEY", key)
    with pytest.raises(ValidationError):
        Settings()
