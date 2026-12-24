"""The device API's rate limits (the per-address cap before any lookup, refused keys apart, a
Retry-After on every 429), the lock authenticate takes against a slow body, the sliding claim
code, and the claim-code draw's savepoint."""

import asyncio
import itertools
import secrets
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import REFUSED_KEY_LIMIT
from app.core.rate_limit import limiter
from app.db.database import async_session_maker
from app.main import app
from app.models.device_model import Device
from app.schemas.device_schema import DeviceRegisterRequest
from app.services.core.device_core_service import DeviceCoreService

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


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def register(client: httpx.AsyncClient, mac: str) -> dict[str, str]:
    answer = await client.post(f"{API}/register", json=body(mac))
    assert answer.status_code == 201, answer.text
    data: dict[str, str] = answer.json()["data"]
    return data


def garbage_key() -> str:
    return "ltd_" + secrets.token_urlsafe(32)


# --- 1. the refused-key limit ---


async def test_guessed_keys_from_one_address_are_refused_past_the_limit(
    client: httpx.AsyncClient,
) -> None:
    """A wrong key shaped like a real one counts against the refused-key limit as a malformed
    one does: 401 up to it, 429 past it."""
    statuses = []
    for _ in range(REFUSED_KEY_LIMIT.amount + 10):
        answer = await client.get(
            f"{API}/{uuid.uuid4()}/config", headers=bearer(garbage_key())
        )
        statuses.append(answer.status_code)
    assert statuses[: REFUSED_KEY_LIMIT.amount] == [401] * REFUSED_KEY_LIMIT.amount
    assert set(statuses[REFUSED_KEY_LIMIT.amount :]) == {429}


async def test_control_the_refused_key_429_carries_retry_after_and_the_envelope(
    client: httpx.AsyncClient,
) -> None:
    for _ in range(60):
        await client.get(f"{API}/{uuid.uuid4()}/config")
    answer = await client.get(
        f"{API}/{uuid.uuid4()}/config", headers={"Authorization": "Basic x"}
    )
    assert answer.status_code == 429
    assert answer.headers.get("retry-after") == "60"
    assert answer.json()["error"] == "TOO_MANY_REQUESTS"


async def test_a_displays_own_429_carries_retry_after(
    client: httpx.AsyncClient,
) -> None:
    """The per-address-and-key limit's 429 (slowapi's) says when to come back, as the
    refused-key one does."""
    device = await register(client, "70:B8:F6:A7:00:01")
    url = f"{API}/{device['device_id']}/config"
    for _ in range(120):
        ok = await client.get(url, headers=bearer(device["api_key"]))
        assert ok.status_code == 200
    answer = await client.get(url, headers=bearer(device["api_key"]))
    assert answer.status_code == 429
    assert answer.json()["error"] == "TOO_MANY_REQUESTS"
    assert "retry-after" in answer.headers, dict(answer.headers)


async def test_control_limiter_reset_clears_the_refused_key_count(
    client: httpx.AsyncClient,
) -> None:
    statuses = [
        (
            await client.get(f"{API}/{uuid.uuid4()}/config", headers=bearer("x"))
        ).status_code
        for _ in range(61)
    ]
    assert statuses[-1] == 429
    limiter.reset()
    again = await client.get(f"{API}/{uuid.uuid4()}/config", headers=bearer("x"))
    assert again.status_code == 401


async def test_control_a_display_at_an_exhausted_address_keeps_working(
    client: httpx.AsyncClient,
) -> None:
    device = await register(client, "70:B8:F6:A7:00:02")
    for _ in range(200):
        await client.get(f"{API}/{uuid.uuid4()}/config", headers=bearer(garbage_key()))
    answer = await client.get(
        f"{API}/{device['device_id']}/config", headers=bearer(device["api_key"])
    )
    assert answer.status_code == 200


# --- 2. the lock authenticate takes ---


async def test_control_a_slow_telemetry_body_holds_no_lock(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    device = await register(client, "70:B8:F6:A7:00:03")
    base = f"{API}/{device['device_id']}"

    async def slow() -> AsyncIterator[bytes]:
        yield b'{"wifi_rssi": -40,'
        await asyncio.sleep(3)
        yield b' "errors": []}'

    sending = asyncio.ensure_future(
        client.post(
            f"{base}/telemetry",
            content=slow(),
            headers={**bearer(device["api_key"]), "Content-Type": "application/json"},
        )
    )
    await asyncio.sleep(0.5)
    started = time.monotonic()
    answer = await client.get(f"{base}/config", headers=bearer(device["api_key"]))
    waited = time.monotonic() - started
    report = await sending
    assert answer.status_code == 200 and report.status_code == 200, report.text
    assert waited < 1.5, f"config waited {waited:.1f}s behind a slow body"


# --- 3. the sliding claim code and the savepoint draw ---


def _clashing_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    fresh = (f"Q{n:05d}".replace("0", "Z").replace("1", "Y") for n in itertools.count())
    chars = itertools.chain.from_iterable(itertools.chain(["CLASHX", "CLASHX"], fresh))
    monkeypatch.setattr(secrets, "choice", lambda _alphabet: next(chars))


async def _holding_clashx_uncommitted(
    mac: str, request: Awaitable[httpx.Response]
) -> httpx.Response:
    other = async_session_maker()
    try:
        await other.begin()
        await DeviceCoreService(other).register(
            DeviceRegisterRequest.model_validate(body(mac))
        )
        racing = asyncio.ensure_future(request)
        await asyncio.sleep(0.5)
        await other.commit()
        answer = await asyncio.wait_for(racing, 10)
    finally:
        await other.close()
    return answer


async def row(mac: str) -> Device:
    async with async_session_maker() as s:
        device = await s.scalar(select(Device).where(Device.mac_address == mac))
    assert device is not None
    return device


async def test_a_new_macs_registration_clashing_on_a_code_is_retried(
    client: httpx.AsyncClient, real_commits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clashing_codes(monkeypatch)
    mac = "70:B8:F6:A7:00:04"
    answer = await _holding_clashx_uncommitted(
        "70:B8:F6:A7:00:05", client.post(f"{API}/register", json=body(mac))
    )
    assert answer.status_code == 201, answer.text
    data = answer.json()["data"]
    stored = await row(mac)
    assert stored.claim_code == data["claim_code"] != "CLASHX"
    assert str(stored.id) == data["device_id"]


async def test_a_config_after_a_clash_answers_the_rows_code_and_settings(
    client: httpx.AsyncClient, real_commits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = "70:B8:F6:A7:00:06"
    device = await register(client, mac)
    async with async_session_maker() as s, s.begin():
        await s.execute(
            update(Device)
            .where(Device.mac_address == mac)
            .values(claim_code=None, claim_code_expires_at=None, theme_pack="nope")
        )
    _clashing_codes(monkeypatch)
    answer = await _holding_clashx_uncommitted(
        "70:B8:F6:A7:00:07",
        client.get(
            f"{API}/{device['device_id']}/config?firmware_version=9.9",
            headers=bearer(device["api_key"]),
        ),
    )
    assert answer.status_code == 200, answer.text
    data = answer.json()["data"]
    stored = await row(mac)
    assert data["claim_code"] == stored.claim_code != "CLASHX"
    assert stored.firmware_version == "9.9"
    assert stored.last_seen_at is not None


async def test_control_a_claimed_devices_own_key_extends_no_code(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    mac = "70:B8:F6:A7:00:08"
    first = await register(client, mac)
    assert await DeviceCoreService(db).claim(first["claim_code"], "desk")
    pending = await register(client, mac)
    soon = datetime.now(UTC) + timedelta(minutes=1)
    await db.execute(
        update(Device)
        .where(Device.mac_address == mac)
        .values(claim_code_expires_at=soon)
    )
    own = await client.get(
        f"{API}/{first['device_id']}/config", headers=bearer(first["api_key"])
    )
    assert own.json()["data"]["status"] == "active"
    query = text("SELECT claim_code_expires_at FROM device WHERE mac_address = :m")
    assert await db.scalar(query, {"m": mac}) == soon
    # The stranger's pending key, polling, keeps its code alive (docs/API.md: by design).
    await client.get(
        f"{API}/{first['device_id']}/config", headers=bearer(pending["api_key"])
    )
    assert await db.scalar(query, {"m": mac}) > soon + timedelta(hours=23)


async def test_control_an_expired_code_is_revived_by_the_waiting_displays_poll(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    mac = "70:B8:F6:A7:00:09"
    device = await register(client, mac)
    past = datetime.now(UTC) - timedelta(days=3)
    await db.execute(
        update(Device)
        .where(Device.mac_address == mac)
        .values(claim_code_expires_at=past)
    )
    service = DeviceCoreService(db)
    assert await service.claim(device["claim_code"], "x") is None
    shown = await client.get(
        f"{API}/{device['device_id']}/config", headers=bearer(device["api_key"])
    )
    assert shown.json()["data"]["claim_code"] == device["claim_code"]
    assert await service.claim(device["claim_code"], "x") is not None


async def test_a_passing_answer_carries_no_retry_after(
    client: httpx.AsyncClient,
) -> None:
    created = await client.post(
        f"{API}/register",
        json={
            "mac_address": "70:B8:F6:A7:00:09",
            "hardware_model": "d1001",
            "firmware_version": "1",
        },
    )
    assert created.status_code == 201 and "retry-after" not in created.headers
    device = created.json()["data"]
    answer = await client.get(
        f"{API}/{device['device_id']}/config", headers=bearer(device["api_key"])
    )
    assert answer.status_code == 200 and "retry-after" not in answer.headers
