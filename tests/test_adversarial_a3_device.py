"""The device API under a race and a crowd: a display whose key waits beside a newer
registration, asking as the admin claims its code; one stranger with many addresses against a new
display; and a failed firmware download's report, from its intake to the admin's page. Each
`test_control_*` (or parameter named control) passes beside the case it bounds."""

import asyncio
from collections.abc import Iterator

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.api.deps import client_network
from app.core.rate_limit import limiter
from app.crud import device_crud
from app.db.database import async_session_maker
from app.models.device_model import Device, DeviceWaitingKey
from app.services.core import device_core_service as device_core
from app.services.core.device_core_service import (
    UNCLAIMED_KEPT,
    DeviceCoreService,
    hash_key,
)
from tests.conftest import signed_in_client
from tests.test_adversarial_api_v1_routers_device_router import (
    API,
    MAC,
    at_address,
    bearer,
    claimed,
    poll,
    register,
    send_registration,
)

SETTLE_S = 0.5
BOUND_S = 10.0


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


# --- 1. the display's poll while the admin's claim of its code commits ---


@pytest.mark.parametrize(
    "stranger_registers", [False, True], ids=["control", "waiting"]
)
async def test_a_display_polling_as_its_code_is_claimed_keeps_its_key(
    real_commits: None, stranger_registers: bool
) -> None:
    """The display shows its code; in the second case a stranger who knows its MAC registered
    after it, so its key waits beside the newer one. Its poll arrives while the admin's claim of
    its code has not committed. A 401 makes the display forget its key and register again."""
    async with at_address("192.0.2.10") as desk, at_address("192.0.2.66") as stranger:
        held = await register(desk)
        if stranger_registers:
            await register(stranger)
        assert (await poll(desk, held)).status_code == 200
        admin = async_session_maker()
        try:
            await admin.begin()
            assert await DeviceCoreService(admin).claim(held["claim_code"], "Desk")
            racing = asyncio.create_task(poll(desk, held))
            await asyncio.sleep(SETTLE_S)
            await admin.commit()
            answer = await asyncio.wait_for(racing, BOUND_S)
        finally:
            await admin.close()
        async with async_session_maker() as s:
            row = await s.scalar(select(Device).where(Device.mac_address == MAC))
        assert row is not None
        # The claim made this very key the display's own.
        assert row.api_key_hash == hash_key(held["api_key"])
        assert (await poll(desk, held)).status_code == 200
        assert answer.status_code == 200, (
            f"the display's own, just claimed key was answered {answer.status_code}"
        )


@pytest.mark.parametrize("claimed_first", [False, True], ids=["control", "between"])
async def test_a_claim_committing_between_the_two_places_a_key_is_looked_up_keeps_it(
    real_commits: None, monkeypatch: pytest.MonkeyPatch, claimed_first: bool
) -> None:
    """The key is looked for on the devices' rows, then among the waiting keys; the claim moves it
    from the second to the first in between."""
    async with at_address("192.0.2.10") as desk, at_address("192.0.2.66") as other:
        held = await register(desk)
        await register(other)
        waiting_key, claims = device_crud.waiting_key_by_prefix, []

        async def lookup(db: AsyncSession, prefix: str) -> DeviceWaitingKey | None:
            if claimed_first and not claims:
                claims.append(held["claim_code"])
                async with async_session_maker() as s, s.begin():
                    assert await DeviceCoreService(s).claim(held["claim_code"], None)
            return await waiting_key(db, prefix)

        monkeypatch.setattr(device_crud, "waiting_key_by_prefix", lookup)
        assert (await poll(desk, held)).status_code == 200


# --- 2. one stranger with many addresses, against a display being set up ---


async def _made_up(address: str, n: int) -> None:
    async with at_address(address) as c:
        answer = await c.post(
            f"{API}/register",
            json={
                "mac_address": f"70:B8:F6:0A:{n // 256:02X}:{n % 256:02X}",
                "hardware_model": "d1001",
                "firmware_version": "x",
            },
        )
        assert answer.status_code == 201, answer.text


@pytest.mark.parametrize("many", [False, True], ids=["control", "one-ipv6-64"])
async def test_a_stranger_with_a_64_cannot_keep_a_new_display_from_being_claimed(
    real_commits: None, many: bool
) -> None:
    """The stranger fills the real cap with made-up MACs, all heard from within two minutes, then
    registers one more before each of the display's polls, from one address or from the addresses
    of one IPv6 /64, its allowance reset for it. The display's registration is never ended."""

    def address(n: int) -> str:
        return f"2001:db8::{n + 1:x}" if many else "2001:db8::1"

    for n in range(UNCLAIMED_KEPT):
        if n % 10 == 0:
            limiter.reset()
        await _made_up(address(n), n)
    async with at_address("192.0.2.10") as desk:
        held = await register(desk)
        for n in range(UNCLAIMED_KEPT, UNCLAIMED_KEPT + 10):
            limiter.reset()
            await _made_up(address(n), n)
            assert (await poll(desk, held)).status_code == 200, n
        async with async_session_maker() as s, s.begin():
            assert await DeviceCoreService(s).claim(held["claim_code"], None)


async def test_one_ipv6_64_has_one_registration_allowance(real_commits: None) -> None:
    for n in range(10):
        await _made_up(f"2001:db8::{n + 1:x}", n)
    async with (
        at_address("2001:db8::ffff:1") as same,
        at_address("2001:db8:0:1::1") as c,
    ):
        assert (await send_registration(same)).status_code == 429
        assert (await send_registration(c)).status_code == 201


@pytest.mark.parametrize(
    ("address", "client"),
    [
        ("192.0.2.7", "192.0.2.7"),
        ("::ffff:192.0.2.7", "192.0.2.7"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("fe80::1%eth0", "fe80::/64"),
        ("testclient", "testclient"),
    ],
)
def test_a_registration_is_counted_for_the_client_behind_its_address(
    address: str, client: str
) -> None:
    request = Request({"type": "http", "headers": [], "client": (address, 1)})
    assert client_network(request) == client


@pytest.mark.parametrize("addresses", [25, 50], ids=["control", "one-each"])
async def test_a_stranger_with_an_address_for_each_display_cannot_push_out_a_new_one(
    real_commits: None, monkeypatch: pytest.MonkeyPatch, addresses: int
) -> None:
    """A cap of 40, filled from 25 or 50 IPv4 addresses, each inside its hourly allowance: with
    50, every address holds one display, the new one's included."""
    monkeypatch.setattr(device_core, "UNCLAIMED_KEPT", 40)
    for n in range(40):
        await _made_up(f"198.51.100.{n % addresses + 1}", n)
    async with at_address("192.0.2.10") as desk:
        held = await register(desk)
        for n in range(40, 50):
            await _made_up(f"198.51.100.{n % addresses + 1}", n)
            assert (await poll(desk, held)).status_code == 200, n
        async with async_session_maker() as s, s.begin():
            assert await DeviceCoreService(s).claim(held["claim_code"], None)


# --- 3. a failed firmware download's report ---


async def test_control_a_failed_download_s_report_is_kept_whole_and_escaped(
    db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """The longest text the firmware writes (199 characters), holding markup: stored as sent,
    escaped on the display's page, and in no log line."""
    detail = (
        "read at 1310720 of 2621440 bytes: <script>alert(1)</script> "
        "(ESP_ERR_HTTP_EAGAIN), TLS -0x7100; internal RAM 20480 free, 8192 in one piece"
    ).ljust(199, "x")
    async with at_address("192.0.2.10") as desk:
        held = await claimed(desk, db)
        answer = await desk.post(
            f"{API}/{held['device_id']}/telemetry",
            headers=bearer(held["api_key"]),
            json={"errors": [{"code": "firmware_download_failed", "detail": detail}]},
        )
    assert answer.status_code == 200, answer.text
    async with signed_in_client(db) as admin:
        page: httpx.Response = await admin.get(f"/admin/devices/{held['device_id']}")
    assert page.status_code == 200
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text
    assert "TLS -0x7100" in page.text
    assert "TLS -0x7100" not in caplog.text
