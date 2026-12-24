"""Adversarial: one display's page_frames cannot break the timings read of every display, and the
read's standalone entry point (`python -m app.scripts.device_frames`) runs without app.main."""

import json
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.schemas.device_schema import MAX_SCREEN
from app.services.core.device_core_service import DeviceCoreService
from tests.test_device_hostile_input import claimed, post_telemetry
from tests.test_device_page_frames import FW, frames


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


async def test_the_highest_screen_number_is_stored_and_read(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client, device, {"firmware_version": FW, "page_frames": [frames(MAX_SCREEN)]}
    )
    assert answer.status_code == 200, answer.text
    [found] = await DeviceCoreService(db).page_frames(None, None)
    assert [s.screen for s in found.screens] == [MAX_SCREEN]


@pytest.mark.parametrize("screen", [MAX_SCREEN + 1, 2**31, 2**63 - 1])
async def test_one_display_s_big_screen_number_breaks_no_display_s_read(
    client: httpx.AsyncClient, db: AsyncSession, screen: int
) -> None:
    healthy = await claimed(client, db)
    hostile = await claimed(client, db, mac="AA:BB:CC:DD:EE:02")
    ok = await post_telemetry(
        client, healthy, {"firmware_version": FW, "page_frames": [frames(20)]}
    )
    assert ok.status_code == 200, ok.text
    bad = await post_telemetry(
        client,
        hostile,
        {"firmware_version": FW, "page_frames": [frames(screen), frames(21)]},
    )
    assert bad.status_code == 200, bad.text
    found = {f.id: f for f in await DeviceCoreService(db).page_frames(None, None)}
    assert [s.screen for s in found[uuid.UUID(healthy["device_id"])].screens] == [20]
    assert [s.screen for s in found[uuid.UUID(hostile["device_id"])].screens] == [21]


def test_the_script_runs_as_its_own_process() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "app.scripts.device_frames"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    assert isinstance(json.loads(done.stdout), list), done.stdout[-2000:]
