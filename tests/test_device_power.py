"""A display's power (docs/API.md, `on_ac`, `is_charging`, `vsys_pg`): each telemetry report keeps
the three readings it sent, the display keeps the latest of each that a report sent, anything but a
JSON boolean is no reading, and the display's page says them with its battery."""

import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device, DeviceTelemetry
from tests.conftest import signed_in_client
from tests.test_admin_device import display
from tests.test_device_hostile_input import claimed, post_telemetry

POWER = ("on_ac", "is_charging", "vsys_pg")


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


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        c.base_url = httpx.URL("https://localhost")
        yield c


async def reports(db: AsyncSession, device_id: str) -> list[DeviceTelemetry]:
    rows = await db.scalars(
        select(DeviceTelemetry)
        .where(DeviceTelemetry.device_id == uuid.UUID(device_id))
        .order_by(DeviceTelemetry.id)
    )
    return list(rows)


async def latest(db: AsyncSession, device_id: str) -> tuple[bool | None, ...]:
    device = await db.get(Device, uuid.UUID(device_id), populate_existing=True)
    assert device is not None
    return tuple(getattr(device, name) for name in POWER)


async def send(
    client: httpx.AsyncClient, device: dict[str, str], report: dict[str, Any]
) -> None:
    answer = await post_telemetry(client, device, report)
    assert answer.status_code == 200, answer.text


async def test_a_report_keeps_its_power_and_the_display_its_latest(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    await send(client, device, {"on_ac": True, "is_charging": True, "vsys_pg": True})
    await send(client, device, {"on_ac": False, "is_charging": False})

    first, second = await reports(db, device["device_id"])
    assert (first.on_ac, first.is_charging, first.vsys_pg) == (True, True, True)
    assert (second.on_ac, second.is_charging, second.vsys_pg) == (False, False, None)
    # vsys_pg left out of the second report: the display keeps the last one known.
    assert await latest(db, device["device_id"]) == (False, False, True)


async def test_a_report_without_power_keeps_the_last_known(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    await send(client, device, {"on_ac": True, "is_charging": False, "vsys_pg": False})
    await send(client, device, {"wifi_rssi": -60})

    [_, bare] = await reports(db, device["device_id"])
    assert (bare.on_ac, bare.is_charging, bare.vsys_pg) == (None, None, None)
    assert await latest(db, device["device_id"]) == (True, False, False)


@pytest.mark.parametrize("value", [1, 0, "true", "false", "", [], {}, 1.0, None])
async def test_anything_but_a_json_boolean_is_no_reading(
    client: httpx.AsyncClient, db: AsyncSession, value: object
) -> None:
    device = await claimed(client, db)
    await send(client, device, dict.fromkeys(POWER, value))

    [row] = await reports(db, device["device_id"])
    assert (row.on_ac, row.is_charging, row.vsys_pg) == (None, None, None)
    assert await latest(db, device["device_id"]) == (None, None, None)


async def test_an_unclaimed_displays_power_is_not_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(client, db, claim=False)
    answer = await client.post(
        f"/api/v1/devices/{device_id}/telemetry",
        json=dict.fromkeys(POWER, True),
        headers=auth,
    )
    assert answer.status_code == 200, answer.text
    assert await reports(db, device_id) == []
    assert await latest(db, device_id) == (None, None, None)


@pytest.mark.parametrize(
    ("on_ac", "is_charging", "vsys_pg", "said"),
    [
        # As a display reports them: vsys_pg is false on USB and true on battery.
        (True, True, False, "On USB, charging"),
        (True, False, False, "On USB, not charging"),
        (False, False, True, "On battery, not charging"),
        (False, None, False, "On battery"),
        (None, True, None, "Charging"),
    ],
)
async def test_the_battery_tile_says_the_power(
    admin: httpx.AsyncClient,
    db: AsyncSession,
    on_ac: bool | None,
    is_charging: bool | None,
    vsys_pg: bool | None,
    said: str,
) -> None:
    device_id, auth = await display(admin, db)
    report = {"on_ac": on_ac, "is_charging": is_charging, "vsys_pg": vsys_pg}
    answer = await admin.post(
        f"/api/v1/devices/{device_id}/telemetry",
        json={k: v for k, v in report.items() if v is not None},
        headers=auth,
    )
    assert answer.status_code == 200, answer.text

    page = await admin.get(f"/admin/devices/{device_id}")
    assert page.status_code == 200
    assert f">{said}</p>" in page.text


async def test_the_displays_page_shows_its_power_with_its_battery(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    answer = await admin.post(
        f"/api/v1/devices/{device_id}/telemetry",
        json={
            "battery_voltage": 4.1,
            "on_ac": True,
            "is_charging": True,
            "vsys_pg": False,
        },
        headers=auth,
    )
    assert answer.status_code == 200, answer.text

    page = await admin.get(f"/admin/devices/{device_id}")
    assert page.status_code == 200
    assert "4.10 V" in page.text
    assert ">On USB, charging</p>" in page.text
    assert "low voltage" not in page.text.lower()
    assert "bg-amber-500/20" not in page.text


async def test_a_display_that_sent_no_power_shows_none(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    # The supply pin alone says nothing the page shows.
    answer = await admin.post(
        f"/api/v1/devices/{device_id}/telemetry", json={"vsys_pg": False}, headers=auth
    )
    assert answer.status_code == 200, answer.text
    page = await admin.get(f"/admin/devices/{device_id}")
    assert page.status_code == 200
    for word in ("On USB", "On battery", "charging", "low voltage"):
        assert word not in page.text
