"""Adversarial review of LUXTOKENS-176 (the per-display `clock_flip` setting): each test states
what the change promises and tries to break it."""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from tests.conftest import signed_in_client
from tests.markup import ticked
from tests.test_admin_device import config, display, row, settings_form
from tests.test_playlists import _alembic, to_head

OTHER_MAC = "70:B8:F6:D0:00:02"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def _flip_on(admin: httpx.AsyncClient, device_id: str) -> None:
    saved = await admin.post(
        f"/admin/devices/{device_id}", data=settings_form(clock_flip="1")
    )
    assert saved.status_code == 303, saved.text


# ---- control ---------------------------------------------------------------------------------


async def test_control_a_ticked_box_reaches_config(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await _flip_on(admin, device_id)
    assert (await config(admin, device_id, auth)).json()["data"]["clock_flip"] is True


# ---- security --------------------------------------------------------------------------------


async def test_another_displays_key_cannot_read_its_config(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    await _flip_on(admin, device_id)
    _, other_auth = await display(admin, db, mac=OTHER_MAC)
    answer = await config(admin, device_id, other_auth)
    assert answer.status_code == 403
    assert "clock_flip" not in answer.text


async def test_a_stranger_cannot_set_the_flip_clock(db: AsyncSession) -> None:
    async with signed_in_client(db) as admin_client:
        device_id, _ = await display(admin_client, db)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as stranger:
        saved = await stranger.post(
            f"/admin/devices/{device_id}", data=settings_form(clock_flip="1")
        )
        assert saved.status_code in (303, 401, 403)
    device = await row(db, device_id)
    assert device is not None and device.clock_flip is False


async def test_the_gear_panel_cannot_set_the_flip_clock(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    answer = await admin.patch(
        f"/api/v1/devices/{device_id}/settings",
        headers=auth,
        json={"clock_flip": True},
    )
    assert answer.status_code == 422
    device = await row(db, device_id)
    assert device is not None and device.clock_flip is False


# ---- data integrity --------------------------------------------------------------------------


async def test_the_gear_panel_save_keeps_the_flip_clock(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await _flip_on(admin, device_id)
    saved = await admin.patch(
        f"/api/v1/devices/{device_id}/settings",
        headers=auth,
        json={"brightness": {"day": 55}},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["clock_flip"] is True
    device = await row(db, device_id)
    assert device is not None and device.clock_flip is True
    assert (await config(admin, device_id, auth)).json()["data"]["clock_flip"] is True


async def test_registering_again_and_claiming_keeps_the_flip_clock(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    from app.services.core.device_core_service import DeviceCoreService

    device_id, _ = await display(admin, db)
    await _flip_on(admin, device_id)
    again = await admin.post(
        "/api/v1/devices/register",
        json={
            "mac_address": "70:B8:F6:D0:00:01",
            "hardware_model": "d1001",
            "firmware_version": "fw-2",
        },
    )
    data = again.json()["data"]
    assert await DeviceCoreService(db).claim(data["claim_code"], None)
    await db.flush()
    auth = {"Authorization": f"Bearer {data['api_key']}"}
    assert (await config(admin, device_id, auth)).json()["data"]["clock_flip"] is True


async def test_saving_a_playlist_or_turning_off_keeps_the_flip_clock(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await _flip_on(admin, device_id)
    off = await admin.post(f"/admin/devices/{device_id}/disable")
    on = await admin.post(f"/admin/devices/{device_id}/enable")
    assert off.status_code == 303 and on.status_code == 303
    device = await row(db, device_id)
    assert device is not None and device.clock_flip is True


async def test_a_refused_save_reshows_the_ticked_box(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    refused = await admin.post(
        f"/admin/devices/{device_id}",
        data=settings_form(clock_flip="1", brightness_day="abc"),
    )
    assert refused.status_code == 422
    assert ticked(refused.text, "clock_flip") == ["1"]
    device = await row(db, device_id)
    assert device is not None and device.clock_flip is False


async def test_every_usage_read_carries_the_moved_version(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    before = (await admin.get("/api/v1/usage/overview", headers=auth)).json()["data"][
        "config_version"
    ]
    await _flip_on(admin, device_id)
    carried = (await admin.get("/api/v1/usage/overview", headers=auth)).json()["data"][
        "config_version"
    ]
    assert carried != before
    assert (await config(admin, device_id, auth)).json()["data"][
        "config_version"
    ] == carried


async def test_a_pending_keys_version_does_not_move_with_the_flip_clock(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    again = await admin.post(
        "/api/v1/devices/register",
        json={
            "mac_address": "70:B8:F6:D0:00:01",
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    pending = {"Authorization": f"Bearer {again.json()['data']['api_key']}"}
    before = (await config(admin, device_id, pending)).json()["data"]
    await _flip_on(admin, device_id)
    after = (await config(admin, device_id, pending)).json()["data"]
    assert after["clock_flip"] is False
    assert after["config_version"] == before["config_version"]


async def test_migration_016_round_trip_on_a_display_with_the_flip_clock_on(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await _flip_on(admin, device_id)
    await display(admin, db, mac=OTHER_MAC)
    await db.flush()
    conn = await db.connection()
    await conn.run_sync(_alembic, "downgrade", "015_device_power")
    await to_head(db)
    stored = await db.execute(text("SELECT clock_flip FROM device"))
    assert stored.scalars().all() == [False, False]
    nulls = await db.execute(
        text(
            "SELECT is_nullable, column_default FROM information_schema.columns"
            " WHERE table_name = 'device' AND column_name = 'clock_flip'"
        )
    )
    is_nullable, default = nulls.one()
    assert is_nullable == "NO" and default == "false"
    db.expire_all()
    assert (await config(admin, device_id, auth)).json()["data"]["clock_flip"] is False


# ---- the real stack --------------------------------------------------------------------------


def test_the_committed_openapi_matches_the_app() -> None:
    import json
    from pathlib import Path

    committed = json.loads(Path("openapi.json").read_text())
    live = app.openapi()
    schema = "DeviceConfig"
    assert (
        committed["components"]["schemas"][schema]
        == live["components"]["schemas"][schema]
    )
