"""The device API against what a real device, a dirty row or a LAN client sends: a garbage byte,
a counter past BIGINT, a body of any size, a retried first boot, a settings row no form wrote.
Each answers a 4xx, or is stored with the garbage left out, and never a 500."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.body_limit import SMALL_BODY_LIMIT
from app.core.rate_limit import limiter
from app.db.database import async_session_maker
from app.main import app
from app.models.device_model import Device, DevicePlaylist, DeviceTelemetry
from app.models.enum_model import DevicePage
from app.services.core.device_core_service import DeviceCoreService
from tests.test_admin_device import raw_playlist

API = "/api/v1/devices"
MAC = "70:B8:F6:AA:BB:CC"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    # A 500 is answered, as a device would see it, not re-raised into the test.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


def body(mac: str = MAC, firmware: str = "0.1.0") -> dict[str, str]:
    return {"mac_address": mac, "hardware_model": "d1001", "firmware_version": firmware}


async def register(client: httpx.AsyncClient, mac: str = MAC) -> dict[str, str]:
    answer = await client.post(f"{API}/register", json=body(mac))
    assert answer.status_code == 201, answer.text
    data: dict[str, str] = answer.json()["data"]
    return data


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def claimed(
    client: httpx.AsyncClient, db: AsyncSession, mac: str = MAC
) -> dict[str, str]:
    """A device registered and claimed: only a claimed device's reports are stored."""
    data = await register(client, mac)
    assert await DeviceCoreService(db).claim(data["claim_code"], None) is not None
    return data


async def post_telemetry(
    client: httpx.AsyncClient, device: dict[str, str], report: dict[str, Any]
) -> httpx.Response:
    return await client.post(
        f"{API}/{device['device_id']}/telemetry",
        json=report,
        headers=bearer(device["api_key"]),
    )


# --- strings PostgreSQL cannot hold: refused (422), never a 500 ---


async def test_a_nul_in_the_registering_firmware_version_is_refused(
    client: httpx.AsyncClient,
) -> None:
    answer = await client.post(f"{API}/register", json=body(firmware="0.1\u0000"))
    assert answer.status_code == 422
    assert answer.json()["error"] == "VALIDATION_ERROR"


async def test_a_nul_in_the_config_firmware_version_is_refused(
    client: httpx.AsyncClient,
) -> None:
    device = await register(client)
    answer = await client.get(
        f"{API}/{device['device_id']}/config?firmware_version=0.1%00",
        headers=bearer(device["api_key"]),
    )
    assert answer.status_code == 422


@pytest.mark.parametrize(
    "raw",
    [
        b'{"firmware_version": "0.1\\u0000"}',
        b'{"wake_reason": "boot\\u0000"}',
        b'{"errors": [{"code": "x\\u0000", "detail": ""}]}',
        b'{"errors": [{"code": "x", "detail": "\\u0000"}]}',
        b'{"wake_reason": "\\udcff"}',
        b'{"errors": [{"code": "x", "detail": "\\ud800"}]}',
    ],
    ids=[
        "nul-text",
        "nul-wake",
        "nul-jsonb-code",
        "nul-jsonb-detail",
        "surrogate-text",
        "surrogate-jsonb",
    ],
)
async def test_a_string_postgres_cannot_hold_is_refused(
    client: httpx.AsyncClient, raw: bytes
) -> None:
    device = await register(client)
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        content=raw,
        headers={**bearer(device["api_key"]), "Content-Type": "application/json"},
    )
    assert answer.status_code == 422, (answer.status_code, answer.text)


async def test_control_plain_strings_are_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client,
        device,
        {
            "wake_reason": "timer",
            "errors": [{"code": "fetch", "detail": "overview 3s"}],
        },
    )
    assert answer.status_code == 200
    stored = await db.scalar(select(DeviceTelemetry))
    assert stored is not None and stored.wake_reason == "timer"


# --- readings no device produces: stored as null, the report kept ---


@pytest.mark.parametrize(
    "field,value",
    [
        ("free_heap_bytes", 2**64 - 1),
        ("uptime_seconds", 2**63),
        ("min_heap_bytes", 2**70),
    ],
)
async def test_a_counter_past_bigint_is_stored_as_null(
    client: httpx.AsyncClient, db: AsyncSession, field: str, value: float
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client, device, {field: value, "wake_reason": "timer"}
    )
    assert answer.status_code == 200, answer.text
    stored = await db.scalar(select(DeviceTelemetry))
    assert stored is not None and getattr(stored, field) is None
    assert stored.wake_reason == "timer"


async def test_a_counter_sent_as_a_huge_float_is_refused(
    client: httpx.AsyncClient,
) -> None:
    device = await register(client)
    answer = await post_telemetry(client, device, {"min_heap_bytes": 1e30})
    assert answer.status_code == 422


async def test_control_a_real_counter_is_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(client, device, {"uptime_seconds": 2**62})
    assert answer.status_code == 200
    stored = await db.scalar(select(DeviceTelemetry))
    assert stored is not None and stored.uptime_seconds == 2**62


async def test_a_report_without_a_reading_keeps_the_last_one_known(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    await post_telemetry(client, device, {"wifi_rssi": -60, "battery_voltage": 3.9})
    await post_telemetry(client, device, {"uptime_seconds": 30})
    row = await db.scalar(select(Device))
    assert row is not None
    await db.refresh(row)
    assert (row.wifi_rssi, row.battery_voltage, row.uptime_seconds) == (-60, 3.9, 30)


@pytest.mark.parametrize(
    "sent,stored",
    [
        ("2026-12-04T18:00:00", "2026-12-04T18:00:00Z"),
        ("2026-12-04T12:00:00-06:00", "2026-12-04T18:00:00Z"),
        ("2026-12-04T18:00:00Z", "2026-12-04T18:00:00Z"),
    ],
)
async def test_an_error_time_is_stored_in_utc(
    client: httpx.AsyncClient, db: AsyncSession, sent: str, stored: str
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client, device, {"errors": [{"code": "x", "detail": "", "at": sent}]}
    )
    assert answer.status_code == 200
    report = await db.scalar(select(DeviceTelemetry))
    assert report is not None and report.errors[0]["at"] == stored


# --- a body of any size: refused (413) before it is parsed, key or no key ---


async def test_a_keyless_oversized_body_is_refused_413(
    client: httpx.AsyncClient,
) -> None:
    device = await register(client)
    big = b'{"pad":"' + b"A" * (8 * 1024 * 1024) + b'"}'
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        content=big,
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 413
    assert answer.json()["error"] == "CONTENT_TOO_LARGE"


async def test_an_oversized_streamed_registration_is_refused_413(
    client: httpx.AsyncClient,
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(4):
            yield b" " * SMALL_BODY_LIMIT

    answer = await client.post(
        f"{API}/register",
        content=chunks(),
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 413


async def test_control_a_device_body_under_the_cap_is_taken(
    client: httpx.AsyncClient,
) -> None:
    device = await register(client)
    errors = [{"code": "c" * 50, "detail": "d" * 200}] * 20
    answer = await post_telemetry(client, device, {"errors": errors})
    assert answer.status_code == 200


# --- a retried first boot: two registrations of one MAC at once both answer 201 ---


async def test_two_registrations_of_one_new_mac_at_once_both_answer_201(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    mac = "70:B8:F6:AA:BB:01"
    answers = await asyncio.gather(
        client.post(f"{API}/register", json=body(mac)),
        client.post(f"{API}/register", json=body(mac)),
    )
    async with async_session_maker() as s:
        rows = list(await s.scalars(select(Device).where(Device.mac_address == mac)))
    assert len(rows) == 1
    assert sorted(a.status_code for a in answers) == [201, 201], [
        a.text for a in answers
    ]


# --- a settings row no form wrote: the config still answers ---


@pytest.mark.parametrize(
    "dirty",
    [
        {"pages": ["weather", "overview", "overview"]},
        {"pages": []},
        {"page_seconds": {"weather": 30, "overview": 45}},
        {"page_seconds": {"overview": 2.5, "hosts": 0, "today": 10**9}},
    ],
    ids=["unknown-page", "no-pages", "unknown-cadence-key", "bad-cadence-values"],
)
async def test_a_dirty_settings_row_still_answers_a_config(
    client: httpx.AsyncClient, db: AsyncSession, dirty: dict[str, Any]
) -> None:
    device = await register(client)
    await raw_playlist(db, device["device_id"], pages="ARRAY['hosts', 'today']")
    await db.execute(update(DevicePlaylist).values(**dirty))
    answer = await client.get(
        f"{API}/{device['device_id']}/config", headers=bearer(device["api_key"])
    )
    assert answer.status_code == 200, answer.text
    config = answer.json()["data"]
    assert config["pages"] and "weather" not in config["pages"]
    assert len(config["pages"]) == len(set(config["pages"]))
    assert set(config["page_seconds"]) <= {p.value for p in DevicePage}
    assert all(1 <= s <= 3600 for s in config["page_seconds"].values())
    if "pages" not in dirty:  # the playlist's own screens, read through the dirt
        assert config["pages"] == ["hosts", "today"]


@pytest.mark.parametrize(
    "column,value",
    [
        ("brightness_day", 150),
        ("brightness_night", -1),
        ("night_start_hour", 24),
        ("night_end_hour", -1),
    ],
)
async def test_the_database_refuses_a_brightness_or_hour_out_of_range(
    client: httpx.AsyncClient, db: AsyncSession, column: str, value: int
) -> None:
    await register(client)
    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            await db.execute(update(Device).values({column: value}))


# --- a failed statement's error, logged with its traceback, carries none of its values ---


async def test_a_failed_statement_names_none_of_its_values(db: AsyncSession) -> None:
    secret = "ZZZZZZ-claim-code-and-key-hash"
    with pytest.raises(DBAPIError) as failed:
        async with db.begin_nested():
            await db.execute(
                text("SELECT 1 / 0 WHERE :value IS NOT NULL"), {"value": secret}
            )
    assert secret not in str(failed.value)


# --- a claim code is spent by the statement that checks it: two claims at once, one device ---


async def test_two_claims_of_one_code_at_once_claim_it_once(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    mac = "70:B8:F6:AA:BB:03"
    data = await register(client, mac)

    async def claim(name: str) -> bool:
        async with async_session_maker() as s, s.begin():
            return (
                await DeviceCoreService(s).claim(data["claim_code"], name) is not None
            )

    results = await asyncio.gather(claim("first"), claim("second"))
    assert sorted(results) == [False, True]
    async with async_session_maker() as s:
        device = await s.scalar(select(Device).where(Device.mac_address == mac))
    assert device is not None and device.claim_code is None
    assert device.name == ("first" if results[0] else "second")
