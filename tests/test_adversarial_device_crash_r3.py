"""Round 3: a crash loop whose boots are closer together than BOOT_JITTER, and odd uptimes."""

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.services.core.device_core_service import CRASHES_SINCE, boot_starts
from tests.test_device_crash import FW, stored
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


def _loop(
    first_report: int, crash_after: int, boots: int
) -> list[tuple[datetime, int, str | None, str | None]]:
    """A display that reports `first_report` s into each boot, panics `crash_after` s later (the
    first usage page's render) and is booted again 1 s after the panic, `boots` times."""
    now = datetime.now(UTC)
    boot = now - timedelta(hours=1)
    reports: list[tuple[datetime, int, str | None, str | None]] = []
    for i in range(boots):
        reason = "power_on" if i == 0 else "panic"
        reports.append(
            (
                boot + timedelta(seconds=first_report, milliseconds=300),
                first_report,
                reason,
                FW,
            )
        )
        boot += timedelta(seconds=first_report + crash_after + 1)
    return reports


def test_control_a_crash_loop_with_a_20s_first_report_shows_every_start() -> None:
    reports = _loop(first_report=20, crash_after=2, boots=5)
    assert len(boot_starts(reports, datetime.now(UTC) - CRASHES_SINCE)) == 5


def test_a_crash_loop_with_a_10s_first_report_shows_every_start() -> None:
    """Boot to the first report is WiFi + NTP + a config GET + the telemetry POST; nothing in the
    firmware waits 20 s. A panic 2 s after that report puts the boots 13 s apart: each is a start,
    and every report says panic with an uptime no later than the one before."""
    reports = _loop(first_report=10, crash_after=2, boots=5)
    found = boot_starts(reports, datetime.now(UTC) - CRASHES_SINCE)
    assert len(found) == 5, [(b.reported_at.isoformat(), b.reset_reason) for b in found]


async def test_control_an_integer_uptime_is_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(client, device, {"uptime_seconds": 1})
    assert answer.status_code == 200
    [row] = await stored(db, device)
    assert row.uptime_seconds == 1


async def test_a_boolean_uptime_is_not_stored_as_a_count(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(client, device, {"uptime_seconds": True})
    rows = await stored(db, device)
    assert answer.status_code == 422 or rows[0].uptime_seconds is None, (
        answer.status_code,
        [r.uptime_seconds for r in rows],
    )
    assert uuid.UUID(device["device_id"])
