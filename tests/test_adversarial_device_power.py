"""Adversarial run against LUXTOKENS-144 (a display's power: on_ac, is_charging, vsys_pg)."""

import importlib.util
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import ModuleType

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device, DeviceTelemetry
from tests.conftest import signed_in_client
from tests.test_admin_device import display
from tests.test_device_hostile_input import (
    API,
    body,
    claimed,
    post_telemetry,
    register,
)

POWER = ("on_ac", "is_charging", "vsys_pg")
MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "015_device_power.py"
)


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


async def latest(db: AsyncSession, device_id: str) -> tuple[bool | None, ...]:
    device = await db.get(Device, uuid.UUID(device_id), populate_existing=True)
    assert device is not None
    return tuple(getattr(device, name) for name in POWER)


async def stored(db: AsyncSession, device_id: str) -> int:
    count = await db.scalar(
        text("SELECT count(*) FROM device_telemetry WHERE device_id = :d"),
        {"d": uuid.UUID(device_id)},
    )
    return int(count or 0)


# ---- control -------------------------------------------------------------------------------


async def test_control_false_overwrites_true_and_null_keeps_it(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    ok = await post_telemetry(client, device, dict.fromkeys(POWER, True))
    assert ok.status_code == 200, ok.text
    ok = await post_telemetry(client, device, dict.fromkeys(POWER, False))
    assert ok.status_code == 200, ok.text
    assert await latest(db, device["device_id"]) == (False, False, False)
    ok = await post_telemetry(client, device, dict.fromkeys(POWER, None))
    assert ok.status_code == 200, ok.text
    assert await latest(db, device["device_id"]) == (False, False, False)


# ---- security ------------------------------------------------------------------------------


async def test_one_displays_key_cannot_write_anothers_power(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    victim = await claimed(client, db, mac="AA:BB:CC:DD:EE:01")
    attacker = await claimed(client, db, mac="AA:BB:CC:DD:EE:02")
    assert (
        await post_telemetry(client, victim, dict.fromkeys(POWER, True))
    ).status_code == 200
    forged = await client.post(
        f"{API}/{victim['device_id']}/telemetry",
        json=dict.fromkeys(POWER, False),
        headers={"Authorization": f"Bearer {attacker['api_key']}"},
    )
    assert forged.status_code == 403
    assert await latest(db, victim["device_id"]) == (True, True, True)


async def test_a_reregistration_by_mac_cannot_write_a_claimed_displays_power(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """Registration needs only a MAC: anyone who knows a claimed display's MAC gets a pending
    key on that device's id. Its reports must not reach the device's power."""
    mac = "AA:BB:CC:DD:EE:03"
    victim = await claimed(client, db, mac=mac)
    assert (
        await post_telemetry(client, victim, dict.fromkeys(POWER, True))
    ).status_code == 200
    before = await stored(db, victim["device_id"])
    again = await client.post(f"{API}/register", json=body(mac))
    assert again.status_code == 201, again.text
    hijack = again.json()["data"]
    assert hijack["device_id"] == victim["device_id"]
    answer = await post_telemetry(client, hijack, dict.fromkeys(POWER, False))
    assert answer.status_code in (200, 401, 403), answer.text
    assert await latest(db, victim["device_id"]) == (True, True, True)
    assert await stored(db, victim["device_id"]) == before


async def test_an_unclaimed_key_on_a_fresh_registration_stores_nothing(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    data = await register(client, mac="AA:BB:CC:DD:EE:04")
    answer = await post_telemetry(client, data, {"vsys_pg": False, "on_ac": True})
    assert answer.status_code == 200, answer.text
    assert await stored(db, data["device_id"]) == 0
    assert await latest(db, data["device_id"]) == (None, None, None)


async def test_the_page_shows_only_its_own_displays_power(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    mine, my_auth = await display(admin, db, mac="AA:BB:CC:DD:EE:05")
    other, other_auth = await display(admin, db, mac="AA:BB:CC:DD:EE:06")
    for device_id, auth, report in (
        (mine, my_auth, {"on_ac": True, "is_charging": True}),
        (other, other_auth, {"on_ac": False, "is_charging": False, "vsys_pg": False}),
    ):
        answer = await admin.post(
            f"{API}/{device_id}/telemetry", json=report, headers=auth
        )
        assert answer.status_code == 200, answer.text
    page = await admin.get(f"/admin/devices/{mine}")
    assert page.status_code == 200
    assert "On USB, charging" in page.text
    for word in ("On battery", "not charging", "low voltage"):
        assert word not in page.text


# ---- the real stack: encodings and firmware versions ----------------------------------------


async def test_a_newer_firmwares_extra_fields_keep_its_power(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db, mac="AA:BB:CC:DD:EE:07")
    answer = await post_telemetry(
        client,
        device,
        {
            "on_ac": False,
            "is_charging": True,
            "vsys_pg": True,
            "vbus_mv": 5012,
            "soc": 88,
        },
    )
    assert answer.status_code == 200, answer.text
    assert await latest(db, device["device_id"]) == (False, True, True)


async def test_an_older_firmware_sending_none_keeps_everything_null(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db, mac="AA:BB:CC:DD:EE:08")
    answer = await post_telemetry(
        client, device, {"wifi_rssi": -60, "battery_voltage": 3.9, "uptime_seconds": 5}
    )
    assert answer.status_code == 200, answer.text
    assert await latest(db, device["device_id"]) == (None, None, None)


async def test_a_garbage_power_field_does_not_lose_the_rest_of_the_report(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db, mac="AA:BB:CC:DD:EE:09")
    answer = await post_telemetry(
        client,
        device,
        {
            "on_ac": "yes",
            "is_charging": True,
            "vsys_pg": {"x": 1},
            "battery_voltage": 3.9,
        },
    )
    assert answer.status_code == 200, answer.text
    assert await latest(db, device["device_id"]) == (None, True, None)
    row = await db.get(Device, uuid.UUID(device["device_id"]))
    assert row is not None and row.battery_voltage == 3.9


@pytest.mark.parametrize(
    ("content", "ctype"),
    [
        (b"on_ac=true&vsys_pg=false", "application/x-www-form-urlencoded"),
        (b'{"on_ac": true, "vsys_pg": false}', "text/plain"),
        (b'{"on_ac": true, "on_ac": false}', "application/json"),
        (b'{"on_ac": tru', "application/json"),
    ],
)
async def test_other_encodings_are_never_a_5xx(
    client: httpx.AsyncClient, db: AsyncSession, content: bytes, ctype: str
) -> None:
    device = await claimed(client, db, mac="AA:BB:CC:DD:EE:0A")
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        content=content,
        headers={
            "Authorization": f"Bearer {device['api_key']}",
            "Content-Type": ctype,
        },
    )
    assert answer.status_code < 500, answer.text
    if answer.status_code == 200:
        on_ac, _, vsys_pg = await latest(db, device["device_id"])
        assert on_ac in (True, False, None) and vsys_pg in (False, None)


# ---- the migration ---------------------------------------------------------------------------


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_015_adv", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(session: Session, module: ModuleType, direction: str) -> None:
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    module.op = Operations(MigrationContext.configure(session.connection()))
    getattr(module, direction)()


async def _columns(db: AsyncSession, table: str) -> dict[str, tuple[str, str]]:
    rows = await db.execute(
        text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns"
            " WHERE table_name = :t AND column_name = ANY(:c)"
        ),
        {"t": table, "c": list(POWER)},
    )
    return {r[0]: (r[1], r[2]) for r in rows}


async def test_the_migration_round_trips_with_rows_in_both_tables(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db, mac="AA:BB:CC:DD:EE:0B")
    assert (
        await post_telemetry(client, device, dict.fromkeys(POWER, False))
    ).status_code == 200
    db.expunge_all()
    module = _migration()
    await db.run_sync(lambda s: _run(s, module, "downgrade"))
    for table in ("device", "device_telemetry"):
        assert await _columns(db, table) == {}
    assert await stored(db, device["device_id"]) == 1
    await db.run_sync(lambda s: _run(s, module, "upgrade"))
    for table in ("device", "device_telemetry"):
        assert await _columns(db, table) == dict.fromkeys(POWER, ("boolean", "YES"))
    # Rows kept through the round trip read as never sent.
    power = await db.execute(
        text("SELECT on_ac, is_charging, vsys_pg FROM device WHERE id = :d"),
        {"d": uuid.UUID(device["device_id"])},
    )
    assert power.one() == (None, None, None)
    # The app writes again after the round trip.
    assert (await post_telemetry(client, device, {"vsys_pg": True})).status_code == 200
    assert await latest(db, device["device_id"]) == (None, None, True)
    rows = await db.scalars(
        select(DeviceTelemetry.vsys_pg)
        .where(DeviceTelemetry.device_id == uuid.UUID(device["device_id"]))
        .order_by(DeviceTelemetry.id)
    )
    assert list(rows) == [None, True]
