"""The device API's security properties, each pinned by a probe that fails when the property
breaks: the hash proves a key (not its lookup prefix), a pending key changes nothing on the device
and is drawn the default theme, a working display is not refused for another client's refused
keys at its address, a negative counter is stored as null with the rest of the report kept, a
code refresh counts as hearing from the device, and a device name fits the config answer."""

import secrets
import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device, DevicePlaylist, DeviceTelemetry
from app.services.core.device_core_service import (
    DEFAULT_ROTATE_SECONDS,
    DeviceCoreService,
)

API = "/api/v1/devices"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


def body(mac: str) -> dict[str, str]:
    return {"mac_address": mac, "hardware_model": "d1001", "firmware_version": "0.1.0"}


async def register(client: httpx.AsyncClient, mac: str) -> dict[str, str]:
    answer = await client.post(f"{API}/register", json=body(mac))
    assert answer.status_code == 201, answer.text
    data: dict[str, str] = answer.json()["data"]
    return data


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def config(
    client: httpx.AsyncClient, device: dict[str, str], key: str, query: str = ""
) -> httpx.Response:
    return await client.get(
        f"{API}/{device['device_id']}/config{query}", headers=bearer(key)
    )


async def claimed(
    client: httpx.AsyncClient, db: AsyncSession, mac: str
) -> dict[str, str]:
    data = await register(client, mac)
    assert await DeviceCoreService(db).claim(data["claim_code"], None) is not None
    return data


def garbage_key() -> str:
    return "ltd_" + secrets.token_urlsafe(32)


async def test_a_key_with_the_right_prefix_and_a_wrong_secret_is_refused(
    client: httpx.AsyncClient,
) -> None:
    device = await register(client, "70:B8:F6:0D:00:01")
    forged = device["api_key"][:12] + "A" * 35
    assert forged != device["api_key"]
    assert (await config(client, device, forged)).status_code == 401
    assert (await config(client, device, device["api_key"])).status_code == 200


async def test_a_pending_keys_config_changes_nothing_on_the_device(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    mac = "70:B8:F6:0D:00:02"
    real = await register(client, mac)
    assert await DeviceCoreService(db).claim(real["claim_code"], "desk") is not None
    await config(client, real, real["api_key"], "?firmware_version=1.2.3")
    row = await db.scalar(select(Device).where(Device.mac_address == mac))
    assert row is not None
    seen = row.last_seen_at
    stranger = await register(client, mac)
    answer = await config(
        client, real, stranger["api_key"], "?firmware_version=stranger"
    )
    assert answer.json()["data"]["status"] == "unclaimed"
    await db.refresh(row)
    assert (row.firmware_version, row.last_seen_at) == ("1.2.3", seen)


async def test_a_pending_key_is_drawn_the_default_theme(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    mac = "70:B8:F6:0D:00:03"
    real = await register(client, mac)
    assert await DeviceCoreService(db).claim(real["claim_code"], "desk") is not None
    await db.execute(
        text("UPDATE device SET theme_pack = 'ocean', theme_scheme = 'light'")
    )
    own = (await config(client, real, real["api_key"])).json()["data"]
    assert own["theme"] == {"pack": "ocean", "scheme": "light"}
    stranger = await register(client, mac)
    shown = (await config(client, real, stranger["api_key"])).json()["data"]
    assert shown["theme"] == {"pack": "ember", "scheme": "dark"}


async def test_a_working_display_is_not_refused_for_its_neighbours_refused_keys(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db, "70:B8:F6:0D:00:04")
    statuses = set()
    for n in range(80):
        # Well-formed wrong keys and malformed ones, all from the display's own address.
        key = garbage_key() if n % 2 else f"x{n}"
        answer = await client.get(f"{API}/{uuid.uuid4()}/config", headers=bearer(key))
        statuses.add(answer.status_code)
    assert statuses == {401, 429}
    assert (await config(client, device, device["api_key"])).status_code == 200


@pytest.mark.parametrize(
    "field", ["free_heap_bytes", "min_heap_bytes", "uptime_seconds"]
)
async def test_a_negative_counter_is_stored_as_null_and_the_report_kept(
    client: httpx.AsyncClient, db: AsyncSession, field: str
) -> None:
    device = await register(client, "70:B8:F6:0D:00:06")
    assert await DeviceCoreService(db).claim(device["claim_code"], None) is not None
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        json={field: -2147483648, "wake_reason": "timer"},
        headers=bearer(device["api_key"]),
    )
    assert answer.status_code == 200, answer.text
    stored = await db.scalar(select(DeviceTelemetry))
    assert stored is not None
    assert getattr(stored, field) is None and stored.wake_reason == "timer"


async def test_a_code_refresh_is_hearing_from_the_device(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    mac = "70:B8:F6:0D:00:0B"
    device = await register(client, mac)
    await db.execute(text("UPDATE device SET last_seen_at = now() - interval '8 days'"))
    answer = await client.post(
        f"{API}/{device['device_id']}/refresh-claim-code",
        headers=bearer(device["api_key"]),
    )
    assert answer.status_code == 200
    await register(client, "70:B8:F6:0D:00:0C")
    assert await DeviceCoreService(db).claim(answer.json()["data"]["claim_code"], None)


@pytest.mark.parametrize("name", ["x" * 65, "", "desk\nlamp", "desk\x00"])
async def test_a_name_the_config_answer_could_not_carry_is_refused(
    client: httpx.AsyncClient, db: AsyncSession, name: str
) -> None:
    device = await register(client, "70:B8:F6:0D:00:0D")
    with pytest.raises(ValueError):
        await DeviceCoreService(db).claim(device["claim_code"], name)


async def test_the_database_refuses_a_name_past_64_characters(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await register(client, "70:B8:F6:0D:00:0E")
    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            await db.execute(text("UPDATE device SET name = repeat('x', 65)"))


async def test_the_longest_name_keeps_the_config_inside_the_firmwares_buffer(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await register(client, "70:B8:F6:0D:00:0F")
    assert await DeviceCoreService(db).claim(device["claim_code"], "\u00e9" * 64)
    answer = await config(client, device, device["api_key"])
    assert answer.status_code == 200 and len(answer.content) < 8192
    assert answer.json()["data"]["rotate_seconds"] == DEFAULT_ROTATE_SECONDS


async def test_the_big_card_pages_a_device_is_given_are_kept_in_order(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """spark, now, month and trends are pages a device may be given (not all of them shown by
    default); an id no display knows is dropped."""
    device = await claimed(client, db, "70:B8:F6:0D:00:0A")
    row = (
        await db.execute(
            select(Device).where(Device.id == uuid.UUID(device["device_id"]))
        )
    ).scalar_one()
    shown = DevicePlaylist(
        name="big cards",
        pages=["month", "spark", "weather", "now", "trends"],
        page_seconds={},
        page_show_seconds={},
        rotate_seconds=0,
    )
    db.add(shown)
    await db.flush()
    row.playlist_id = shown.id
    await db.flush()
    answer = await config(client, device, device["api_key"])
    assert answer.status_code == 200, answer.text
    assert answer.json()["data"]["pages"] == ["month", "spark", "now", "trends"]
