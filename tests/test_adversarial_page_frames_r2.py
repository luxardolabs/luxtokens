"""Adversarial, round 2: what the display's own firmware sends (firmware/d1001/common/d1001/
page_frames.h, PageFrames::json) is stored, and a stored entry the current schema would not accept
breaks no display's timings read."""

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
from tests.test_device_hostile_input import claimed, post_telemetry
from tests.test_device_page_frames import FW, frames, report, stored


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


# firmware/d1001/tests/test_page_frames.cpp: "a first frame alone" and "no page id is null", the
# exact JSON the firmware sends for a screen whose entry window has not closed (or never opens:
# FrameWindow::start opens none when the page queues no motion, span 0).
FIRST_FRAME_ALONE = {"screen": 20, "page": "trends", "first_ms": 150}
NO_PAGE_FIRST_FRAME = {"screen": 13, "page": None, "first_ms": 90}


async def test_control_a_full_entry_from_the_firmware_is_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client, device, {"firmware_version": FW, "page_frames": [frames(20)]}
    )
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames == [frames(20)]


@pytest.mark.parametrize("sent", [FIRST_FRAME_ALONE, NO_PAGE_FIRST_FRAME])
async def test_the_firmware_s_first_frame_alone_is_stored(
    client: httpx.AsyncClient, db: AsyncSession, sent: dict[str, Any]
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client, device, {"firmware_version": FW, "page_frames": [sent, frames(21)]}
    )
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames is not None
    assert sent["screen"] in [e["screen"] for e in row.page_frames], row.page_frames


async def test_control_a_healthy_display_alone_reads(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    healthy = await claimed(client, db)
    await report(db, healthy, datetime.now(UTC) - timedelta(hours=1), FW, [frames(20)])
    [found] = await DeviceCoreService(db).page_frames(None, FW)
    assert [s.screen for s in found.screens] == [20]


@pytest.mark.parametrize(
    "dirty",
    [
        # An earlier build's shape: a field this build requires is missing.
        {k: v for k, v in frames(12).items() if k != "drawing_ms"},
        # A count stored as a float (a hand edit, or a firmware that prints doubles).
        frames(12, frames=65.0),
        # A screen number stored as a string the read casts to integer.
        {**frames(12), "screen": "12a"},
        # A non-object element.
        12,
    ],
    ids=["missing-field", "float-count", "string-screen", "scalar-element"],
)
async def test_one_display_s_dirty_stored_entry_breaks_no_display_s_read(
    client: httpx.AsyncClient, db: AsyncSession, dirty: Any
) -> None:
    healthy = await claimed(client, db)
    other = await claimed(client, db, mac="AA:BB:CC:DD:EE:02")
    at = datetime.now(UTC) - timedelta(hours=1)
    await report(db, healthy, at, FW, [frames(20)])
    entries: list[Any] = [dirty, frames(21)]
    await report(db, other, at, FW, entries)
    found = {f.id: f for f in await DeviceCoreService(db).page_frames(None, FW)}
    assert [s.screen for s in found[uuid.UUID(healthy["device_id"])].screens] == [20]
