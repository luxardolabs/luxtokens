"""A display's frame timings (docs/API.md, "page_frames"): telemetry stores each screen's latest
timings as the display sends them, a bad entry dropped and never the report, and
`make device-frames` (app/scripts/device_frames.py) reads the newest per screen for a firmware
version."""

import io
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import DeviceTelemetry
from app.schemas.device_schema import MAX_PAGE_FRAMES
from app.scripts import device_frames
from app.services.core.device_core_service import DeviceCoreService
from tests.test_device_hostile_input import claimed, post_telemetry

FW = "2026.12.14+68e9689"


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


def frames(screen: int, page: object = "trends", **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "screen": screen,
        "page": page,
        "first_ms": 150,
        "entry_ms": 2800,
        "frames": 65,
        "longest_ms": 171,
        "drawing_ms": 2553,
        # From a display that sends no paint times (tests/test_device_paint_frames.py).
        "gap_ms": None,
        "paint_ms": None,
        "paint_longest_ms": None,
        # No flip has run (the flip clock's timings, tests/test_device_flip_frames.py).
        "flip_ms": None,
        "flip_frames": None,
        "flip_longest_ms": None,
        "flip_drawing_ms": None,
    }
    entry.update(extra)
    return entry


async def stored(db: AsyncSession, device: dict[str, str]) -> list[DeviceTelemetry]:
    rows = await db.scalars(
        select(DeviceTelemetry)
        .where(DeviceTelemetry.device_id == uuid.UUID(device["device_id"]))
        .order_by(DeviceTelemetry.id)
    )
    return list(rows)


async def test_a_report_s_page_frames_are_stored_as_sent(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client, device, {"firmware_version": FW, "page_frames": [frames(20)]}
    )
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames == [frames(20)]


async def test_a_report_without_page_frames_stores_null(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    for report in ({"wifi_rssi": -50}, {"page_frames": None}, {"page_frames": "x"}):
        answer = await post_telemetry(client, device, report)
        assert answer.status_code == 200, answer.text
    assert [r.page_frames for r in await stored(db, device)] == [None, None, None]
    # SQL NULL, not a JSON null: the read takes only arrays apart.
    nulls = await db.scalar(
        select(func.count())
        .select_from(DeviceTelemetry)
        .where(
            DeviceTelemetry.device_id == uuid.UUID(device["device_id"]),
            DeviceTelemetry.page_frames.is_(None),
        )
    )
    assert nulls == 3


@pytest.mark.parametrize(
    "bad",
    [
        frames(13, first_ms=-1),
        frames(13, frames="65"),
        frames(13, longest_ms=1.5),
        frames(13, drawing_ms=True),
        frames(13, entry_ms=2**63),
        {"screen": 13, "page": "hosts"},
        {k: v for k, v in frames(13).items() if k != "screen"},
        "screen 13",
        None,
        [13],
    ],
)
async def test_a_bad_entry_is_dropped_and_the_report_kept(
    client: httpx.AsyncClient, db: AsyncSession, bad: object
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client,
        device,
        {"wifi_rssi": -50, "page_frames": [bad, frames(20)]},
    )
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.wifi_rssi == -50
    assert row.page_frames == [frames(20)]


async def test_an_unknown_page_reads_null_and_an_unknown_field_is_dropped(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    sent = [frames(12, page="radar", fps=23), frames(14, page=None), frames(15, page=7)]
    answer = await post_telemetry(client, device, {"page_frames": sent})
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames == [
        frames(12, page=None),
        frames(14, page=None),
        frames(15, page=None),
    ]


async def test_one_entry_per_screen_the_last_sent_and_at_most_sixteen(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    sent = [frames(s) for s in range(30)] + [frames(29, frames=10)]
    answer = await post_telemetry(client, device, {"page_frames": sent})
    assert answer.status_code == 200, answer.text
    [row] = await stored(db, device)
    assert row.page_frames is not None
    assert len(row.page_frames) == MAX_PAGE_FRAMES
    assert [e["screen"] for e in row.page_frames] == list(range(14, 30))
    assert row.page_frames[-1] == frames(29, frames=10)


async def report(
    db: AsyncSession,
    device: dict[str, str],
    at: datetime,
    firmware: str | None,
    entries: list[dict[str, Any]] | None,
) -> None:
    db.add(
        DeviceTelemetry(
            device_id=uuid.UUID(device["device_id"]),
            time=at,
            firmware_version=firmware,
            firmware_updated=False,
            errors=[],
            page_frames=entries,
        )
    )
    await db.flush()


async def test_the_read_is_the_newest_entry_per_screen_of_one_firmware(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    now = datetime.now(UTC)
    await report(db, device, now - timedelta(days=31), FW, [frames(12, frames=1)])
    await report(db, device, now - timedelta(hours=3), FW, [frames(20, frames=2)])
    await report(
        db,
        device,
        now - timedelta(hours=2),
        FW,
        [frames(20, frames=3), frames(13, frames=4)],
    )
    await report(
        db,
        device,
        now - timedelta(hours=1),
        "2026.12.12+3bbe664",
        [frames(20, frames=5)],
    )
    await report(db, device, now - timedelta(minutes=30), FW, None)
    [found] = await DeviceCoreService(db).page_frames(
        uuid.UUID(device["device_id"]), FW
    )
    assert found.firmware_version == FW
    assert [(s.screen, s.frames) for s in found.screens] == [(13, 4), (20, 3)]
    assert found.screens[0].reported_at == now - timedelta(hours=2)
    [older] = await DeviceCoreService(db).page_frames(
        uuid.UUID(device["device_id"]), "2026.12.12+3bbe664"
    )
    assert [(s.screen, s.frames) for s in older.screens] == [(20, 5)]


async def test_the_read_defaults_to_the_build_the_display_runs(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    old = "2026.12.12+3bbe664"
    for firmware, n in ((old, 1), (FW, 2)):
        answer = await post_telemetry(
            client,
            device,
            {"firmware_version": firmware, "page_frames": [frames(20, frames=n)]},
        )
        assert answer.status_code == 200, answer.text
    [found] = await DeviceCoreService(db).page_frames(None, None)
    assert found.id == uuid.UUID(device["device_id"])
    assert found.firmware_version == FW
    assert [s.frames for s in found.screens] == [2]


async def test_the_script_prints_the_read_as_json(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    answer = await post_telemetry(
        client, device, {"firmware_version": FW, "page_frames": [frames(20)]}
    )
    assert answer.status_code == 200, answer.text
    out = io.StringIO()
    args = device_frames.parse_args(["--device", device["device_id"], "--firmware", FW])
    assert await device_frames.run(args, out) == 0
    [printed] = json.loads(out.getvalue())
    assert printed["id"] == device["device_id"]
    assert printed["firmware_version"] == FW
    [screen] = printed["screens"]
    assert {k: v for k, v in screen.items() if k != "reported_at"} == frames(20)


async def test_the_script_names_an_unknown_display(
    db: AsyncSession, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = uuid.uuid4()
    args = device_frames.parse_args(["--device", str(missing)])
    assert await device_frames.run(args, io.StringIO()) == 1
    assert str(missing) in capsys.readouterr().err
