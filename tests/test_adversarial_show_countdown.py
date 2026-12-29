"""Adversarial probes of LUXTOKENS-80 (playlist show_countdown)."""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from tests.conftest import signed_in_client
from tests.markup import ticked
from tests.test_admin_device import (
    API,
    MAC,
    config,
    display,
    playlist_form,
    raw_playlist,
    show_playlist,
)
from tests.test_playlists import _alembic, to_head


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def _countdown(
    admin: httpx.AsyncClient, device_id: str, auth: dict[str, str]
) -> bool:
    answer = await config(admin, device_id, auth)
    assert answer.status_code == 200, answer.text
    value: bool = answer.json()["data"]["show_countdown"]
    return value


# ---- 1 security: a waiting key, another display -------------------------------------------


async def test_waiting_key_reads_true_not_the_playlists_off(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await show_playlist(admin, device_id, playlist_form(name="Quiet"))
    assert await _countdown(admin, device_id, auth) is False
    replaced = await admin.post(
        f"/admin/devices/{device_id}/key", data={"confirmed": "1"}
    )
    assert replaced.status_code == 303, replaced.text
    again = await admin.post(
        f"{API}/register",
        json={
            "mac_address": MAC,
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    data = again.json()["data"]
    assert data["device_id"] == device_id
    new_auth = {"Authorization": f"Bearer {data['api_key']}"}
    waiting = (await config(admin, device_id, new_auth)).json()["data"]
    assert waiting["status"] == "unclaimed"
    assert waiting["show_countdown"] is True


async def test_another_displays_playlist_does_not_leak(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    one, one_auth = await display(admin, db)
    two, two_auth = await display(admin, db, mac="AA:BB:CC:DD:EE:02")
    await show_playlist(admin, one, playlist_form(name="Quiet"))
    assert await _countdown(admin, one, one_auth) is False
    assert await _countdown(admin, two, two_auth) is True


# ---- 2 data integrity --------------------------------------------------------------------


async def test_a_save_with_the_box_ticked_keeps_the_line_on(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(
        admin, device_id, playlist_form(name="Desk", show_countdown="1")
    )
    saved = await admin.post(
        f"/admin/playlists/{playlist_id}",
        data=playlist_form(name="Desk", rotate_seconds="15", show_countdown="1"),
    )
    assert saved.status_code == 303, saved.text
    assert await _countdown(admin, device_id, auth) is True


async def test_legacy_insert_without_the_column_reads_true(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """Rollback to pre-008 code with 008 applied: its INSERT names no show_countdown."""
    device_id, auth = await display(admin, db)
    playlist_id = await raw_playlist(db, device_id)
    await db.flush()
    assert await _countdown(admin, device_id, auth) is True
    page = (await admin.get(f"/admin/playlists/{playlist_id}")).text
    assert ticked(page, "show_countdown") == ["1"]


async def test_round_trip_through_007_downgrade_and_back(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await show_playlist(admin, device_id, playlist_form(name="Quiet"))
    conn = await db.connection()
    await conn.run_sync(_alembic, "downgrade", "006_device_playlists")
    await to_head(db)
    stored = await db.execute(text("SELECT show_countdown FROM device_playlist"))
    assert stored.scalars().all() == [True]
    assert await _countdown(admin, device_id, auth) is True


async def test_refused_save_keeps_the_box_as_posted(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    playlist_id = await show_playlist(
        admin, device_id, playlist_form(name="Desk", show_countdown="1")
    )
    off = await admin.post(
        f"/admin/playlists/{playlist_id}",
        data=playlist_form(name="", rotate_seconds="x"),
    )
    assert off.status_code == 422
    assert ticked(off.text, "show_countdown") == []
    on = await admin.post(
        f"/admin/playlists/{playlist_id}",
        data=playlist_form(name="", rotate_seconds="x", show_countdown="1"),
    )
    assert on.status_code == 422
    assert ticked(on.text, "show_countdown") == ["1"]
    stored = await db.execute(text("SELECT show_countdown FROM device_playlist"))
    assert stored.scalars().all() == [True]
