"""A display's screens at their edges: a report's current_page of any JSON shape is a report,
never a 500; hand-edited show times are filtered and the page renders; a bad show time is
refused and changes nothing; the largest config fits the firmware's 8 KiB buffer; Current stays
on the last screen reported; a screen taken out of a playlist sends no show time."""

import json
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.services.core.device_core_service import palettes
from tests.conftest import signed_in_client
from tests.test_admin_device import (
    API,
    MAC,
    config,
    display,
    playlist_form,
    row,
    show_playlist,
)

ALL = [
    "overview",
    "sessions",
    "requests",
    "breakdown",
    "hosts",
    "today",
    "trends",
    "spark",
    "now",
    "month",
]


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        yield client


# ---- 1. telemetry current_page: an unhashable value ---------------------------------------


@pytest.mark.parametrize("bad", [["hosts"], {"page": "hosts"}])
async def test_adv_unhashable_current_page_is_a_4xx_not_a_500(
    admin: httpx.AsyncClient, db: AsyncSession, bad: object
) -> None:
    device_id, auth = await display(admin, db)
    answer = await admin.post(
        f"{API}/{device_id}/telemetry", json={"current_page": bad}, headers=auth
    )
    assert answer.status_code < 500, (answer.status_code, answer.text)


async def test_adv_control_a_hashable_unknown_current_page_is_accepted_as_null(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    answer = await admin.post(
        f"{API}/{device_id}/telemetry", json={"current_page": 7}, headers=auth
    )
    assert answer.status_code in (200, 201, 204), answer.text
    device = await row(db, device_id)
    assert device is not None and device.current_page is None


# ---- 2. legacy / hand-edited page_show_seconds ---------------------------------------------


async def test_adv_hand_edited_show_times_are_filtered_and_the_page_renders(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id)
    stored = {
        "overview": True,
        "hosts": 45.0,
        "sessions": "30",
        "trends": 99999,
        "weather": 10,
        "today": 60,
        "requests": 0,
        "breakdown": None,
    }
    await db.execute(
        text(
            "UPDATE device_playlist SET page_show_seconds = CAST(:j AS jsonb)"
            " WHERE id = CAST(:id AS uuid)"
        ),
        {"j": json.dumps(stored), "id": playlist_id},
    )
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["page_show_seconds"] == {"today": 60}
    for path in (f"/admin/devices/{device_id}", f"/admin/playlists/{playlist_id}"):
        page = await admin.get(path)
        assert page.status_code == 200, page.text


# ---- 3. the playlist form: refused show times -----------------------------------------------


@pytest.mark.parametrize("value", ["0", "3601", "-5", "abc", "1.5", "9" * 5000])
async def test_adv_a_bad_show_time_is_refused_with_422_and_changes_nothing(
    admin: httpx.AsyncClient, db: AsyncSession, value: str
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(
        admin, device_id, playlist_form(show_for_hosts="90")
    )
    answer = await admin.post(
        f"/admin/playlists/{playlist_id}", data=playlist_form(show_for_hosts=value)
    )
    assert answer.status_code == 422, (answer.status_code, answer.text[:300])
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["page_show_seconds"] == {"hosts": 90}


# ---- 4. the config answer's size, every screen given a show time ----------------------------


async def test_adv_largest_config_with_every_show_time_fits_8_kib(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id)
    await db.execute(
        text("UPDATE device SET name = :n WHERE id = CAST(:id AS uuid)"),
        {"n": "\U0001d54f" * 64, "id": device_id},
    )
    await db.execute(
        text(
            "UPDATE device_playlist SET name = :n, pages = CAST(:p AS text[]),"
            " page_seconds = CAST(:s AS jsonb), page_show_seconds = CAST(:s AS jsonb)"
            " WHERE id = CAST(:id AS uuid)"
        ),
        {
            "n": "\U0001d54f" * 64,
            "p": ALL,
            "s": json.dumps(dict.fromkeys(ALL, 3600)),
            "id": playlist_id,
        },
    )
    biggest = 0
    for pack, scheme in palettes():
        await db.execute(
            text(
                "UPDATE device SET theme_pack = :p, theme_scheme = :s WHERE id = CAST(:id AS uuid)"
            ),
            {"p": pack, "s": scheme.value, "id": device_id},
        )
        answer = await config(admin, device_id, auth)
        assert answer.status_code == 200
        assert len(answer.json()["data"]["page_show_seconds"]) == len(ALL)
        biggest = max(biggest, len(answer.content))
    assert biggest < 8192, biggest


async def test_adv_unhashable_current_page_without_any_key_is_not_a_500(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    answer = await admin.post(
        f"{API}/{device_id}/telemetry", json={"current_page": ["hosts"]}
    )
    assert answer.status_code < 500, (answer.status_code, answer.text)


async def test_adv_unhashable_current_page_with_a_pending_key_is_not_a_500(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    again = await admin.post(
        f"{API}/register",
        json={
            "mac_address": MAC,
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    pending = {"Authorization": f"Bearer {again.json()['data']['api_key']}"}
    answer = await admin.post(
        f"{API}/{device_id}/telemetry",
        json={"current_page": ["hosts"]},
        headers=pending,
    )
    assert answer.status_code < 500, (answer.status_code, answer.text)


async def test_adv_current_stays_on_the_last_screen_reported_and_says_so(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """A later report naming no screen (a firmware that does not report one) leaves Current on
    the last screen named, and the page says it is the last screen reported."""
    device_id, auth = await display(admin, db)
    for body in ({"current_page": "hosts"}, {"wifi_rssi": -50}):
        r = await admin.post(f"{API}/{device_id}/telemetry", json=body, headers=auth)
        assert r.status_code < 300
    page = (await admin.get(f"/admin/devices/{device_id}")).text
    assert page.count('aria-current="true"') == 1
    assert "Current: the last screen the display reported" in page


async def test_adv_a_dropped_screens_show_time_is_not_sent(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(
        admin, device_id, playlist_form(show_for_hosts="90")
    )
    fewer = playlist_form([p for p in ALL[:7] if p != "hosts"], show_for_hosts="90")
    saved = await admin.post(f"/admin/playlists/{playlist_id}", data=fewer)
    assert saved.status_code == 303, saved.text
    answer = await admin.get(f"{API}/{device_id}/config", headers=auth)
    assert answer.json()["data"]["page_show_seconds"] == {}
