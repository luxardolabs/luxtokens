"""The sign-in's device cookies (luxarch admin-bootstrap, FLEET-ADMIN-BOOTSTRAP-STANDARD; OWASP's
device-cookie protocol): a browser that signed in holds a cookie signed for the account, so a flood
of guesses from elsewhere, which locks every untrusted client of the account, never locks the owner
out of it; a cookie of another account, an aged, forged or malformed one is no trust; a password
set revokes every cookie of the account, and the browser that set it is trusted again."""

import time

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.crud import admin_bootstrap_crud
from app.main import app
from app.models.user_model import User
from app.services.core import admin_bootstrap_core_service as core
from app.services.core.admin_bootstrap_core_service import (
    DEVICE_COOKIE_MAX_AGE_SECONDS,
    DEVICE_COOKIE_NAME,
    SIGN_IN_ACCOUNT_MAX_FAILURES,
    SIGN_IN_MAX_DELAY_SECONDS,
    AdminBootstrapCoreService,
    sign_in_count_failed,
)

pytestmark = [pytest.mark.db]

OWNER = "owner"
PASSWORD = "the-owners-own-choice-1"


async def _owner(db: AsyncSession, login: str = OWNER) -> User:
    return await admin_bootstrap_crud.add_admin(
        db, login, hash_password(PASSWORD), must_change_password=False
    )


async def lock_out_strangers(user: User) -> None:
    """SIGN_IN_ACCOUNT_MAX_FAILURES wrong guesses from clients the account never signed in from."""
    for guess in range(SIGN_IN_ACCOUNT_MAX_FAILURES):
        await sign_in_count_failed(f"account:{user.id}", f"guess-{guess}")


async def test_a_trusted_browser_signs_in_while_strangers_are_locked_out(
    db: AsyncSession,
) -> None:
    service = AdminBootstrapCoreService()
    user = await _owner(db)
    cookie = service.device_cookie(user)
    assert cookie is not None and cookie.count(".") == 3
    await lock_out_strangers(user)
    # A client with no cookie, or a forged one, is refused unchecked: the right password included.
    assert await service.sign_in(db, OWNER, PASSWORD, device=None) is None
    forged = cookie[:-1] + ("0" if cookie[-1] != "0" else "1")
    assert await service.sign_in(db, OWNER, PASSWORD, device=forged) is None
    # The browser the owner signed in from is not.
    assert await service.sign_in(db, OWNER, PASSWORD, device=cookie) is not None


async def test_a_wrong_guess_from_a_trusted_browser_is_still_refused(
    db: AsyncSession,
) -> None:
    service = AdminBootstrapCoreService()
    user = await _owner(db)
    cookie = service.device_cookie(user)
    assert await service.sign_in(db, OWNER, "not-the-password", device=cookie) is None
    assert await service.sign_in(db, OWNER, PASSWORD, device=cookie) is not None


@pytest.mark.parametrize(
    "junk", ["", "a.b.c", "x" * 600, "a.b.notdigits." + "0" * 64, "a.b.1." + "z" * 64]
)
async def test_a_malformed_cookie_is_no_trust(db: AsyncSession, junk: str) -> None:
    service = AdminBootstrapCoreService()
    user = await _owner(db)
    await lock_out_strangers(user)
    assert await service.sign_in(db, OWNER, PASSWORD, device=junk) is None


async def test_another_account_s_cookie_is_no_trust(db: AsyncSession) -> None:
    service = AdminBootstrapCoreService()
    user = await _owner(db)
    other = await _owner(db, "someone-else")
    theirs = service.device_cookie(other)
    await lock_out_strangers(user)
    assert await service.sign_in(db, OWNER, PASSWORD, device=theirs) is None


async def test_a_cookie_past_its_lifetime_is_no_trust(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = AdminBootstrapCoreService()
    user = await _owner(db)
    minted_at = time.time() - DEVICE_COOKIE_MAX_AGE_SECONDS - 60
    monkeypatch.setattr(core.time, "time", lambda: minted_at)
    aged = service.device_cookie(user)
    monkeypatch.undo()
    await lock_out_strangers(user)
    assert await service.sign_in(db, OWNER, PASSWORD, device=aged) is None


async def test_a_password_change_revokes_every_cookie_and_trusts_the_new_one(
    db: AsyncSession,
) -> None:
    service = AdminBootstrapCoreService()
    user = await _owner(db)
    before = service.device_cookie(user)
    new_password = "a-new-choice-2025!"
    changed = await service.change_password(db, OWNER, PASSWORD, new_password)
    assert isinstance(changed, User)
    assert changed.devices_valid_after is not None
    after = service.device_cookie(changed)
    await lock_out_strangers(changed)
    assert await service.sign_in(db, OWNER, new_password, device=before) is None
    assert await service.sign_in(db, OWNER, new_password, device=after) is not None


async def test_device_cookies_are_off_without_a_long_enough_secret(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _owner(db)
    cookie = AdminBootstrapCoreService().device_cookie(user)
    monkeypatch.setattr(core, "device_cookie_secret", lambda: "short")
    assert AdminBootstrapCoreService().device_cookie(user) is None
    # A cookie signed before is no trust either: nothing can check it.
    await lock_out_strangers(user)
    assert (
        await AdminBootstrapCoreService().sign_in(db, OWNER, PASSWORD, device=cookie)
        is None
    )


async def test_a_recovery_password_gets_through_while_strangers_are_locked_out(
    db: AsyncSession,
) -> None:
    """A flood cannot keep the owner from recovering: the reset's temporary password, while its
    forced change is due, is checked through the untrusted lockout."""
    service = AdminBootstrapCoreService()
    user = await _owner(db)
    temporary = await service.reset_password(db, OWNER)
    await lock_out_strangers(user)
    assert await service.sign_in(db, OWNER, PASSWORD, device=None) is None
    assert await service.sign_in(db, OWNER, temporary, device=None) is not None


@pytest.mark.parametrize(
    "client", ["2001:db8:1234:5678::1", "::ffff:192.0.2.7", "192.0.2.7", "", "host:443"]
)
async def test_a_full_address_schedule_refuses_unchecked_and_frees_the_account_count(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, client: str
) -> None:
    await _owner(db)
    reserve = core.sign_in_reserve

    async def full(_db: AsyncSession, _key: str) -> float:
        return SIGN_IN_MAX_DELAY_SECONDS + 5.0

    monkeypatch.setattr(core, "sign_in_reserve", full)
    service = AdminBootstrapCoreService()
    assert (
        await service.sign_in(db, OWNER, PASSWORD, client=client, device=None) is None
    )
    # The refused attempt holds nothing against the account: the next one, the schedule free,
    # signs in.
    monkeypatch.setattr(core, "sign_in_reserve", reserve)
    assert (
        await service.sign_in(db, OWNER, PASSWORD, client=client, device=None)
        is not None
    )


async def test_signing_in_sets_the_device_cookie(db: AsyncSession) -> None:
    await _owner(db)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost"
    ) as client:
        answer = await client.post(
            "/login", data={"login": OWNER, "password": PASSWORD}
        )
    set_cookies = answer.headers.get_list("set-cookie")
    [device] = [c for c in set_cookies if c.startswith(f"{DEVICE_COOKIE_NAME}=")]
    for attribute in ("HttpOnly", "Secure", "Path=/", "SameSite=lax"):
        assert attribute.lower() in device.lower(), attribute
