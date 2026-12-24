"""The device API's row locks under a committed admin claim (a pending key's calls, a replaced
key's report), the claim-code draw against a code another transaction holds uncommitted, and every
call on one device and its neighbours at once finishing within a bound."""

import asyncio
import itertools
import secrets
from collections.abc import AsyncIterator, Awaitable, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.core.rate_limit import limiter
from app.db.database import async_session_maker
from app.main import app
from app.models.device_model import Device, DeviceTelemetry
from app.models.enum_model import DeviceStatus
from app.schemas.device_schema import DeviceRegisterRequest
from app.services.core.device_core_service import DeviceCoreService, hash_key

API = "/api/v1/devices"
SETTLE_S = 0.5
# A device polls its config every 15 s: no call may wait anywhere near that on a lock.
BOUND_S = 10.0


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


async def row(mac: str) -> Device:
    async with async_session_maker() as s:
        device = await s.scalar(select(Device).where(Device.mac_address == mac))
    assert device is not None
    return device


async def claim(code: str) -> None:
    async with async_session_maker() as s, s.begin():
        assert await DeviceCoreService(s).claim(code, "desk")


async def claimed_with_pending(
    client: httpx.AsyncClient, mac: str
) -> tuple[dict[str, str], dict[str, str]]:
    """A claimed device (its own key), re-registered: (first registration, pending one)."""
    first = await register(client, mac)
    await claim(first["claim_code"])
    again = await register(client, mac)
    return first, again


async def while_claim_uncommitted(
    code: str, request: Awaitable[httpx.Response]
) -> httpx.Response:
    """The admin's claim of `code` holds the row, uncommitted, while `request` authenticates
    (seeing the row as it was) and waits on the row lock; then the claim commits."""
    admin = async_session_maker()
    try:
        await admin.begin()
        assert await DeviceCoreService(admin).claim(code, "desk")
        racing = asyncio.ensure_future(request)
        await asyncio.sleep(SETTLE_S)
        await admin.commit()
        answer = await asyncio.wait_for(racing, BOUND_S)
    finally:
        await admin.close()
    return answer


# --- 1. a pending key whose code is claimed while its request waits on the lock ---


async def test_a_pending_keys_refresh_racing_its_claim_leaves_no_live_code(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    mac = "70:B8:F6:EE:00:01"
    first, pending = await claimed_with_pending(client, mac)
    url = f"{API}/{first['device_id']}/refresh-claim-code"
    answer = await while_claim_uncommitted(
        pending["claim_code"], client.post(url, headers=bearer(pending["api_key"]))
    )
    after = await row(mac)
    assert after.status is DeviceStatus.ACTIVE
    assert after.api_key_hash == hash_key(pending["api_key"])
    assert after.claim_code is None, (
        f"the claimed device holds the live code {after.claim_code} "
        f"(refresh answered {answer.status_code}: {answer.text})"
    )


async def test_a_pending_keys_config_racing_its_claim_answers_active(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    mac = "70:B8:F6:EE:00:02"
    first, pending = await claimed_with_pending(client, mac)
    url = f"{API}/{first['device_id']}/config"
    answer = await while_claim_uncommitted(
        pending["claim_code"], client.get(url, headers=bearer(pending["api_key"]))
    )
    data = answer.json()["data"]
    after = await row(mac)
    assert after.status is DeviceStatus.ACTIVE
    assert data["status"] == "active" and after.claim_code is None, (
        f"the device's own key, claimed, was answered {data['status']} with code "
        f"{data['claim_code']}; the row holds the live code {after.claim_code}"
    )


async def test_a_replaced_keys_telemetry_racing_the_claim_is_not_stored(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    """The claim makes the pending key the device's: 'the one it had stops working'."""
    mac = "70:B8:F6:EE:00:03"
    first, pending = await claimed_with_pending(client, mac)
    url = f"{API}/{first['device_id']}/telemetry"
    answer = await while_claim_uncommitted(
        pending["claim_code"],
        client.post(url, json={"wifi_rssi": -40}, headers=bearer(first["api_key"])),
    )
    async with async_session_maker() as s:
        stored = await s.scalar(select(func.count()).select_from(DeviceTelemetry))
    assert stored == 0, (
        f"the key the claim replaced still wrote a report ({answer.status_code})"
    )


async def test_control_a_pending_keys_refresh_after_its_claim_is_refused(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    mac = "70:B8:F6:EE:00:04"
    first, pending = await claimed_with_pending(client, mac)
    await claim(pending["claim_code"])
    url = f"{API}/{first['device_id']}/refresh-claim-code"
    answer = await client.post(url, headers=bearer(pending["api_key"]))
    assert answer.status_code == 409
    assert (await row(mac)).claim_code is None
    config = await client.get(
        f"{API}/{first['device_id']}/config", headers=bearer(pending["api_key"])
    )
    assert config.json()["data"]["status"] == "active"


# --- 3. the savepoint retry on a claim-code clash, and the paths that have none ---


def _clashing_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The randomness the codes are drawn from: the first two codes are the same, later ones
    fresh (each code is six draws of one character)."""
    fresh = (f"Q{n:05d}".replace("0", "Z").replace("1", "Y") for n in itertools.count())
    chars = itertools.chain.from_iterable(itertools.chain(["CLASHX", "CLASHX"], fresh))
    monkeypatch.setattr(secrets, "choice", lambda _alphabet: next(chars))


async def clash_with(mac: str, request: Awaitable[httpx.Response]) -> httpx.Response:
    """Another device's registration holds the code CLASHX, uncommitted, while `request`
    draws the same code and waits on the unique index; then the registration commits."""
    other = async_session_maker()
    try:
        await other.begin()
        await DeviceCoreService(other).register(
            DeviceRegisterRequest.model_validate(body(mac))
        )
        racing = asyncio.ensure_future(request)
        await asyncio.sleep(SETTLE_S)
        await other.commit()
        answer = await asyncio.wait_for(racing, BOUND_S)
    finally:
        await other.close()
    return answer


async def test_a_re_registration_clashing_on_a_claim_code_is_retried(
    client: httpx.AsyncClient, real_commits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = "70:B8:F6:EE:00:05"
    first = await register(client, mac)
    await claim(first["claim_code"])
    _clashing_codes(monkeypatch)
    answer = await clash_with(
        "70:B8:F6:EE:00:06", client.post(f"{API}/register", json=body(mac))
    )
    assert answer.status_code == 201, answer.text
    after = await row(mac)
    assert after.status is DeviceStatus.ACTIVE
    assert after.api_key_hash == hash_key(first["api_key"])
    assert after.pending_key_hash == hash_key(answer.json()["data"]["api_key"])


async def test_a_config_drawing_a_clashing_code_draws_again(
    client: httpx.AsyncClient, real_commits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = "70:B8:F6:EE:00:07"
    device = await register(client, mac)
    async with async_session_maker() as s, s.begin():
        found = await s.scalar(select(Device).where(Device.mac_address == mac))
        assert found is not None
        # A waiting device with no code: config draws one.
        found.claim_code = None
        found.claim_code_expires_at = None
    _clashing_codes(monkeypatch)
    answer = await clash_with(
        "70:B8:F6:EE:00:08",
        client.get(
            f"{API}/{device['device_id']}/config", headers=bearer(device["api_key"])
        ),
    )
    assert answer.status_code == 200, answer.text


async def test_a_refresh_drawing_a_clashing_code_draws_again(
    client: httpx.AsyncClient, real_commits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = "70:B8:F6:EE:00:0B"
    device = await register(client, mac)
    _clashing_codes(monkeypatch)
    answer = await clash_with(
        "70:B8:F6:EE:00:0C",
        client.post(
            f"{API}/{device['device_id']}/refresh-claim-code",
            headers=bearer(device["api_key"]),
        ),
    )
    assert answer.status_code == 200, answer.text


# --- 1. no deadlock, no long wait: every call on one device and its neighbours at once ---


async def test_control_every_call_at_once_finishes_within_the_bound(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    mac_a, mac_b = "70:B8:F6:EE:00:09", "70:B8:F6:EE:00:0A"
    a_first, a_pending = await claimed_with_pending(client, mac_a)
    b = await register(client, mac_b)
    url = f"{API}/{a_first['device_id']}"
    own, pend = bearer(a_first["api_key"]), bearer(a_pending["api_key"])

    async def claims(code: str) -> None:
        async with async_session_maker() as s, s.begin():
            await DeviceCoreService(s).claim(code, "desk")

    calls: list[Awaitable[object]] = []
    for _ in range(3):
        calls += [
            client.get(f"{url}/config", headers=own),
            client.post(f"{url}/telemetry", json={"wifi_rssi": -50}, headers=own),
            client.get(f"{url}/config", headers=pend),
            client.post(f"{url}/refresh-claim-code", headers=pend),
            client.post(f"{API}/register", json=body(mac_a)),
            client.post(f"{API}/register", json=body(mac_b)),
            claims(a_pending["claim_code"]),
            claims(b["claim_code"]),
        ]
    results = await asyncio.wait_for(
        asyncio.gather(*calls, return_exceptions=True), BOUND_S * 3
    )
    for result in results:
        if isinstance(result, BaseException):
            raise result
        if isinstance(result, httpx.Response):
            assert result.status_code < 500, result.text
