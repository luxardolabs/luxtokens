"""Adversarial, round 3: the read's numeric screen cast and DISTINCT ON against stored entries the
intake would not have written (a dirty row)."""

import logging
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.services.core.device_core_service import DeviceCoreService
from tests.test_device_hostile_input import claimed
from tests.test_device_page_frames import FW, frames, report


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


async def test_control_two_displays_read(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    healthy = await claimed(client, db)
    other = await claimed(client, db, mac="AA:BB:CC:DD:EE:02")
    at = datetime.now(UTC) - timedelta(hours=1)
    await report(db, healthy, at, FW, [frames(20)])
    await report(db, other, at, FW, [frames(21)])
    found = {f.id: f for f in await DeviceCoreService(db).page_frames(None, FW)}
    assert [s.screen for s in found[uuid.UUID(healthy["device_id"])].screens] == [20]


@pytest.mark.parametrize("screen", [10**30, 1e300], ids=["int-10e30", "float-1e300"])
async def test_one_display_s_huge_stored_screen_breaks_no_display_s_read(
    client: httpx.AsyncClient, db: AsyncSession, screen: Any
) -> None:
    healthy = await claimed(client, db)
    other = await claimed(client, db, mac="AA:BB:CC:DD:EE:02")
    at = datetime.now(UTC) - timedelta(hours=1)
    await report(db, healthy, at, FW, [frames(20)])
    await report(db, other, at, FW, [{**frames(21), "screen": screen}, frames(22)])
    found = {f.id: f for f in await DeviceCoreService(db).page_frames(None, FW)}
    assert [s.screen for s in found[uuid.UUID(healthy["device_id"])].screens] == [20]


async def test_a_fractional_stored_screen_does_not_hide_a_whole_screen(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    now = datetime.now(UTC)
    await report(db, device, now - timedelta(hours=2), FW, [frames(20)])
    await report(
        db, device, now - timedelta(hours=1), FW, [{**frames(21), "screen": 20.4}]
    )
    [found] = await DeviceCoreService(db).page_frames(None, FW)
    assert [s.screen for s in found.screens] == [20]


async def test_a_skipped_newest_entry_does_not_hide_an_older_valid_one(
    client: httpx.AsyncClient, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    device = await claimed(client, db)
    now = datetime.now(UTC)
    await report(db, device, now - timedelta(hours=2), FW, [frames(20)])
    dirty = {k: v for k, v in frames(20).items() if k != "first_ms"}
    await report(db, device, now - timedelta(hours=1), FW, [dirty])
    [found] = await DeviceCoreService(db).page_frames(None, FW)
    assert [(s.screen, s.reported_at) for s in found.screens] == [
        (20, now - timedelta(hours=2))
    ]


async def test_an_entry_the_schema_refuses_is_skipped_and_logged_without_its_values(
    client: httpx.AsyncClient, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    device = await claimed(client, db)
    other = await claimed(client, db, mac="AA:BB:CC:DD:EE:02")
    at = datetime.now(UTC) - timedelta(hours=1)
    await report(db, device, at, FW, [frames(20, frames="sixty-five")])
    await report(db, other, at, FW, [frames(21)])
    with caplog.at_level(logging.WARNING):
        found = {f.id: f for f in await DeviceCoreService(db).page_frames(None, FW)}
    assert found[uuid.UUID(device["device_id"])].screens == []
    assert [s.screen for s in found[uuid.UUID(other["device_id"])].screens] == [21]
    [skip] = [
        r for r in caplog.records if "page_frames entry skipped" in r.getMessage()
    ]
    assert skip.__dict__["device_id"] == device["device_id"]
    assert "sixty-five" not in skip.getMessage()
