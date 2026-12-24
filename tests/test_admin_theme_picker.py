"""A display's colors on its edit page (docs/ADMIN.md, "A display's page"): picked as the web's
Display settings pick them, a swatch per theme pack in that pack's own colors, and Dark or
Light; the choice saved is what the display's config answers."""

import re
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.services.core.device_core_service import DeviceCoreService, theme_packs
from tests.conftest import signed_in_client

API = "/api/v1/devices"
MAC = "70:B8:F6:99:00:01"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def display(client: httpx.AsyncClient, db: AsyncSession) -> tuple[str, str]:
    answer = await client.post(
        f"{API}/register",
        json={
            "mac_address": MAC,
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    assert answer.status_code == 201, answer.text
    data = answer.json()["data"]
    assert await DeviceCoreService(db).claim(data["claim_code"], "desk")
    await db.flush()
    return data["device_id"], data["api_key"]


def checked(page: str, name: str) -> list[str]:
    """The values of the radio buttons named `name` that the page draws checked."""
    return re.findall(rf'name="{name}" value="([^"]+)" checked', page)


async def test_the_edit_page_offers_each_pack_as_a_swatch_in_its_own_colors(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    page = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    for pack in theme_packs():
        assert f'name="theme_pack" value="{pack}"' in page, pack
        # Its preview, dark and light, each carries the pack's own colors.
        for scheme in ("dark", "light"):
            assert f'data-theme="{pack}" data-scheme="{scheme}"' in page, (pack, scheme)
    assert '<select name="theme_pack"' not in page  # no list of names
    assert checked(page, "theme_pack") == ["ember"]
    assert checked(page, "theme_scheme") == ["dark"]


async def test_a_swatch_picked_is_saved_and_reaches_the_display(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, key = await display(admin, db)
    form = {
        "name": "desk",
        "playlist_id": "",
        "time_format": "12h",
        "brightness_day": "80",
        "brightness_night": "20",
        "night_start_hour": "22",
        "night_end_hour": "7",
        "theme_pack": "fjord",
        "theme_scheme": "light",
        "auto_update": "1",
    }
    saved = await admin.post(f"/admin/devices/{device_id}", data=form)
    assert saved.status_code == 303, saved.text
    page = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    assert checked(page, "theme_pack") == ["fjord"]
    assert checked(page, "theme_scheme") == ["light"]
    config = await admin.get(
        f"{API}/{device_id}/config", headers={"Authorization": f"Bearer {key}"}
    )
    assert config.json()["data"]["theme"] == {"pack": "fjord", "scheme": "light"}
