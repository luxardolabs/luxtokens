"""Adversarial review of LUXTOKENS-181 (the sign-in's device cookies, migration 017): the real
login and change routes over HTTPS (the __Host- cookie the browser keeps), a legacy users row
through migration 017, and 017's downgrade and upgrade on a populated table."""

import uuid
from collections.abc import Iterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.main import app
from app.models.user_model import User
from app.services.core.admin_bootstrap_core_service import (
    DEVICE_COOKIE_NAME,
    AdminBootstrapCoreService,
)
from tests.test_playlists import _alembic, to_head
from tests.test_sign_in_device_cookie import (
    OWNER,
    PASSWORD,
    _owner,
    lock_out_strangers,
)

pytestmark = [pytest.mark.db]

NEW_PASSWORD = "a-new-choice-2026-adv!"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


def _browser() -> httpx.AsyncClient:
    # https, as the edge serves it: the jar keeps and sends Secure (__Host-) cookies only there
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://localhost",
        follow_redirects=False,
    )


async def _login(client: httpx.AsyncClient, password: str) -> int:
    answer = await client.post("/login", data={"login": OWNER, "password": password})
    return answer.status_code


# ---- control: the browser the owner signed in from gets through a stranger's flood -----------


async def test_control_the_signed_in_browser_keeps_its_cookie_and_beats_the_lockout(
    db: AsyncSession,
) -> None:
    user = await _owner(db)
    async with _browser() as mine, _browser() as stranger:
        assert await _login(mine, PASSWORD) == 303
        assert DEVICE_COOKIE_NAME in mine.cookies
        # a sign-out keeps the browser trusted
        assert (await mine.post("/logout")).status_code == 303
        await lock_out_strangers(user)
        assert await _login(stranger, PASSWORD) == 401
        assert await _login(mine, PASSWORD) == 303


# ---- (1) a change over the real routes: the old cookie is gone, the new one trusted -----------


async def test_a_change_over_http_revokes_the_old_cookie_and_trusts_the_new(
    db: AsyncSession,
) -> None:
    user = await _owner(db)
    async with _browser() as mine, _browser() as thief:
        assert await _login(mine, PASSWORD) == 303
        before = mine.cookies[DEVICE_COOKIE_NAME]
        changed = await mine.post(
            "/account/password",
            data={
                "current_password": PASSWORD,
                "new_password": NEW_PASSWORD,
                "new_password_confirm": NEW_PASSWORD,
            },
        )
        assert changed.status_code == 303, changed.status_code
        after = mine.cookies[DEVICE_COOKIE_NAME]
        assert after != before
        await lock_out_strangers(user)
        thief.cookies.set(DEVICE_COOKIE_NAME, before)
        assert await _login(thief, NEW_PASSWORD) == 401
        mine.cookies.clear()
        mine.cookies.set(DEVICE_COOKIE_NAME, after)
        assert await _login(mine, NEW_PASSWORD) == 303


# ---- (3) migration 017 on a populated users table -------------------------------------------


async def test_a_legacy_users_row_signs_in_after_017_and_gets_a_trusted_cookie(
    db: AsyncSession,
) -> None:
    conn = await db.connection()
    await conn.run_sync(_alembic, "downgrade", "016_device_clock_flip")
    await db.execute(
        text(
            "INSERT INTO users (id, username, password_hash, is_active, must_change_password)"
            " VALUES (:id, :login, :hash, true, false)"
        ),
        {"id": uuid.uuid4(), "login": OWNER, "hash": hash_password(PASSWORD)},
    )
    await to_head(db)
    db.expire_all()
    service = AdminBootstrapCoreService()
    user = await service.sign_in(db, OWNER, PASSWORD, client="192.0.2.9", device=None)
    assert isinstance(user, User)
    # 017 sets the cut-off to its own moment: a cookie minted after it is trusted.
    assert user.devices_valid_after is not None
    cookie = service.device_cookie(user)
    await lock_out_strangers(user)
    assert await service.sign_in(db, OWNER, PASSWORD, device=cookie) is not None


async def test_017_down_and_up_keeps_a_revoked_cookie_revoked(db: AsyncSession) -> None:
    """A rollback (017's downgrade) and the redeploy after it (its upgrade) leave the cut-off
    NULL: every cookie a password change revoked counts again."""
    service = AdminBootstrapCoreService()
    user = await _owner(db)
    stolen = service.device_cookie(user)
    assert await service.change_password(db, OWNER, PASSWORD, NEW_PASSWORD)
    await db.flush()
    await lock_out_strangers(user)
    assert await service.sign_in(db, OWNER, NEW_PASSWORD, device=stolen) is None
    conn = await db.connection()
    await conn.run_sync(_alembic, "downgrade", "016_device_clock_flip")
    await to_head(db)
    db.expire_all()
    assert await service.sign_in(db, OWNER, NEW_PASSWORD, device=stolen) is None, (
        "017's downgrade and upgrade revived a cookie the password change revoked"
    )
