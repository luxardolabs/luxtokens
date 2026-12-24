"""The flip clock's frame timings (docs/API.md, "page_frames"; ADR-003's budget): a screen's entry
may carry the latest flip's window, frames drawn, longest frame and time spent drawing
(`flip_ms`, `flip_frames`, `flip_longest_ms`, `flip_drawing_ms`), stored as sent, null when the
display sent none, and printed by `make device-frames`."""

import io
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.scripts import device_frames
from tests.test_device_hostile_input import claimed, post_telemetry
from tests.test_device_page_frames import FW, frames, stored

FLIP = {
    "flip_ms": 640,
    "flip_frames": 24,
    "flip_longest_ms": 31,
    "flip_drawing_ms": 402,
}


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


def clock(**extra: Any) -> dict[str, Any]:
    return frames(25, "clock", **extra)


async def test_a_flip_s_timings_are_stored_and_printed(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client, device, {"firmware_version": FW, "page_frames": [clock(**FLIP)]}
    )
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames == [clock(**FLIP)]
    out = io.StringIO()
    args = device_frames.parse_args(["--device", device["device_id"], "--firmware", FW])
    assert await device_frames.run(args, out) == 0
    [printed] = json.loads(out.getvalue())
    [screen] = printed["screens"]
    assert {k: screen[k] for k in FLIP} == FLIP


async def test_a_screen_without_a_flip_stores_its_timings_as_null(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client, device, {"firmware_version": FW, "page_frames": [clock()]}
    )
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames is not None
    [entry] = row.page_frames
    assert {k: entry[k] for k in FLIP} == dict.fromkeys(FLIP)


@pytest.mark.parametrize("field", sorted(FLIP))
@pytest.mark.parametrize("bad", [-1, 1.5, "640", 2**63])
async def test_a_bad_flip_timing_drops_its_entry_not_the_report(
    client: httpx.AsyncClient, db: AsyncSession, field: str, bad: object
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client,
        device,
        {
            "firmware_version": FW,
            "page_frames": [clock(**(FLIP | {field: bad})), frames(20)],
        },
    )
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames is not None
    assert [e["screen"] for e in row.page_frames] == [20]
