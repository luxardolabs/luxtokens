"""A playlist's screen rows on save: a blank refresh is the screen's default, never a refused
save; the screen the display reported stays marked after its playlist drops it."""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.models.enum_model import DevicePage
from app.services.core.device_core_service import DEFAULT_PAGE_SECONDS
from tests.conftest import signed_in_client
from tests.test_admin_device import (
    API,
    STANDARD,
    config,
    display,
    playlist_form,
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


async def test_adv3_a_blank_refresh_is_the_screens_default_and_does_not_block_the_save(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The admin clears a screen's "Refresh every" (the field says blank is the default) and
    renames the playlist: the save stands, the screen refreshing at its default."""
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id)
    answer = await admin.post(
        f"/admin/playlists/{playlist_id}",
        data=playlist_form(name="kitchen screens", seconds_hosts=""),
    )
    assert answer.status_code == 303, answer.text
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["page_seconds"]["hosts"] == DEFAULT_PAGE_SECONDS[DevicePage("hosts")]
    page = (await admin.get(f"/admin/playlists/{playlist_id}")).text
    assert "kitchen screens" in page


async def test_adv3_control_a_filled_refresh_saves(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id)
    answer = await admin.post(
        f"/admin/playlists/{playlist_id}", data=playlist_form(seconds_hosts="45")
    )
    assert answer.status_code == 303
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["page_seconds"]["hosts"] == 45


async def test_adv3_the_reported_screen_is_marked_after_its_playlist_drops_it(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The display reports Hosts; the admin takes Hosts out of its playlist. Until the
    display's next config read (up to 5 min) it still shows Hosts, and the page marks it."""
    device_id, auth = await display(admin, db)
    r = await admin.post(
        f"{API}/{device_id}/telemetry", json={"current_page": "hosts"}, headers=auth
    )
    assert r.status_code < 300
    await show_playlist(
        admin, device_id, playlist_form([p for p in STANDARD if p != "hosts"])
    )
    page = (await admin.get(f"/admin/devices/{device_id}")).text
    assert "the last screen the display reported" in page
    assert page.count(BADGE) == 1
