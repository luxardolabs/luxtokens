"""A display's gear panel (LUXTOKENS-106, docs/API.md "Device API"): PATCH
/api/v1/devices/{id}/settings, with the display's own key, saves its brightness and theme, and
answers the config the display then draws with; /config lists the theme packs it can offer."""

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device
from app.models.enum_model import DeviceStatus
from app.services.core.device_core_service import DeviceCoreService, theme_packs
from tests.conftest import claimed_device_key

MAC = "70:B8:F6:0D:7E:57"  # claimed_device_key's display


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        yield c


async def display(db: AsyncSession, mac: str = MAC) -> Device:
    found = await db.scalar(
        select(Device)
        .where(Device.mac_address == mac)
        .execution_options(populate_existing=True)
    )
    assert found is not None
    return found


def other_pack(current: str) -> str:
    return next(p for p in theme_packs() if p != current)


async def test_the_config_lists_the_theme_packs(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await display(db)
    config = (await client.get(f"/api/v1/devices/{device.id}/config")).json()["data"]
    assert config["theme_packs"] == theme_packs()
    assert config["theme"]["pack"] in config["theme_packs"]


async def test_a_save_answers_the_config_and_moves_its_version(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await display(db)
    url = f"/api/v1/devices/{device.id}"
    before = (await client.get(f"{url}/config")).json()["data"]
    pack = other_pack(before["theme"]["pack"])
    answer = await client.patch(
        f"{url}/settings",
        json={
            "brightness": {"day": 55, "night": 0},
            "theme": {"pack": pack, "scheme": "light"},
        },
    )
    assert answer.status_code == 200, answer.text
    saved = answer.json()["data"]
    assert saved["brightness"]["day"] == 55 and saved["brightness"]["night"] == 0
    assert saved["theme"] == {"pack": pack, "scheme": "light"}
    assert saved["config_version"] != before["config_version"]

    fresh = (await client.get(f"{url}/config")).json()["data"]
    for key in ("server_time_utc",):
        saved.pop(key), fresh.pop(key)
    assert saved == fresh

    stored = await display(db)
    assert (stored.brightness_day, stored.brightness_night) == (55, 0)
    assert (stored.theme_pack, stored.theme_scheme.value) == (pack, "light")


async def test_a_partial_body_keeps_the_other_settings(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await display(db)
    before = (device.brightness_night, device.theme_pack, device.theme_scheme)
    hours = (device.night_start_hour, device.night_end_hour)
    answer = await client.patch(
        f"/api/v1/devices/{device.id}/settings", json={"brightness": {"day": 42}}
    )
    assert answer.status_code == 200, answer.text
    stored = await display(db)
    assert stored.brightness_day == 42
    assert (stored.brightness_night, stored.theme_pack, stored.theme_scheme) == before
    assert (stored.night_start_hour, stored.night_end_hour) == hours


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"brightness": {}},
        {"brightness": {"day": 101}},
        {"brightness": {"night": -1}},
        {"theme": {"pack": "no-such-pack"}},
        {"theme": {"scheme": "sepia"}},
        {"name": "renamed"},
        {"brightness": {"night_start_hour": 3}},
        {"auto_update": False},
    ],
)
async def test_anything_but_brightness_and_theme_is_refused(
    client: httpx.AsyncClient, db: AsyncSession, body: dict[str, object]
) -> None:
    device = await display(db)
    kept = (
        device.name,
        device.brightness_day,
        device.night_start_hour,
        device.auto_update,
    )
    answer = await client.patch(f"/api/v1/devices/{device.id}/settings", json=body)
    assert answer.status_code == 422, (body, answer.status_code, answer.text)
    stored = await display(db)
    assert (
        stored.name,
        stored.brightness_day,
        stored.night_start_hour,
        stored.auto_update,
    ) == kept


async def test_no_key_and_another_displays_key_are_refused(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await display(db)
    url = f"/api/v1/devices/{device.id}/settings"
    body = {"brightness": {"day": 10}}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost"
    ) as bare:
        assert (await bare.patch(url, json=body)).status_code == 401
        limiter.reset()
        other = await bare.post(
            "/api/v1/devices/register",
            json={
                "mac_address": "70:B8:F6:0D:7E:99",
                "hardware_model": "d1001",
                "firmware_version": "test",
            },
        )
        data = other.json()["data"]
        assert await DeviceCoreService(db).claim(data["claim_code"], None) is not None
        await db.flush()
        bare.headers["Authorization"] = f"Bearer {data['api_key']}"
        assert (await bare.patch(url, json=body)).status_code == 403
    assert (await display(db)).brightness_day != 10


@pytest.mark.parametrize("status", [DeviceStatus.DISABLED, DeviceStatus.UNCLAIMED])
async def test_only_an_active_display_saves(
    client: httpx.AsyncClient, db: AsyncSession, status: DeviceStatus
) -> None:
    device = await display(db)
    device.status = status
    await db.flush()
    answer = await client.patch(
        f"/api/v1/devices/{device.id}/settings", json={"brightness": {"day": 9}}
    )
    assert answer.status_code == 409, answer.text
    assert (await display(db)).brightness_day != 9


async def test_a_pending_key_cannot_save(db: AsyncSession) -> None:
    """A display waiting to be claimed again (New key) holds a pending key: it shows the claim
    screen, and is not yet shown, nor may it change, the display's settings."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        await claimed_device_key(c, db)
        device = await display(db)
        assert await DeviceCoreService(db).replace_key(device.id)
        await db.flush()
        limiter.reset()
        again = await c.post(
            "/api/v1/devices/register",
            json={
                "mac_address": MAC,
                "hardware_model": "d1001",
                "firmware_version": "test",
            },
        )
        assert again.status_code == 201, again.text
        pending = again.json()["data"]["api_key"]
        c.headers["Authorization"] = f"Bearer {pending}"
        answer = await c.patch(
            f"/api/v1/devices/{device.id}/settings", json={"brightness": {"day": 7}}
        )
        assert answer.status_code in (401, 409), answer.text
    assert (await display(db)).brightness_day != 7


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ('{"brightness": {"day": "55"}}', 422),
        ('{"brightness": {"day": true}}', 422),
        ('{"brightness": {"night": "0"}}', 422),
        ('{"brightness": {"day": 55}}', 200),
        ('{"brightness": {"day": null, "night": 30}}', 200),
    ],
)
async def test_a_level_is_a_whole_number_never_a_string_or_a_boolean(
    client: httpx.AsyncClient, db: AsyncSession, body: str, code: int
) -> None:
    device = await display(db)
    answer = await client.patch(
        f"/api/v1/devices/{device.id}/settings",
        content=body,
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == code, (body, answer.text)
