"""A display's screen rows: migration 004 round-trips on a device row, a playlist screen's cleared
show time is saved, Current is cleared when a re-registration is claimed, odd show times never
500."""

import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.services.core.device_core_service import DeviceCoreService
from tests.conftest import signed_in_client
from tests.test_admin_device import (
    API,
    MAC,
    config,
    display,
    input_value,
    playlist_form,
    raw_playlist,
    show_playlist,
)

BADGE = 'aria-current="true"'  # the Current badge's wrapper


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        yield client


# ---- 1. migration 004: downgrade then upgrade on a database holding a device row ----------


def _alembic(sync_conn: object, action: str, target: str) -> None:
    """Alembic on the test's own connection (env.py takes a passed connection)."""
    from alembic.config import Config

    from alembic import command

    cfg = Config("alembic.ini")
    cfg.attributes["connection"] = sync_conn
    getattr(command, action)(cfg, target)


async def test_adv2_migration_004_round_trips_on_a_device_row(db: AsyncSession) -> None:
    """Down past 004 and up again on a display with a playlist and a reported screen: the
    screen it reported goes (004 drops it), its playlist comes back with its screens and no
    show times (004 drops them; 007's downgrade had refilled the device's from the playlist)."""
    device_id = str(uuid.uuid4())
    await db.execute(
        text(
            """INSERT INTO device (id, mac_address, hardware_model, status, api_key_prefix,
        api_key_hash, brightness_day, brightness_night, night_start_hour, night_end_hour,
        theme_pack, theme_scheme, auto_update, current_page, current_page_at)
        VALUES (:id, '70:B8:F6:AD:00:02', 'd1001', 'active', :prefix, 'h',
        80, 20, 22, 7, 'ember', 'dark', true, 'hosts', now())"""
        ),
        {"id": device_id, "prefix": f"adv2{device_id[:8]}"},
    )
    await raw_playlist(
        db,
        device_id,
        pages="ARRAY['overview','hosts']",
        page_seconds='\'{"overview": 30, "hosts": 30}\'::jsonb',
        page_show_seconds="'{\"hosts\": 90}'::jsonb",
    )
    conn = await db.connection()
    await conn.run_sync(_alembic, "downgrade", "003_users")
    gone = await db.execute(
        text(
            "SELECT count(*) FROM information_schema.columns WHERE table_name = 'device' "
            "AND column_name IN ('page_show_seconds', 'current_page', 'current_page_at')"
        )
    )
    assert gone.scalar() == 0
    await conn.run_sync(_alembic, "upgrade", "head")
    got = await db.execute(
        text(
            "SELECT p.pages, p.page_seconds, p.page_show_seconds, d.current_page,"
            " d.current_page_at FROM device d JOIN device_playlist p ON p.id = d.playlist_id"
            " WHERE d.id = :id"
        ),
        {"id": device_id},
    )
    assert [tuple(r) for r in got] == [
        (["overview", "hosts"], {"overview": 30, "hosts": 30}, {}, None, None)
    ]


# ---- 2. clearing a screen's show time ----------------------------------------------------


async def test_adv2_clearing_a_screens_show_time_is_saved(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(
        admin, device_id, playlist_form(show_for_hosts="90")
    )
    second = await admin.post(
        f"/admin/playlists/{playlist_id}", data=playlist_form(show_for_hosts="")
    )
    assert second.status_code == 303
    data = (await config(admin, device_id, auth)).json()["data"]
    assert "hosts" not in data["page_show_seconds"]
    page = (await admin.get(f"/admin/playlists/{playlist_id}")).text
    assert input_value(page, "show_for_hosts") == ""


# ---- 3. Current after a re-registration is claimed --------------------------------------


async def test_adv2_a_claimed_reregistration_is_not_marked_current_before_it_reports(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The display reported Hosts; a stranger re-registers its MAC and the admin claims that
    code: the page marks Hosts Current for hardware that has reported nothing."""
    device_id, auth = await display(admin, db)
    r = await admin.post(
        f"{API}/{device_id}/telemetry", json={"current_page": "hosts"}, headers=auth
    )
    assert r.status_code < 300
    again = await admin.post(
        f"{API}/register",
        json={"mac_address": MAC, "hardware_model": "d1001", "firmware_version": "x"},
    )
    assert again.status_code == 201, again.text
    code = again.json()["data"]["claim_code"]
    assert await DeviceCoreService(db).claim(code, "desk")
    await db.flush()
    page = (await admin.get(f"/admin/devices/{device_id}")).text
    assert BADGE not in page


async def test_adv2_control_current_shows_after_a_report(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    r = await admin.post(
        f"{API}/{device_id}/telemetry", json={"current_page": "hosts"}, headers=auth
    )
    assert r.status_code < 300
    page = (await admin.get(f"/admin/devices/{device_id}")).text
    assert page.count(BADGE) == 1


# ---- 4. odd "Shows for" inputs: refused or stored, never a 500 --------------------------


@pytest.mark.parametrize(
    "value", ["-0", "0x10", "1_000", "9" * 5000, "1e3", "3601", "\x00"]
)
async def test_adv2_odd_show_for_inputs_are_never_a_500(
    admin: httpx.AsyncClient, value: str
) -> None:
    answer = await admin.post(
        "/admin/playlists", data=playlist_form(show_for_hosts=value)
    )
    assert answer.status_code in (303, 422), answer.status_code
