"""Adversarial probes of LUXTOKENS-139 (a display's crashes and restarts): each failing probe
sits beside a control that passes."""

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.services.core.device_core_service import DeviceCoreService
from tests.test_device_crash import CRASH, acked, report, stored
from tests.test_device_hostile_input import claimed, post_telemetry, register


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


async def starts(
    db: AsyncSession, device: dict[str, str]
) -> list[tuple[datetime, int | None]]:
    [found] = await DeviceCoreService(db).crashes(uuid.UUID(device["device_id"]))
    return [(b.reported_at, b.uptime_seconds) for b in found.boots]


# --- security controls: another device's crash, a pending key ---


async def test_control_a_key_cannot_store_a_crash_on_another_device(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    mine = await claimed(client, db)
    other = await claimed(client, db, mac="02:00:00:00:00:77")
    answer = await client.post(
        f"/api/v1/devices/{other['device_id']}/telemetry",
        json={"crash": CRASH},
        headers={"Authorization": f"Bearer {mine['api_key']}"},
    )
    assert answer.status_code == 403
    assert await stored(db, other) == []


async def test_control_a_mac_only_registration_cannot_store_a_crash(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    attacker = await register(client)
    assert (
        acked(await post_telemetry(client, attacker, {"crash": CRASH}))["crash_stored"]
        is False
    )
    assert await stored(db, device) == []


# --- boots: the starts the read finds ---


async def test_control_a_restart_after_a_long_run_is_a_start(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    now = datetime.now(UTC)
    await report(db, device, now - timedelta(days=31), uptime=20, reason="power_on")
    await report(
        db, device, now - timedelta(minutes=10), uptime=3000, reason="power_on"
    )
    await report(db, device, now - timedelta(minutes=5), uptime=20, reason="panic")
    assert (now - timedelta(minutes=5), 20) in await starts(db, device)


async def test_probe_a_crash_before_the_next_report_is_a_start(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The display reports at boot (uptime ~20 s) and then every config_seconds (300): one that
    panics before its second report reboots and reports again at about the same uptime. Its
    restart is not below the previous uptime, so the read never sees it."""
    device = await claimed(client, db)
    now = datetime.now(UTC)
    await report(db, device, now - timedelta(minutes=10), uptime=20, reason="power_on")
    await report(
        db, device, now - timedelta(minutes=6), uptime=22, reason="panic", crash=CRASH
    )
    found = await starts(db, device)
    assert (now - timedelta(minutes=6), 22) in found, found


async def test_probe_a_crash_loop_s_every_start_is_counted(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """A display in a crash loop sends one report per boot, each at the same uptime."""
    device = await claimed(client, db)
    now = datetime.now(UTC)
    at = [now - timedelta(minutes=m) for m in (9, 6, 3)]
    for when in at:
        await report(db, device, when, uptime=18, reason="panic")
    assert await starts(db, device) == [(when, 18) for when in reversed(at)]


async def test_probe_a_display_that_never_restarted_in_30_days_reads_no_start(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/HOSTING.md: "A start is a report whose uptime is below the one before it." A display
    up for 40 days shows a start 29 days ago, carrying its old restart's reason (here a panic)."""
    device = await claimed(client, db)
    now = datetime.now(UTC)
    day = 86400
    await report(db, device, now - timedelta(days=31), uptime=9 * day, reason="panic")
    await report(db, device, now - timedelta(days=29), uptime=11 * day, reason="panic")
    await report(db, device, now - timedelta(hours=1), uptime=40 * day, reason="panic")
    assert await starts(db, device) == []
