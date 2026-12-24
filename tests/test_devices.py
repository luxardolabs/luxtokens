"""The device API (docs/API.md, "Device API"): a desk display registers, authenticates with its
key, reads its config, reports telemetry and refreshes its claim code; every body is enveloped."""

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device, DeviceTelemetry
from app.models.enum_model import DeviceStatus, ThemeScheme
from app.services.core.device_core_service import (
    CLAIM_ALPHABET,
    DeviceCoreService,
    hash_key,
    palettes,
    theme_packs,
)

API = "/api/v1/devices"
MAC = "70:B8:F6:12:34:56"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


def register_body(mac: str = MAC) -> dict[str, str]:
    return {"mac_address": mac, "hardware_model": "d1001", "firmware_version": "0.1.0"}


async def register(client: httpx.AsyncClient, mac: str = MAC) -> dict[str, str]:
    answer = await client.post(f"{API}/register", json=register_body(mac))
    assert answer.status_code == 201, answer.text
    data: dict[str, str] = answer.json()["data"]
    return data


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def test_a_device_registers_and_gets_a_key_shown_once_and_a_claim_code(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    data = await register(client)
    assert data["api_key"].startswith("ltd_") and len(data["api_key"]) == 4 + 43
    assert len(data["claim_code"]) == 6 and set(data["claim_code"]) <= set(
        CLAIM_ALPHABET
    )
    device = await db.scalar(select(Device).where(Device.mac_address == MAC))
    assert device is not None and str(device.id) == data["device_id"]
    assert device.status is DeviceStatus.UNCLAIMED
    assert device.api_key_hash == hash_key(data["api_key"])
    assert data["api_key"] not in (device.api_key_hash, device.api_key_prefix)


async def test_the_config_answers_the_device_its_settings_and_palette(
    client: httpx.AsyncClient,
) -> None:
    data = await register(client)
    answer = await client.get(
        f"{API}/{data['device_id']}/config",
        params={"firmware_version": "0.1.0"},
        headers=bearer(data["api_key"]),
    )
    assert answer.status_code == 200, answer.text
    assert int(answer.headers["Content-Length"]) == len(answer.content)
    config = answer.json()["data"]
    assert config["status"] == "unclaimed"
    assert config["claim_code"] == data["claim_code"]
    assert config["message"]
    assert config["pages"] == [
        "overview",
        "sessions",
        "requests",
        "breakdown",
        "hosts",
        "today",
        "trends",
    ]
    # Every page id has a cadence, the ones a device may add as well as the defaults.
    assert config["page_seconds"] == {
        "overview": 30,
        "sessions": 15,
        "requests": 10,
        "breakdown": 60,
        "hosts": 60,
        "today": 60,
        "trends": 60,
        "spark": 30,
        "now": 15,
        "month": 60,
        "insights": 60,
        "clock": 30,
    }
    assert config["theme"] == {"pack": "ember", "scheme": "dark"}
    assert config["palette"]["bg"] == "#0d1014"
    assert config["timezone"] == "America/Chicago"
    assert config["timezone_offset_minutes"] in (-360, -300)
    assert config["firmware_url"] is None


async def test_a_wrong_missing_or_replaced_key_is_refused_401(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    first = await register(client)
    url = f"{API}/{first['device_id']}/config"
    assert (await client.get(url)).status_code == 401
    assert (
        await client.get(url, headers=bearer(first["api_key"] + "x"))
    ).status_code == 401
    assert (await client.get(url, headers=bearer("ltd_" + "A" * 43))).status_code == 401
    # An admin replaced its key: it registers again.
    assert await DeviceCoreService(db).replace_key(uuid.UUID(first["device_id"]))
    again = await register(client)
    assert again["device_id"] == first["device_id"]
    refused = await client.get(url, headers=bearer(first["api_key"]))
    assert refused.status_code == 401
    assert refused.json()["error"] == "UNAUTHORIZED"
    assert (await client.get(url, headers=bearer(again["api_key"]))).status_code == 200


async def test_a_key_cannot_read_another_device_403(client: httpx.AsyncClient) -> None:
    mine = await register(client)
    theirs = await register(client, "70:B8:F6:65:43:21")
    answer = await client.get(
        f"{API}/{theirs['device_id']}/config", headers=bearer(mine["api_key"])
    )
    assert answer.status_code == 403


async def test_telemetry_is_stored_and_garbage_readings_kept_as_null(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    data = await register(client)
    assert await DeviceCoreService(db).claim(data["claim_code"], None) is not None
    answer = await client.post(
        f"{API}/{data['device_id']}/telemetry",
        json={
            "firmware_version": "0.1.1",
            "wifi_rssi": 40,
            "battery_voltage": 3.9,
            "uptime_seconds": 120,
            "errors": [
                {
                    "code": "fetch_timeout",
                    "detail": "overview",
                    "at": "2026-12-04T18:00:00Z",
                },
                {"code": "no_clock", "detail": ""},
            ],
        },
        headers=bearer(data["api_key"]),
    )
    assert answer.status_code == 200 and answer.json() == {
        "data": {"status": "ok", "crash_stored": False}
    }
    report = await db.scalar(select(DeviceTelemetry))
    assert report is not None
    assert report.wifi_rssi is None and report.battery_voltage == 3.9
    assert report.errors == [
        {"code": "fetch_timeout", "detail": "overview", "at": "2026-12-04T18:00:00Z"},
        {"code": "no_clock", "detail": "", "at": None},
    ]
    device = await db.scalar(select(Device))
    assert device is not None and device.firmware_version == "0.1.1"


async def test_the_claim_code_refreshes_only_while_unclaimed(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    data = await register(client)
    url = f"{API}/{data['device_id']}/refresh-claim-code"
    fresh = await client.post(url, headers=bearer(data["api_key"]))
    assert fresh.status_code == 200
    assert fresh.json()["data"]["claim_code"] != data["claim_code"]
    device = await db.scalar(select(Device))
    assert device is not None
    device.status = DeviceStatus.ACTIVE
    await db.flush()
    assert (await client.post(url, headers=bearer(data["api_key"]))).status_code == 409


@pytest.mark.parametrize(
    "mac",
    [
        "00:00:00:00:00:00",
        "FF:FF:FF:FF:FF:FF",
        "01:00:5E:00:00:FB",
        "00:00:00:12:34:56",
        "70:B8:F6:00:00:00",
        "70-B8-F6-12-34-56",
    ],
)
async def test_a_buffer_garbage_mac_is_refused(
    client: httpx.AsyncClient, mac: str
) -> None:
    answer = await client.post(f"{API}/register", json=register_body(mac))
    assert answer.status_code == 422
    assert answer.json()["error"] == "VALIDATION_ERROR"


async def test_registration_is_limited_per_client(client: httpx.AsyncClient) -> None:
    for n in range(10):
        await register(client, f"70:B8:F6:12:34:{n:02X}")
    answer = await client.post(
        f"{API}/register", json=register_body("70:B8:F6:12:35:00")
    )
    assert answer.status_code == 429


def test_every_pack_and_scheme_has_a_palette() -> None:
    packs = theme_packs()
    assert packs[0] == "ember" and len(packs) == 15
    for pack in packs:
        for scheme in ThemeScheme:
            colors = palettes()[(pack, scheme)]
            assert {"bg", "text", "accent"} <= colors.keys(), (pack, scheme)


async def claimed(client: httpx.AsyncClient, db: AsyncSession) -> dict[str, str]:
    """A device registered and claimed by an admin, as its key reads it."""
    data = await register(client)
    assert await DeviceCoreService(db).claim(data["claim_code"], "desk") is not None
    return data


async def config_of(
    client: httpx.AsyncClient, data: dict[str, str], key: str
) -> httpx.Response:
    return await client.get(f"{API}/{data['device_id']}/config", headers=bearer(key))


async def test_a_claimed_device_keeps_its_key_when_its_mac_registers_again(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    real = await claimed(client, db)
    stranger = await register(client)
    assert stranger["device_id"] == real["device_id"]
    answer = await config_of(client, real, real["api_key"])
    assert answer.status_code == 200
    assert answer.json()["data"]["status"] == "active"
    assert answer.json()["data"]["name"] == "desk"
    device = await db.scalar(select(Device))
    assert device is not None and device.status is DeviceStatus.ACTIVE


async def test_a_pending_key_reads_only_the_claim_screen(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    real = await claimed(client, db)
    await client.post(
        f"{API}/{real['device_id']}/telemetry",
        json={"wifi_rssi": -60},
        headers=bearer(real["api_key"]),
    )
    pending = await register(client)
    config = (await config_of(client, real, pending["api_key"])).json()["data"]
    assert config["status"] == "unclaimed"
    assert config["claim_code"] == pending["claim_code"]
    assert config["name"] is None
    stored = await client.post(
        f"{API}/{real['device_id']}/telemetry",
        json={"wifi_rssi": -90},
        headers=bearer(pending["api_key"]),
    )
    assert stored.status_code == 200
    reports = list(await db.scalars(select(DeviceTelemetry)))
    assert [r.wifi_rssi for r in reports] == [-60]
    refreshed = await client.post(
        f"{API}/{real['device_id']}/refresh-claim-code",
        headers=bearer(pending["api_key"]),
    )
    assert refreshed.status_code == 200
    own = await client.post(
        f"{API}/{real['device_id']}/refresh-claim-code", headers=bearer(real["api_key"])
    )
    assert own.status_code == 409


async def test_claiming_the_new_code_makes_the_pending_key_the_devices_key(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    real = await claimed(client, db)
    reset = await register(client)
    assert await DeviceCoreService(db).claim(reset["claim_code"], None) is not None
    assert (await config_of(client, real, real["api_key"])).status_code == 401
    answer = await config_of(client, real, reset["api_key"])
    assert answer.status_code == 200
    assert answer.json()["data"]["status"] == "active"
    assert answer.json()["data"]["name"] == "desk"


async def test_a_later_registration_ends_no_waiting_one(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    real = await claimed(client, db)
    first = await register(client)
    second = await register(client)
    for waiting in (first, second):
        answer = await config_of(client, real, waiting["api_key"])
        assert answer.json()["data"]["claim_code"] == waiting["claim_code"]
        assert answer.json()["data"]["status"] == "unclaimed"
    assert (await config_of(client, real, real["api_key"])).status_code == 200
    # Claiming one of the codes ends the others, and the key it replaced.
    assert await DeviceCoreService(db).claim(first["claim_code"], None)
    assert (await config_of(client, real, first["api_key"])).status_code == 200
    for ended in (second, real):
        assert (await config_of(client, real, ended["api_key"])).status_code == 401


async def test_an_unclaimed_device_takes_the_new_key_beside_the_waiting_one(
    client: httpx.AsyncClient,
) -> None:
    first = await register(client)
    again = await register(client)
    for waiting in (first, again):
        answer = await config_of(client, first, waiting["api_key"])
        assert answer.json()["data"]["claim_code"] == waiting["claim_code"]


async def test_a_disabled_device_stays_disabled_when_its_mac_registers_again(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    real = await claimed(client, db)
    device = await db.scalar(select(Device))
    assert device is not None
    device.status = DeviceStatus.DISABLED
    await db.flush()
    await register(client)
    await db.refresh(device)
    assert device.status is DeviceStatus.DISABLED
    answer = await config_of(client, real, real["api_key"])
    assert answer.json()["data"]["status"] == "disabled"


async def test_an_unknown_or_expired_claim_code_claims_nothing(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    data = await register(client)
    devices = DeviceCoreService(db)
    assert await devices.claim("ZZZZZZ", None) is None
    device = await db.scalar(select(Device))
    assert device is not None
    device.claim_code_expires_at = datetime(2026, 1, 1, tzinfo=UTC)
    await db.flush()
    assert await devices.claim(data["claim_code"], None) is None
    assert await devices.claim(data["claim_code"].lower(), None) is None


async def test_an_unclaimed_devices_report_is_answered_and_not_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    data = await register(client)
    answer = await client.post(
        f"{API}/{data['device_id']}/telemetry",
        json={
            "wake_reason": "timer",
            "errors": [{"code": "x", "detail": "y" * 200}] * 20,
        },
        headers=bearer(data["api_key"]),
    )
    assert answer.status_code == 200
    assert await db.scalar(select(DeviceTelemetry)) is None


async def test_an_unclaimed_device_unheard_for_a_week_is_removed_by_the_next_registration(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    old = await register(client)
    device = await db.scalar(select(Device))
    assert device is not None
    device.last_seen_at = datetime(2026, 1, 1, tzinfo=UTC)
    await db.flush()
    await register(client, "70:B8:F6:65:43:99")
    assert (await config_of(client, old, old["api_key"])).status_code == 401
    kept = await claimed(client, db)
    row = await db.scalar(
        select(Device).where(Device.id == uuid.UUID(kept["device_id"]))
    )
    assert row is not None
    row.last_seen_at = datetime(2026, 1, 1, tzinfo=UTC)
    await db.flush()
    await register(client, "70:B8:F6:65:43:98")
    assert (await config_of(client, kept, kept["api_key"])).status_code == 200
