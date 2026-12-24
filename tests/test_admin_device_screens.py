"""A display's screens (luxwx's playlist): each screen's own show time, set on the playlist the
display shows, which the config carries as `page_show_seconds` (a blank one follows
`rotate_seconds`), and the screen the display has on now, from its telemetry's `current_page`,
marked Current on its page."""

import re
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from tests.conftest import signed_in_client
from tests.test_admin_device import (
    API,
    MAC,
    STANDARD,
    config,
    display,
    input_value,
    playlist_form,
    row,
    show_playlist,
)

CURRENT = 'aria-current="true"'  # the Current badge's wrapper


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def report(
    client: httpx.AsyncClient,
    device_id: str,
    auth: dict[str, str],
    body: dict[str, object],
) -> None:
    answer = await client.post(f"{API}/{device_id}/telemetry", json=body, headers=auth)
    assert answer.status_code in (200, 201, 204), answer.text


def screen_row(page: str, label: str) -> str:
    """The display page's screen row for the screen labelled `label`."""
    found = re.search(rf">{label}[ <]", page)
    assert found is not None, label
    start = page.rindex("<li", 0, found.start())
    return page[start:].split("</li>", 1)[0]


async def test_a_screens_own_show_time_reaches_the_config_and_a_blank_one_follows_the_default(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    form = playlist_form(
        show_for_overview="45", show_for_requests="", rotate_seconds="20"
    )
    playlist_id = await show_playlist(admin, device_id, form)
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["page_show_seconds"] == {"overview": 45}
    assert data["rotate_seconds"] == 20
    page = (await admin.get(f"/admin/playlists/{playlist_id}")).text
    assert input_value(page, "show_for_overview") == "45"
    assert input_value(page, "show_for_requests") == ""


async def test_a_show_time_is_cleared_by_a_blank(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(
        admin, device_id, playlist_form(show_for_overview="45", show_for_hosts="90")
    )
    second = playlist_form(show_for_overview="", show_for_hosts="90")
    saved = await admin.post(f"/admin/playlists/{playlist_id}", data=second)
    assert saved.status_code == 303, saved.text
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["page_show_seconds"] == {"hosts": 90}


async def test_a_pending_key_reads_no_show_times(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    await show_playlist(admin, device_id, playlist_form(show_for_overview="45"))
    again = await admin.post(
        f"{API}/register",
        json={
            "mac_address": MAC,
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    pending = {"Authorization": f"Bearer {again.json()['data']['api_key']}"}
    data = (await config(admin, device_id, pending)).json()["data"]
    assert data["page_show_seconds"] == {}


async def test_the_screen_on_now_is_marked_current_from_the_displays_report(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    assert CURRENT not in (await admin.get(f"/admin/devices/{device_id}")).text
    await report(admin, device_id, auth, {"current_page": "sessions"})
    page = (await admin.get(f"/admin/devices/{device_id}")).text
    assert CURRENT in screen_row(page, "Sessions")
    assert page.count(CURRENT) == 1
    device = await row(db, device_id)
    assert device is not None and device.current_page == "sessions"


async def test_a_report_naming_a_screen_this_server_does_not_know_is_kept_without_it(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await report(admin, device_id, auth, {"current_page": "hosts"})
    await report(admin, device_id, auth, {"current_page": "weather", "wifi_rssi": -55})
    device = await row(db, device_id)
    assert device is not None
    assert device.current_page == "hosts"  # the last screen it named
    assert device.wifi_rssi == -55


async def test_the_reported_screen_stays_marked_when_its_playlist_drops_it(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The display shows it until its next config read: the page names it, marked Current, as
    a screen the playlist does not hold."""
    device_id, auth = await display(admin, db)
    await report(admin, device_id, auth, {"current_page": "hosts"})
    await show_playlist(
        admin, device_id, playlist_form([p for p in STANDARD if p != "hosts"])
    )
    page = (await admin.get(f"/admin/devices/{device_id}")).text
    hosts_row = screen_row(page, "Hosts")
    assert CURRENT in hosts_row and "not in this playlist" in hosts_row
    assert page.count(CURRENT) == 1
