"""A display's flip clock (docs/ADMIN.md "A display's page", docs/API.md "config"): "Flip clock"
is a per-display checkbox on its edit page, off by default, carried in /config as `clock_flip`
and part of `config_version`; a pending key reads it off; migration 016 adds the setting with
every display off."""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from tests.conftest import signed_in_client
from tests.markup import elements, ticked
from tests.test_admin_device import config, display, row, settings_form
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


async def test_a_new_display_has_no_flip_clock(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    assert (await config(admin, device_id, auth)).json()["data"]["clock_flip"] is False


async def test_the_flip_clock_round_trips_through_admin_and_config(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    before = (await config(admin, device_id, auth)).json()["data"]["config_version"]
    on = await admin.post(
        f"/admin/devices/{device_id}", data=settings_form(clock_flip="1")
    )
    assert on.status_code == 303, on.text
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["clock_flip"] is True
    assert data["config_version"] != before
    device = await row(db, device_id)
    assert device is not None and device.clock_flip is True
    edit = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    assert ticked(edit, "clock_flip") == ["1"]
    detail = (await admin.get(f"/admin/devices/{device_id}")).text
    assert "Flip clock" in detail

    # Unticked, the box posts nothing: the setting is off again.
    off = await admin.post(f"/admin/devices/{device_id}", data=settings_form())
    assert off.status_code == 303, off.text
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["clock_flip"] is False
    assert data["config_version"] == before


async def test_the_edit_page_labels_and_explains_the_flip_clock(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    edit = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    assert elements(edit, "input", name="clock_flip", value="1")
    assert ticked(edit, "clock_flip") == []
    assert "<span>Flip clock</span>" in edit
    assert (
        "The clock's digits flip like a vintage split-flap clock when the time changes."
        in edit
    )


async def test_a_pending_key_reads_no_flip_clock(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    form = settings_form(clock_flip="1")
    assert (
        await admin.post(f"/admin/devices/{device_id}", data=form)
    ).status_code == 303
    again = await admin.post(
        "/api/v1/devices/register",
        json={
            "mac_address": "70:B8:F6:D0:00:01",
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    pending = {"Authorization": f"Bearer {again.json()['data']['api_key']}"}
    data = (await config(admin, device_id, pending)).json()["data"]
    assert data["clock_flip"] is False


async def test_migration_016_adds_clock_flip_with_every_display_off(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    conn = await db.connection()
    await conn.run_sync(_alembic, "downgrade", "015_device_power")
    gone = await db.execute(
        text(
            "SELECT 1 FROM information_schema.columns"
            " WHERE table_name = 'device' AND column_name = 'clock_flip'"
        )
    )
    assert gone.all() == []
    await to_head(db)
    stored = await db.execute(text("SELECT clock_flip FROM device"))
    assert stored.scalars().all() == [False]
    assert (await config(admin, device_id, auth)).json()["data"]["clock_flip"] is False
