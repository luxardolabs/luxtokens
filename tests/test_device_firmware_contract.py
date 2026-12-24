"""The device API against its real client, the D1001 firmware: the code on a waiting display's
screen, the first report after an outage, a pending key left when an admin unclaims, refused keys
from a shared address, and the config's size against the firmware's buffer."""

import json
import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.services.core.device_core_service import DeviceCoreService, palettes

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


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def register(client: httpx.AsyncClient, mac: str) -> dict[str, str]:
    # The firmware's do_register body, byte for byte.
    raw = (
        '{"mac_address":"' + mac + '","firmware_version":"0.3.0+abc1234",'
        '"hardware_model":"d1001"}'
    )
    answer = await client.post(
        f"{API}/register", content=raw, headers={"Content-Type": "application/json"}
    )
    assert answer.status_code == 201, answer.text
    data: dict[str, str] = answer.json()["data"]
    return data


async def claim_poll(
    client: httpx.AsyncClient, device_id: str, key: str
) -> httpx.Response:
    # state_claiming's poll: GET /config with no query, every 15 s.
    return await client.get(f"{API}/{device_id}/config", headers=bearer(key))


# --- 1. a waiting display's code expires; the firmware's claim loop never reads the new one ---
# state_claiming shows NVS "claim_code" (written only by do_register and do_fetch_config, which
# runs only in OPERATIONAL) and its poll loop reads only `status` and `server_time_utc`. Every
# boot of an unclaimed display goes back to state_claiming. The firmware never calls
# refresh-claim-code.


async def test_the_code_on_a_waiting_displays_screen_still_claims_it_after_24h(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await register(client, "70:B8:F6:F1:00:01")
    on_screen = device["claim_code"]
    await db.execute(
        text("UPDATE device SET claim_code_expires_at = now() - interval '1 second'")
    )
    polled = await claim_poll(client, device["device_id"], device["api_key"])
    assert polled.status_code == 200
    served = polled.json()["data"]["claim_code"]
    claimed = await DeviceCoreService(db).claim(on_screen, "desk")
    assert claimed is not None, (
        f"the screen shows {on_screen}; the server now only accepts {served}, which the "
        "firmware's claim loop never displays"
    )


async def test_control_within_24h_the_code_on_the_screen_claims(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await register(client, "70:B8:F6:F1:00:02")
    assert (
        await claim_poll(client, device["device_id"], device["api_key"])
    ).status_code == 200
    assert await DeviceCoreService(db).claim(device["claim_code"], "desk") is not None


# --- 2. the firmware's error buffer holds more than 20 entries: the whole report is refused ---


def firmware_error_buffer(failed_cycles: int) -> str:
    """log_error's buffer after `failed_cycles` config cycles with the server unreachable (a
    config_fetch_failed and a usage_fetch_failed each), trimmed to 2048 bytes as it trims."""
    buffer = ""
    for i in range(failed_cycles):
        for code in ("config_fetch_failed", "usage_fetch_failed"):
            at = f"2026-12-04T{10 + i // 12:02d}:{(i * 5) % 60:02d}:00Z"
            buffer += (
                '{"code":"' + code + '","detail":"connection error","at":"' + at + '"},'
            )
            while len(buffer) > 2048:
                end = buffer.find("},")
                buffer = buffer[end + 2 :]
    return buffer


def firmware_telemetry(errors: str) -> str:
    if errors.endswith(","):
        errors = errors[:-1]
    return (
        '{"battery_voltage":4.11,"wifi_rssi":-58,"free_heap_bytes":180000,'
        '"min_heap_bytes":120000,"uptime_seconds":3600,'
        '"firmware_version":"0.3.0+abc1234","wake_reason":"timer",'
        '"errors":[' + errors + "]}"
    )


async def test_the_first_report_after_an_hour_offline_is_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await register(client, "70:B8:F6:F1:00:03")
    assert await DeviceCoreService(db).claim(device["claim_code"], None) is not None
    buffer = firmware_error_buffer(12)  # 12 cycles of 300 s: one hour unreachable
    entries = len(json.loads("[" + buffer[:-1] + "]"))
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        content=firmware_telemetry(buffer),
        headers={**bearer(device["api_key"]), "Content-Type": "application/json"},
    )
    # The firmware clears its buffer whatever the answer: a 422 loses the report and every
    # error that explains the outage.
    assert answer.status_code == 200, (entries, len(buffer), answer.text[:300])
    stored = await db.scalar(text("SELECT count(*) FROM device_telemetry"))
    assert stored == 1


async def test_control_ten_cycles_offline_is_stored(
    client: httpx.AsyncClient,
) -> None:
    device = await register(client, "70:B8:F6:F1:00:04")
    buffer = firmware_error_buffer(10)  # 20 entries
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        content=firmware_telemetry(buffer),
        headers={**bearer(device["api_key"]), "Content-Type": "application/json"},
    )
    assert answer.status_code == 200, answer.text[:300]


# --- 3. a stale pending key on an unclaimed row is promoted by the next claim ---


async def test_an_unclaimed_device_holds_no_strangers_pending_key(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    mac = "70:B8:F6:F1:00:05"
    real = await register(client, mac)
    service = DeviceCoreService(db)
    assert await service.claim(real["claim_code"], "desk") is not None
    stranger = await register(client, mac)  # held as pending
    # Unclaiming a device that holds a pending key is refused: the unclaim clears it.
    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            await db.execute(text("UPDATE device SET status = 'unclaimed'"))
    await db.execute(
        text(
            "UPDATE device SET status = 'unclaimed', name = NULL,"
            " pending_key_prefix = NULL, pending_key_hash = NULL"
        )
    )
    shown = (await claim_poll(client, real["device_id"], real["api_key"])).json()[
        "data"
    ]
    assert shown["status"] == "unclaimed"
    assert await service.claim(shown["claim_code"], "desk") is not None
    mine = await claim_poll(client, real["device_id"], real["api_key"])
    theirs = await claim_poll(client, real["device_id"], stranger["api_key"])
    assert (mine.status_code, theirs.status_code) == (200, 401)


async def test_control_without_a_pending_key_the_unclaimed_device_keeps_its_key(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    mac = "70:B8:F6:F1:00:06"
    real = await register(client, mac)
    service = DeviceCoreService(db)
    assert await service.claim(real["claim_code"], "desk") is not None
    await db.execute(text("UPDATE device SET status = 'unclaimed'"))
    shown = (await claim_poll(client, real["device_id"], real["api_key"])).json()[
        "data"
    ]
    assert await service.claim(shown["claim_code"], "desk") is not None
    assert (
        await claim_poll(client, real["device_id"], real["api_key"])
    ).status_code == 200


# --- 4. one address's guessed keys exhaust the device limit of every display at it ---


async def test_garbage_keys_from_one_address_do_not_lock_out_a_display_there(
    client: httpx.AsyncClient,
) -> None:
    device = await register(client, "70:B8:F6:F1:00:07")
    for _ in range(120):
        await client.get(
            f"{API}/{uuid.uuid4()}/config", headers=bearer("ltd_" + "A" * 43)
        )
    answer = await claim_poll(client, device["device_id"], device["api_key"])
    assert answer.status_code == 200, (answer.status_code, answer.text[:200])


async def test_control_119_garbage_keys_leave_the_display_working(
    client: httpx.AsyncClient,
) -> None:
    device = await register(client, "70:B8:F6:F1:00:08")
    for _ in range(119):
        await client.get(
            f"{API}/{uuid.uuid4()}/config", headers=bearer("ltd_" + "A" * 43)
        )
    answer = await claim_poll(client, device["device_id"], device["api_key"])
    assert answer.status_code == 200


# --- control: every pack's config fits the firmware's 8 KiB config buffer, with Content-Length ---


async def test_control_every_packs_config_fits_the_firmwares_buffer(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await register(client, "70:B8:F6:F1:00:09")
    assert await DeviceCoreService(db).claim(device["claim_code"], "x" * 60)
    largest = 0
    for pack, scheme in palettes():
        await db.execute(
            text("UPDATE device SET theme_pack = :p, theme_scheme = :s"),
            {"p": pack, "s": scheme.value},
        )
        answer = await claim_poll(client, device["device_id"], device["api_key"])
        assert answer.status_code == 200
        length = int(answer.headers["content-length"])
        largest = max(largest, length)
    assert 0 < largest < 8192, largest
