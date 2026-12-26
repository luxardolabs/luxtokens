"""The device API, fourth audit: the waiting list against one machine with many addresses and
against a MAC registered before its display, a claim whose code moves as it is looked up, and what
one display's key makes the store keep. Each case has its control."""

import asyncio
import json
import re
import secrets
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DEVICE_RATE_LIMIT
from app.core.rate_limit import limiter
from app.db.database import async_session_maker
from app.models.device_model import Device, DeviceTelemetry
from app.schemas.device_schema import DeviceRegisterRequest
from app.services.core import device_core_service as device_core
from app.services.core.device_core_service import (
    CONFIG_SECONDS,
    HOME_DISPLAYS,
    REPORTS_KEPT_FOR,
    REPORTS_PER_CYCLE,
    DeviceCoreService,
)
from tests.test_adversarial_a3_device import _made_up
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

ROOT = Path(__file__).resolve().parents[1]
API_GUIDE = ROOT / "docs" / "API.md"
OPENAPI = ROOT / "openapi.json"
SETTLE_S = 0.5
BOUND_S = 10.0


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


# --- 1. one machine with many addresses, each inside its hourly allowance ---

ADDRESSES = 253  # every other host of one IPv4 /24


@pytest.mark.parametrize(
    "after", [ADDRESSES // 2, ADDRESSES + 5], ids=["control-half-a-round", "a-round"]
)
async def test_a_round_of_registrations_does_not_drop_a_display_just_switched_on(
    real_commits: None, after: int
) -> None:
    """The real cap and the real limits, never reset: a /24's addresses hold three made-up
    displays each; the owner switches one on, which keeps asking; then each address registers
    once more, its fourth of the ten an hour it has."""
    for n in range(ADDRESSES * HOME_DISPLAYS):
        await _made_up(f"198.51.100.{n % ADDRESSES + 1}", n)
    async with at_address("192.0.2.10") as desk:
        held = await register(desk)
        for n in range(after):
            await _made_up(
                f"198.51.100.{n % ADDRESSES + 1}", ADDRESSES * HOME_DISPLAYS + n
            )
            if n % 10 == 0 or n == after - 1:
                answer = await poll(desk, held)
                assert answer.status_code == 200, (
                    f"dropped after {n + 1} registrations from {ADDRESSES} addresses"
                )


async def test_a_new_display_is_not_dropped_as_a_whole_network_goes_on_registering(
    real_commits: None,
) -> None:
    """The same machine registers two more from each address, which fills the list; the display
    registers again on each 401, as its contract says."""
    for n in range(ADDRESSES * HOME_DISPLAYS):
        await _made_up(f"198.51.100.{n % ADDRESSES + 1}", n)
    drops = 0
    async with at_address("192.0.2.10") as desk:
        held = await register(desk)
        for n in range(ADDRESSES * 2):
            await _made_up(
                f"198.51.100.{n % ADDRESSES + 1}", ADDRESSES * HOME_DISPLAYS + n
            )
            if n % 10 == 0 and (await poll(desk, held)).status_code == 401:
                drops += 1
                again = await send_registration(desk)
                assert again.status_code == 201, f"refused after {drops} drops"
                held = again.json()["data"]
    assert drops == 0, f"the display lost its key and its code {drops} times"


# --- 2. a stranger who registered the display's MAC before the display did ---


@pytest.mark.parametrize("before", [False, True], ids=["control-after", "before"])
async def test_a_mac_registered_first_by_a_stranger_does_not_cost_its_display_its_key(
    real_commits: None, monkeypatch: pytest.MonkeyPatch, before: bool
) -> None:
    """A cap of 10. The stranger's address holds 8 made-up displays and has registered the
    display's MAC, before or after the display itself did. The display is asking all along."""
    monkeypatch.setattr(device_core, "UNCLAIMED_KEPT", 10)
    for n in range(8):
        await _made_up("192.0.2.66", n)
    async with at_address("192.0.2.10") as desk, at_address("192.0.2.66") as stranger:
        if before:
            await register(stranger)
            held = await register(desk)
        else:
            held = await register(desk)
            await register(stranger)
        await _made_up("192.0.2.77", 100)
        assert (await poll(desk, held)).status_code == 200
        limiter.reset()
        await _made_up("192.0.2.66", 101)
        assert (await poll(desk, held)).status_code == 200, (
            "the display still asking was dropped as the stranger's latest"
        )


# --- 3. the admin claims a code while another registration of the MAC commits ---


@pytest.mark.parametrize(
    "in_flight", [False, True], ids=["control-committed", "in-flight"]
)
async def test_a_code_is_claimed_while_another_registration_moves_it(
    real_commits: None, in_flight: bool
) -> None:
    """A registration of the same MAC moves the display's code from its row to the waiting keys;
    the claim of that live code comes before or after its commit."""
    async with at_address("192.0.2.10") as desk:
        held = await register(desk)

        async def claim() -> bool:
            async with async_session_maker() as s, s.begin():
                got = await DeviceCoreService(s).claim(held["claim_code"], "Desk")
                return got is not None

        other = async_session_maker()
        try:
            await other.begin()
            await DeviceCoreService(other).register(
                DeviceRegisterRequest.model_validate(
                    {
                        "mac_address": MAC,
                        "hardware_model": "d1001",
                        "firmware_version": "x",
                    }
                ),
                "192.0.2.66",
            )
            if in_flight:
                claiming = asyncio.create_task(claim())
                await asyncio.sleep(SETTLE_S)
                await other.commit()
            else:
                await other.commit()
                claiming = asyncio.create_task(claim())
            first = await asyncio.wait_for(claiming, BOUND_S)
        finally:
            await other.close()
        # The code was live throughout: asked again, it claims.
        assert first or await claim()
        assert first, "a live code was answered as one no display shows"


# --- 4. what one display's key makes the store keep ---


@pytest.mark.parametrize("minutes", [0, 2], ids=["control-one-report", "two-minutes"])
async def test_one_key_cannot_fill_the_store_with_reports(
    db: AsyncSession, minutes: int
) -> None:
    """A display reports every CONFIG_SECONDS; its key is let 120 calls a minute, each of up to
    16 KiB, and every report is kept for 30 days. Ten times a display's own rate is allowed here."""
    per_minute = int(DEVICE_RATE_LIMIT.split("/", maxsplit=1)[0])
    async with at_address("192.0.2.10") as desk:
        held = await claimed(desk, db)
        url = f"{API}/{held['device_id']}/telemetry"
        for n in range(max(minutes * per_minute, 1)):
            if n % per_minute == 0:
                limiter.reset()
            lines = [secrets.token_urlsafe(180) for _ in range(62)]
            answer = await desk.post(
                url, headers=bearer(held["api_key"]), json={"crash": {"lines": lines}}
            )
            assert answer.status_code in (200, 429), answer.text
    kept, size = (
        await db.execute(
            select(func.count(), func.sum(func.pg_column_size(DeviceTelemetry.crash)))
        )
    ).one()
    span = timedelta(minutes=max(minutes, 1))
    a_month = int(size) * (REPORTS_KEPT_FOR / span)
    allowed = 10 * max(1, int(span.total_seconds() // CONFIG_SECONDS))
    assert kept <= allowed, (
        f"{kept} reports, {int(size):,} bytes kept from {minutes} minutes of one key: "
        f"{a_month / 1e9:.0f} GB over the {REPORTS_KEPT_FOR.days} days they are kept"
    )


async def test_a_report_past_the_rate_updates_the_readings_and_keeps_its_crash(
    db: AsyncSession,
) -> None:
    """Not stored, so the display is told its crash is not: it sends it again. The readings on
    the display's page are the latest all the same."""
    async with at_address("192.0.2.10") as desk:
        held = await claimed(desk, db)
        url = f"{API}/{held['device_id']}/telemetry"
        stored = []
        for n in range(REPORTS_PER_CYCLE + 1):
            answer = await desk.post(
                url,
                headers=bearer(held["api_key"]),
                json={"wifi_rssi": -40 - n, "crash": {"lines": [f"crash {n}"]}},
            )
            stored.append(answer.json()["data"]["crash_stored"])
    assert stored == [True] * REPORTS_PER_CYCLE + [False]
    row = await db.scalar(
        select(Device)
        .where(Device.mac_address == MAC)
        .execution_options(populate_existing=True)
    )
    assert row is not None and row.wifi_rssi == -40 - REPORTS_PER_CYCLE


# --- 5. the device routes the API guide lists ---


def test_every_device_route_in_the_guide_exists() -> None:
    """docs/API.md's route table against the routes openapi.json is generated from."""
    listed = re.findall(
        r"^\| `(GET|POST|PATCH) (/api/v1/devices/[^`?]+)", API_GUIDE.read_text(), re.M
    )
    served = {
        (method.upper(), path)
        for path, methods in json.loads(OPENAPI.read_text())["paths"].items()
        for method in methods
    }
    assert len(listed) >= 5
    missing = [r for r in listed if r not in served]
    assert not missing, f"the guide lists routes the server does not have: {missing}"
