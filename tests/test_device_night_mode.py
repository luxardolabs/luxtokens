"""A display's night (LUXTOKENS-108, docs/ADMIN.md "A display's page", docs/API.md "config"):
"At night" is dim, off, the clock or the clock in red, set per display on its edit page and
carried in /config as `night_mode`; a brightness of 0 is off, and the edit page says so; CLOCK is
a page id any playlist can show; migration 011 adds the setting with every display on dim."""

import re
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from tests.conftest import signed_in_client
from tests.test_admin_device import (
    config,
    display,
    playlist_form,
    row,
    settings_form,
    show_playlist,
)
from tests.test_playlists import _alembic, to_head

MODES = ["dim", "off", "clock", "red_clock"]


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def test_a_new_display_dims_at_night(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    assert (await config(admin, device_id, auth)).json()["data"]["night_mode"] == "dim"


@pytest.mark.parametrize("mode", MODES)
async def test_at_night_round_trips_through_admin_and_config(
    admin: httpx.AsyncClient, db: AsyncSession, mode: str
) -> None:
    device_id, auth = await display(admin, db)
    before = (await config(admin, device_id, auth)).json()["data"]["config_version"]
    saved = await admin.post(
        f"/admin/devices/{device_id}", data=settings_form(night_mode=mode)
    )
    assert saved.status_code == 303, saved.text
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["night_mode"] == mode
    assert (data["config_version"] != before) is (mode != "dim")
    device = await row(db, device_id)
    assert device is not None and device.night_mode.value == mode
    edit = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    assert f'<option value="{mode}" selected' in edit


async def test_an_unknown_night_mode_is_refused(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    refused = await admin.post(
        f"/admin/devices/{device_id}", data=settings_form(night_mode="disco")
    )
    assert refused.status_code == 422, refused.text
    device = await row(db, device_id)
    assert device is not None and device.night_mode.value == "dim"


async def test_the_edit_page_offers_every_night_and_says_0_is_off(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    edit = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    for label in ("Dim", "Off", "Show the clock", "Show the clock in red"):
        assert re.search(rf">\s*{label}\s*</option>", edit), label
    assert "0 turns the screen off; a touch lights it for 30 s" in edit


async def test_a_playlist_with_the_clock_is_saved_and_served(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await show_playlist(admin, device_id, playlist_form(["overview", "clock"]))
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["pages"] == ["overview", "clock"]
    assert data["page_seconds"]["clock"] == data["page_seconds"]["overview"]
    playlists = (await admin.get("/admin/playlists")).text
    assert "Clock" in playlists or "clock" in playlists


async def test_migration_011_adds_night_mode_with_every_display_on_dim(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    conn = await db.connection()
    await conn.run_sync(_alembic, "downgrade", "010_event_daily_rollup")
    gone = await db.execute(
        text(
            "SELECT 1 FROM information_schema.columns"
            " WHERE table_name = 'device' AND column_name = 'night_mode'"
        )
    )
    assert gone.all() == []
    await to_head(db)
    stored = await db.execute(text("SELECT night_mode FROM device"))
    assert stored.scalars().all() == ["dim"]
    assert (await config(admin, device_id, auth)).json()["data"]["night_mode"] == "dim"
    refused = await db.execute(
        text(
            "SELECT count(*) FROM information_schema.check_constraints"
            " WHERE constraint_name = 'ck_device_night_mode'"
        )
    )
    assert refused.scalar_one() == 1
