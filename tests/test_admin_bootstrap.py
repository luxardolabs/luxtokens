"""Ported from luxcapital tests/data_access/test_admin_bootstrap.py. The first account is seeded once, on an EMPTY users table, and never re-applied.

FLEET-ADMIN-BOOTSTRAP-STANDARD (`fw.admin_bootstrap_safe`). The old startup seed upserted
AUTH__USERNAME / AUTH__PASSWORD on every boot, so the environment, not the owner, held the
real password, and a removed account came back.

Bite: seed without the empty-table branch (re-apply the env password when users exist) and
`test_an_existing_password_is_never_overwritten` goes red.
"""

import asyncio
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password, verify_password
from app.crud import admin_bootstrap_crud
from app.services.core import admin_bootstrap_core_service as core_module
from app.services.core.admin_bootstrap_core_service import (
    AdminBootstrapCoreService,
    BootstrapOutcome,
    CurrentPasswordError,
    PasswordPolicyError,
    UnknownUserError,
)

pytestmark = [pytest.mark.db]

OWNER = "owner"
SEED_PASSWORD = "seeded-password-123"


@pytest.fixture(autouse=True)
def _token_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "admin-setup-token"
    monkeypatch.setattr(core_module, "SETUP_TOKEN_FILE", path)
    return path


@pytest.fixture
def _seed_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", OWNER)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", SEED_PASSWORD)


@pytest.mark.usefixtures("_seed_env")
async def test_an_empty_table_is_seeded_with_a_forced_change(db: AsyncSession) -> None:
    result = await AdminBootstrapCoreService().bootstrap(db)
    assert result.outcome is BootstrapOutcome.SEEDED
    user = await admin_bootstrap_crud.get_by_login_for_update(db, OWNER)
    assert user is not None
    assert user.must_change_password is True
    assert verify_password(SEED_PASSWORD, user.password_hash)


@pytest.mark.usefixtures("_seed_env")
async def test_an_existing_password_is_never_overwritten(db: AsyncSession) -> None:
    owner_hash = hash_password("the-owners-own-choice")
    await admin_bootstrap_crud.add_admin(
        db, OWNER, owner_hash, must_change_password=False
    )
    result = await AdminBootstrapCoreService().bootstrap(db)
    assert result.outcome is BootstrapOutcome.USERS_EXIST
    user = await admin_bootstrap_crud.get_by_login_for_update(db, OWNER)
    assert user is not None
    assert user.password_hash == owner_hash
    assert user.must_change_password is False


async def test_no_seed_opens_setup_with_a_token(
    db: AsyncSession, _token_file: Path
) -> None:
    result = await AdminBootstrapCoreService().bootstrap(db)
    assert result.outcome is BootstrapOutcome.SETUP
    assert result.setup_token
    assert await asyncio.to_thread(_token_file.read_text) == result.setup_token
    assert await admin_bootstrap_crud.count_users(db) == 0


async def test_a_short_seed_password_is_rejected_not_seeded(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", OWNER)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "short")
    result = await AdminBootstrapCoreService().bootstrap(db)
    assert result.outcome is BootstrapOutcome.SEED_REJECTED
    assert await admin_bootstrap_crud.count_users(db) == 0


async def test_reset_password_issues_a_temporary_that_must_change(
    db: AsyncSession,
) -> None:
    await admin_bootstrap_crud.add_admin(
        db, OWNER, hash_password("forgotten-password"), must_change_password=False
    )
    temporary = await AdminBootstrapCoreService().reset_password(db, OWNER)
    user = await admin_bootstrap_crud.get_by_login_for_update(db, OWNER)
    assert user is not None
    assert verify_password(temporary, user.password_hash)
    assert user.must_change_password is True


async def test_reset_password_for_an_unknown_user_refuses(db: AsyncSession) -> None:
    with pytest.raises(UnknownUserError):
        await AdminBootstrapCoreService().reset_password(db, "nobody")


async def test_an_overlong_seed_login_is_rejected_not_seeded(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", "a" * 255)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", SEED_PASSWORD)
    result = await AdminBootstrapCoreService().bootstrap(db)
    assert result.outcome is BootstrapOutcome.SEED_REJECTED
    assert "longer than 254" in result.detail
    assert await admin_bootstrap_crud.count_users(db) == 0


async def test_a_seed_password_set_twice_is_refused_not_guessed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "password"
    await asyncio.to_thread(secret.write_text, "file-password-123\n")
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", OWNER)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", SEED_PASSWORD)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD_FILE", str(secret))
    result = await AdminBootstrapCoreService().bootstrap(db)
    assert result.outcome is BootstrapOutcome.SEED_REJECTED
    assert await admin_bootstrap_crud.count_users(db) == 0


async def test_a_seed_password_is_read_from_its_file(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "password"
    await asyncio.to_thread(secret.write_text, "file-password-123\n")
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", OWNER)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD_FILE", str(secret))
    result = await AdminBootstrapCoreService().bootstrap(db)
    assert result.outcome is BootstrapOutcome.SEEDED
    user = await admin_bootstrap_crud.get_by_login_for_update(db, OWNER)
    assert user is not None
    assert verify_password("file-password-123", user.password_hash)


async def test_an_unreadable_seed_password_file_is_rejected(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", OWNER)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD_FILE", str(tmp_path / "missing"))
    result = await AdminBootstrapCoreService().bootstrap(db)
    assert result.outcome is BootstrapOutcome.SEED_REJECTED
    assert "cannot be read" in result.detail


async def test_a_reset_ends_every_session_the_user_holds(db: AsyncSession) -> None:
    await admin_bootstrap_crud.add_admin(
        db, OWNER, hash_password("forgotten-password"), must_change_password=False
    )
    await AdminBootstrapCoreService().reset_password(db, OWNER)
    user = await admin_bootstrap_crud.get_by_login_for_update(db, OWNER)
    assert user is not None
    assert user.sessions_valid_after is not None


async def test_a_change_to_the_current_password_is_refused(db: AsyncSession) -> None:
    current = "the-current-password"
    await admin_bootstrap_crud.add_admin(
        db, OWNER, hash_password(current), must_change_password=True
    )
    with pytest.raises(PasswordPolicyError, match="is the current one"):
        await AdminBootstrapCoreService().change_password(db, OWNER, current, current)
    user = await admin_bootstrap_crud.get_by_login_for_update(db, OWNER)
    assert user is not None
    assert user.must_change_password is True


async def test_a_change_with_the_wrong_current_password_is_refused(
    db: AsyncSession,
) -> None:
    await admin_bootstrap_crud.add_admin(
        db, OWNER, hash_password("the-current-password"), must_change_password=False
    )
    with pytest.raises(CurrentPasswordError):
        await AdminBootstrapCoreService().change_password(
            db, OWNER, "not-the-password", "a-brand-new-password"
        )


async def test_setup_discards_its_token_once_users_exist(
    db: AsyncSession, _token_file: Path
) -> None:
    await asyncio.to_thread(_token_file.write_text, "left-over-token")
    await admin_bootstrap_crud.add_admin(
        db, OWNER, hash_password("the-current-password"), must_change_password=False
    )
    assert await AdminBootstrapCoreService().setup_open(db) is False
    assert not await asyncio.to_thread(_token_file.exists)
