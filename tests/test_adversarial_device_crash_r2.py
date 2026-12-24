"""A display's starts, as `make device-crashes` reads them: a boot is a report's time less its
uptime, and a start is a boot more than BOOT_JITTER after the latest before it. Each case is a
display's real timing: an off-schedule report, a late one, a panic right after booting, and an
uptime no real display has."""

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.services.core.device_core_service import (
    CRASHES_SINCE,
    DeviceCoreService,
    boot_starts,
)
from tests.test_device_crash import FW, acked, report
from tests.test_device_hostile_input import claimed, post_telemetry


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


# --- a report's uptime is the display's as it builds the report (docs/API.md): the firmware
# reads its timer, not ESPHome's 60 s uptime sensor, whose stale state would move the boot by up
# to a minute. A report is sent at 20 s after boot, then every 300 s plus a 7 s cycle. ---


def _one_boot() -> tuple[list[tuple[datetime, int, str | None, str | None]], datetime]:
    """One boot, a day ago, reporting first at 20 s and then every 307 s, for 6 hours."""
    now = datetime.now(UTC)
    since = now - CRASHES_SINCE
    boot = now - timedelta(days=1)
    reports: list[tuple[datetime, int, str | None, str | None]] = []
    elapsed = 20
    while elapsed < 6 * 3600:
        reports.append((boot + timedelta(seconds=elapsed), elapsed, "panic", FW))
        elapsed += 307
    return reports, since


def test_control_one_boot_with_an_exact_uptime_is_one_start() -> None:
    reports, since = _one_boot()
    assert len(boot_starts(reports, since)) == 1


def test_a_settings_change_soon_after_boot_is_no_start() -> None:
    """A report run off schedule (the owner saves the display's settings at 105 s) carries the
    uptime of that moment: the same boot, no second start."""
    now = datetime.now(UTC)
    boot = now - timedelta(hours=1)
    reports = [
        (boot + timedelta(seconds=20), 20, "panic", FW),
        (boot + timedelta(seconds=110), 110, "panic", FW),
        (boot + timedelta(seconds=417), 417, "panic", FW),
    ]
    found = boot_starts(reports, now - CRASHES_SINCE)
    assert len(found) == 1, [
        (b.reported_at.isoformat(), b.uptime_seconds) for b in found
    ]


def test_a_panic_right_after_the_boot_report_is_a_start() -> None:
    """The display reports at 20 s, panics at once and reports again 20 s into its next boot: a
    second start, however late each report arrives within the network's delay."""
    now = datetime.now(UTC)
    boot = now - timedelta(hours=1)
    reports = [
        (boot + timedelta(seconds=20), 20, "power_on", FW),
        (boot + timedelta(seconds=41), 20, "panic", FW),
    ]
    found = boot_starts(reports, now - CRASHES_SINCE)
    assert [b.reset_reason for b in found] == ["panic", "power_on"]


def test_control_a_report_answered_in_two_seconds_is_no_start() -> None:
    now = datetime.now(UTC)
    boot = now - timedelta(hours=2)
    reports = [
        (boot + timedelta(seconds=20), 20, "power_on", FW),
        (boot + timedelta(seconds=322), 320, "power_on", FW),
    ]
    assert len(boot_starts(reports, now - CRASHES_SINCE)) == 1


def test_a_report_that_reaches_the_server_12s_late_is_no_start() -> None:
    """The server stamps the report when it arrives; the uptime is the device's when it built the
    body. A POST slowed 12 s by a TLS handshake or a weak Wi-Fi link reads the same boot."""
    now = datetime.now(UTC)
    boot = now - timedelta(hours=2)
    reports = [
        (boot + timedelta(seconds=20), 20, "power_on", FW),
        (boot + timedelta(seconds=332), 320, "power_on", FW),
    ]
    assert len(boot_starts(reports, now - CRASHES_SINCE)) == 1


# --- an uptime the intake takes (0 <= uptime <= 2**63 - 1) that timedelta cannot hold ---


async def test_control_an_uptime_past_100_years_is_skipped(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(client, device, {"uptime_seconds": 36501 * 86400})
    assert acked(answer)["crash_stored"] is False
    [found] = await DeviceCoreService(db).crashes(uuid.UUID(device["device_id"]))
    assert found.boots == []


async def test_an_uptime_a_timedelta_cannot_hold_leaves_every_display_s_read(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """One display's key sends uptime_seconds 10**14 (accepted: below COUNTER_MAX), past what a
    timedelta holds: that report is skipped, and every other display still reads."""
    honest = await claimed(client, db)
    now = datetime.now(UTC)
    await report(db, honest, now - timedelta(hours=1), uptime=20, reason="panic")
    hostile = await claimed(client, db, mac="02:00:00:00:00:66")
    answer = await post_telemetry(client, hostile, {"uptime_seconds": 10**14})
    assert answer.status_code == 200
    found = await DeviceCoreService(db).crashes(None)
    mine = [d for d in found if str(d.id) == honest["device_id"]]
    assert len(mine[0].boots) == 1
