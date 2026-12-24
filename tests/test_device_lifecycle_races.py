"""The device lifecycle's state changes against each other, committed on the real stack (a
registration or a code refresh racing an admin's claim), the device body cap's answer, and the
settings shapes the database refuses."""

import asyncio
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.body_limit import SMALL_BODY_LIMIT
from app.core.rate_limit import limiter
from app.db.database import async_session_maker
from app.main import app
from app.models.device_model import Device
from app.models.enum_model import DeviceStatus
from app.schemas.device_schema import DeviceIdentity, DeviceRegisterRequest
from app.services.core.device_core_service import DeviceCoreService, hash_key
from tests.test_admin_device import raw_playlist

API = "/api/v1/devices"
# Long enough that the second session has run its reads and is waiting on the row lock.
SETTLE_S = 0.5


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


async def row(mac: str) -> Device:
    async with async_session_maker() as s:
        device = await s.scalar(select(Device).where(Device.mac_address == mac))
    assert device is not None
    return device


# --- a stranger's registration racing the admin's claim takes the device it claimed ---


async def test_a_registration_racing_a_claim_never_takes_the_claimed_device(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    mac = "70:B8:F6:DD:00:01"
    device = await register(client, mac)
    admin = async_session_maker()
    stranger = async_session_maker()
    try:
        # The admin's claim holds the row (FOR UPDATE) and has written it, not yet committed.
        await admin.begin()
        claimed = await DeviceCoreService(admin).claim(device["claim_code"], "desk")
        assert claimed is not None

        # A stranger who knows the MAC registers meanwhile: it reads the row as unclaimed.
        async def stranger_registers() -> str:
            await stranger.begin()
            got = await DeviceCoreService(stranger).register(
                DeviceRegisterRequest.model_validate(body(mac))
            )
            await stranger.commit()
            return got.api_key

        racing = asyncio.create_task(stranger_registers())
        await asyncio.sleep(SETTLE_S)
        await admin.commit()
        stranger_key = await racing
    finally:
        await admin.close()
        await stranger.close()

    after = await row(mac)
    assert after.status is DeviceStatus.ACTIVE
    # The claimed device keeps its own key; the stranger's is at most pending.
    assert after.api_key_hash == hash_key(device["api_key"]), (
        "the stranger's key became the claimed device's key"
    )
    assert after.api_key_hash != hash_key(stranger_key)
    # And the stranger's key does not read the active device as its own.
    answer = await client.get(
        f"{API}/{device['device_id']}/config",
        headers={"Authorization": f"Bearer {stranger_key}"},
    )
    assert answer.json()["data"]["status"] != "active"


async def test_control_a_registration_after_a_claim_is_only_pending(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    mac = "70:B8:F6:DD:00:02"
    device = await register(client, mac)
    async with async_session_maker() as s, s.begin():
        assert await DeviceCoreService(s).claim(device["claim_code"], "desk")
    stranger = await register(client, mac)
    after = await row(mac)
    assert after.api_key_hash == hash_key(device["api_key"])
    assert after.pending_key_hash == hash_key(stranger["api_key"])


# --- a refresh racing the claim leaves a live claim code on the claimed device ---


async def test_a_refresh_racing_a_claim_leaves_no_live_code_on_the_claimed_device(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    mac = "70:B8:F6:DD:00:03"
    device = await register(client, mac)
    admin = async_session_maker()
    refresher = async_session_maker()
    try:
        await admin.begin()
        assert await DeviceCoreService(admin).claim(device["claim_code"], "desk")

        async def device_refreshes() -> object:
            await refresher.begin()
            identity = DeviceIdentity(
                id=device["device_id"], status=DeviceStatus.UNCLAIMED, pending=False
            )
            got = await DeviceCoreService(refresher).refresh_claim_code(identity)
            await refresher.commit()
            return got

        racing = asyncio.create_task(device_refreshes())
        await asyncio.sleep(SETTLE_S)
        await admin.commit()
        await racing
    finally:
        await admin.close()
        await refresher.close()

    after = await row(mac)
    assert after.status is DeviceStatus.ACTIVE
    assert after.claim_code is None, (
        f"an active device holds the live claim code {after.claim_code}"
    )


# --- the body cap's 413 ---


async def test_the_body_caps_413_carries_the_security_headers_and_its_length(
    client: httpx.AsyncClient,
) -> None:
    answer = await client.post(
        f"{API}/register",
        content=b"x" * (SMALL_BODY_LIMIT + 1),
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 413
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["cache-control"] == "no-store"
    assert int(answer.headers["content-length"]) == len(answer.content)
    assert answer.json()["error"] == "CONTENT_TOO_LARGE"


async def test_a_body_exactly_at_the_cap_is_read(client: httpx.AsyncClient) -> None:
    padding = SMALL_BODY_LIMIT - len(b'{"x":""}')
    payload = b'{"x":"' + b"a" * padding + b'"}'
    assert len(payload) == SMALL_BODY_LIMIT
    answer = await client.post(
        f"{API}/register",
        content=payload,
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 422


# --- a settings row no form wrote: the database refuses the shapes config could not read ---


@pytest.mark.parametrize(
    ("table", "dirty"),
    [
        ("device_playlist", "page_seconds = '[]'::jsonb"),
        ("device_playlist", "page_seconds = 'null'::jsonb"),
        ("device_playlist", "page_seconds = '\"30\"'::jsonb"),
        ("device_playlist", "page_show_seconds = '[]'::jsonb"),
        ("device_playlist", "rotate_seconds = 3601"),
        ("device", "theme_scheme = 'sepia'"),
        ("device", "theme_scheme = 'Dark'"),
        ("device", "status = 'claimed'"),
        ("device", "hardware_model = 'd1002'"),
    ],
    ids=[
        "cadence-array",
        "cadence-json-null",
        "cadence-string",
        "show-times-array",
        "rotate-over-an-hour",
        "unknown-scheme",
        "scheme-case",
        "unknown-status",
        "unknown-model",
    ],
)
async def test_the_database_refuses_a_settings_value_config_could_not_read(
    client: httpx.AsyncClient, db: AsyncSession, table: str, dirty: str
) -> None:
    device = await register(client, "70:B8:F6:DD:00:04")
    await raw_playlist(db, device["device_id"])
    with pytest.raises(IntegrityError):
        async with db.begin_nested():
            await db.execute(text(f"UPDATE {table} SET {dirty}"))


async def test_control_a_dirty_cadence_object_still_answers_a_config(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await register(client, "70:B8:F6:DD:00:05")
    await raw_playlist(db, device["device_id"], page_seconds="'{\"x\": 1}'::jsonb")

    answer = await client.get(
        f"{API}/{device['device_id']}/config",
        headers={"Authorization": f"Bearer {device['api_key']}"},
    )
    assert answer.status_code == 200, answer.text


# --- security controls: an expired code, a disabled device's pending key ---


async def test_control_an_expired_claim_code_cannot_be_claimed(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await register(client, "70:B8:F6:DD:00:06")
    await db.execute(
        text("UPDATE device SET claim_code_expires_at = now() - interval '1 second'")
    )
    assert await DeviceCoreService(db).claim(device["claim_code"], "x") is None


async def test_control_a_disabled_devices_pending_key_does_not_reactivate_it(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    mac = "70:B8:F6:DD:00:07"
    device = await register(client, mac)
    assert await DeviceCoreService(db).claim(device["claim_code"], "desk")
    await db.execute(text("UPDATE device SET status = 'disabled'"))
    stranger = await register(client, mac)
    auth = {"Authorization": f"Bearer {stranger['api_key']}"}
    url = f"{API}/{device['device_id']}"
    config = (await client.get(f"{url}/config", headers=auth)).json()["data"]
    assert config["status"] == "unclaimed" and config["name"] is None
    refreshed = await client.post(f"{url}/refresh-claim-code", headers=auth)
    assert refreshed.status_code == 200
    reported = await client.post(f"{url}/telemetry", json={}, headers=auth)
    assert reported.status_code == 200
    own = {"Authorization": f"Bearer {device['api_key']}"}
    mine = (await client.get(f"{url}/config", headers=own)).json()["data"]
    assert mine["status"] == "disabled"
