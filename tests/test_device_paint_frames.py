"""What a screen's paints cost and how evenly its motion runs (docs/API.md, "page_frames"; ADR-003's
budget): an entry may carry the paint of its latest show, the longest any paint held the display's
loop, and the longest gap between two frames (`paint_ms`, `paint_longest_ms`, `gap_ms`), stored as
sent, null from a display that sends none, and printed by `make device-frames`. A field this server
does not know is left out, never the entry: a display may update before its server."""

import io
import json
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.scripts import device_frames
from tests.test_device_hostile_input import claimed, post_telemetry
from tests.test_device_page_frames import FW, frames, stored

PAINT = {"paint_ms": 62, "paint_longest_ms": 105, "gap_ms": 190}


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


async def test_a_screen_s_paint_times_are_stored_and_printed(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client,
        device,
        {"firmware_version": FW, "page_frames": [frames(19, **PAINT)]},
    )
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames == [frames(19, **PAINT)]
    out = io.StringIO()
    args = device_frames.parse_args(["--device", device["device_id"], "--firmware", FW])
    assert await device_frames.run(args, out) == 0
    [printed] = json.loads(out.getvalue())
    [screen] = printed["screens"]
    assert {k: screen[k] for k in PAINT} == PAINT


async def test_a_display_that_sends_no_paint_times_is_stored_with_null_ones(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    older = {k: v for k, v in frames(19).items() if k not in PAINT}
    answer = await post_telemetry(
        client, device, {"firmware_version": FW, "page_frames": [older]}
    )
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames == [older | dict.fromkeys(PAINT)]


async def test_a_field_this_server_does_not_know_is_left_out_of_its_entry(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client,
        device,
        {"firmware_version": FW, "page_frames": [frames(19, later_ms=7), frames(20)]},
    )
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames == [frames(19), frames(20)]


@pytest.mark.parametrize("field", sorted(PAINT))
@pytest.mark.parametrize("bad", [-1, 1.5, "62", 2**63])
async def test_a_bad_paint_time_drops_its_entry_not_the_report(
    client: httpx.AsyncClient, db: AsyncSession, field: str, bad: object
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client,
        device,
        {
            "firmware_version": FW,
            "page_frames": [frames(19, **(PAINT | {field: bad})), frames(20)],
        },
    )
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames is not None
    assert [e["screen"] for e in row.page_frames] == [20]
