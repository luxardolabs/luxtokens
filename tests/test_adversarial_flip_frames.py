"""Adversarial: the flip clock's four counters (flip_ms, flip_frames, flip_longest_ms,
flip_drawing_ms) from a hostile display, from rows stored before them, and from rows written by
hand; and the committed openapi.json against app.openapi()."""

import io
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.scripts import device_frames
from app.services.core.device_core_service import DeviceCoreService
from tests.test_device_hostile_input import API, bearer, claimed, post_telemetry
from tests.test_device_page_frames import FW, frames, report, stored

FLIP_KEYS = ("flip_ms", "flip_frames", "flip_longest_ms", "flip_drawing_ms")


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


def legacy(screen: int) -> dict[str, Any]:
    """An entry as stored before the flip counters existed: no flip keys at all."""
    return {k: v for k, v in frames(screen).items() if k not in FLIP_KEYS}


async def test_control_a_flip_is_stored_and_read(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    sent = frames(
        25, "clock", flip_ms=640, flip_frames=24, flip_longest_ms=31, flip_drawing_ms=1
    )
    answer = await post_telemetry(
        client, device, {"firmware_version": FW, "page_frames": [sent]}
    )
    assert answer.status_code == 200, answer.text
    [found] = await DeviceCoreService(db).page_frames(
        uuid.UUID(device["device_id"]), FW
    )
    [screen] = found.screens
    assert screen.flip_ms == 640 and screen.flip_drawing_ms == 1


# Raw JSON text, so NaN, Infinity, 1e3 and 64-bit overflow reach the parser as a device sends them.
HOSTILE = [
    "-1",
    "1.5",
    "640.0",
    "1e3",
    '"640"',
    "true",
    "false",
    str(2**63),
    "1" + "0" * 40,
    '{"$gt": 0}',
    "[640]",
    "NaN",
    "Infinity",
]


@pytest.mark.parametrize("field", FLIP_KEYS)
@pytest.mark.parametrize("raw", HOSTILE)
async def test_a_hostile_flip_value_is_never_stored_and_breaks_no_read(
    client: httpx.AsyncClient, db: AsyncSession, field: str, raw: str
) -> None:
    hostile = await claimed(client, db)
    healthy = await claimed(client, db, mac="AA:BB:CC:DD:EE:02")
    marker = 987654321
    bad = json.dumps(frames(25, "clock", **{field: marker})).replace(str(marker), raw)
    good = json.dumps(frames(21))
    content = f'{{"firmware_version": "{FW}", "page_frames": [{bad}, {good}]}}'
    answer = await client.post(
        f"{API}/{hostile['device_id']}/telemetry",
        content=content,
        headers={**bearer(hostile["api_key"]), "Content-Type": "application/json"},
    )
    # A bad entry is dropped, never the report (docs/API.md): the report is stored.
    assert answer.status_code == 200, answer.text
    ok = await post_telemetry(
        client, healthy, {"firmware_version": FW, "page_frames": [frames(20)]}
    )
    assert ok.status_code == 200
    rows = await stored(db, hostile)
    for row in rows:
        for entry in row.page_frames or []:
            assert entry["screen"] != 25, entry
    found = {f.id: f for f in await DeviceCoreService(db).page_frames(None, FW)}
    assert [s.screen for s in found[uuid.UUID(healthy["device_id"])].screens] == [20]
    assert rows
    assert [s.screen for s in found[uuid.UUID(hostile["device_id"])].screens] == [21]


async def test_a_legacy_row_without_flip_keys_reads_and_prints(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    await report(db, device, datetime.now(UTC) - timedelta(hours=1), FW, [legacy(20)])
    [found] = await DeviceCoreService(db).page_frames(
        uuid.UUID(device["device_id"]), FW
    )
    [screen] = found.screens
    assert all(getattr(screen, k) is None for k in FLIP_KEYS)
    out = io.StringIO()
    args = device_frames.parse_args(["--device", device["device_id"], "--firmware", FW])
    assert await device_frames.run(args, out) == 0
    [printed] = json.loads(out.getvalue())
    [entry] = printed["screens"]
    assert entry["first_ms"] == 150
    assert all(entry[k] is None for k in FLIP_KEYS)


@pytest.mark.parametrize("value", [-1, 1.5, "640", True, {"x": 1}, 2**63], ids=repr)
async def test_a_hand_written_bad_flip_is_skipped_and_the_rest_read(
    client: httpx.AsyncClient, db: AsyncSession, value: Any
) -> None:
    device = await claimed(client, db)
    other = await claimed(client, db, mac="AA:BB:CC:DD:EE:02")
    at = datetime.now(UTC) - timedelta(hours=1)
    await report(
        db, device, at, FW, [frames(25, "clock", flip_ms=value), frames(21), legacy(22)]
    )
    await report(db, other, at, FW, [frames(20)])
    found = {f.id: f for f in await DeviceCoreService(db).page_frames(None, FW)}
    assert [s.screen for s in found[uuid.UUID(device["device_id"])].screens] == [21, 22]
    assert [s.screen for s in found[uuid.UUID(other["device_id"])].screens] == [20]
    out = io.StringIO()
    assert (
        await device_frames.run(device_frames.parse_args(["--firmware", FW]), out) == 0
    )


def test_the_committed_openapi_is_the_code_s() -> None:
    committed = json.loads(Path("openapi.json").read_text(encoding="utf-8"))
    generated = json.loads(json.dumps(app.openapi(), sort_keys=True))
    assert committed == generated
    schema = committed["components"]["schemas"]["PageFrames"]["properties"]
    for k in FLIP_KEYS:
        assert k in schema, k
