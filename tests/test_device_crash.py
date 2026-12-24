"""A display's crashes and restarts (docs/API.md, "reset_reason" and "crash"): telemetry stores
why the display last restarted and the crash it carries, answers `crash_stored: true` only when a
crash was stored (the one answer on which the display clears it), keeps a long or odd crash short
instead of refusing it, and `make device-crashes` (app/scripts/device_crashes.py) reads each
display's last crash and recent starts."""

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
from app.schemas.device_schema import MAX_CRASH_LINE, MAX_CRASH_LINES
from app.scripts import device_crashes
from app.services.core.device_core_service import DeviceCoreService
from tests.test_device_hostile_input import (
    claimed,
    post_telemetry,
    register,
)

FW = "2026.12.14+68e9689"
CRASH = {
    "lines": [
        "Last crash: Guru Meditation Error: Core 1 panic'ed (LoadProhibited)",
        "PC: 0x4200a1b2",
        "Backtrace: 0x4200a1b2:0x3fcebc40 0x42008c11:0x3fcebc60",
    ]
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


async def stored(db: AsyncSession, device: dict[str, str]) -> list[DeviceTelemetry]:
    rows = await db.scalars(
        select(DeviceTelemetry)
        .where(DeviceTelemetry.device_id == uuid.UUID(device["device_id"]))
        .order_by(DeviceTelemetry.id)
    )
    return list(rows)


def acked(answer: httpx.Response) -> dict[str, Any]:
    assert answer.status_code == 200, answer.text
    data: dict[str, Any] = answer.json()["data"]
    return data


# --- storing, and the answer the display clears its crash on ---


async def test_a_crash_is_stored_with_its_build_and_answered_crash_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    data = acked(
        await post_telemetry(
            client,
            device,
            {"firmware_version": FW, "reset_reason": "panic", "crash": CRASH},
        )
    )
    assert data == {"status": "ok", "crash_stored": True}
    [row] = await stored(db, device)
    assert row.crash == CRASH
    assert row.reset_reason == "panic"
    assert row.firmware_version == FW


async def test_a_report_without_a_crash_is_not_answered_crash_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    for report in ({"wifi_rssi": -50}, {"crash": None}, {"reset_reason": "power_on"}):
        assert acked(await post_telemetry(client, device, report)) == {
            "status": "ok",
            "crash_stored": False,
        }
    rows = await stored(db, device)
    assert [r.crash for r in rows] == [None, None, None]
    assert [r.reset_reason for r in rows] == [None, None, "power_on"]
    # SQL NULL, not a JSON null: the read takes only objects apart.
    nulls = await db.scalar(
        select(func.count())
        .select_from(DeviceTelemetry)
        .where(
            DeviceTelemetry.device_id == uuid.UUID(device["device_id"]),
            DeviceTelemetry.crash.is_(None),
        )
    )
    assert nulls == 3


async def test_an_unclaimed_device_s_crash_is_answered_and_not_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The display keeps its crash until it is claimed and a report carrying it is stored."""
    device = await register(client)
    data = acked(await post_telemetry(client, device, {"crash": CRASH}))
    assert data == {"status": "ok", "crash_stored": False}
    assert await stored(db, device) == []


async def test_a_pending_key_s_crash_is_answered_and_not_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """A registration needs only a MAC: a pending key's crash is not the claimed display's."""
    device = await claimed(client, db)
    pending = await register(client)
    assert pending["device_id"] == device["device_id"]
    data = acked(await post_telemetry(client, pending, {"crash": CRASH}))
    assert data == {"status": "ok", "crash_stored": False}
    assert await stored(db, device) == []


# --- a long or odd crash is kept short, never refused ---


async def test_a_long_crash_keeps_its_first_lines_each_cut(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """Within the device body limit (16 KiB): more lines than kept, two of them past the cut."""
    device = await claimed(client, db)
    lines = ["a" * 600, "b" * 300] + [f"{n:03d}" for n in range(2, 100)]
    data = acked(await post_telemetry(client, device, {"crash": {"lines": lines}}))
    assert data["crash_stored"] is True
    [row] = await stored(db, device)
    assert row.crash is not None
    kept = row.crash["lines"]
    assert len(kept) == MAX_CRASH_LINES
    assert kept[:2] == ["a" * MAX_CRASH_LINE, "b" * MAX_CRASH_LINE]
    assert kept[2:] == [f"{n:03d}" for n in range(2, MAX_CRASH_LINES)]


async def test_characters_postgres_cannot_hold_are_removed_not_refused(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    sent = {
        "lines": [
            "PC:\u0000 0x4200a1b2",
            "\u001b[0;31mE (123) panic\u001b[0m",
            "tab\there",
            "lone \ud800 surrogate",
            "line separator",
            7,
            None,
            ["nested"],
            "Backtrace: 0x4200a1b2",
        ]
    }
    # Sent as JSON escapes, as a display's JSON writer sends them: a lone surrogate is not UTF-8.
    answer = await client.post(
        f"/api/v1/devices/{device['device_id']}/telemetry",
        content=json.dumps({"crash": sent}, ensure_ascii=True),
        headers={
            "Authorization": f"Bearer {device['api_key']}",
            "Content-Type": "application/json",
        },
    )
    assert acked(answer)["crash_stored"] is True
    [row] = await stored(db, device)
    assert row.crash == {
        "lines": [
            "PC: 0x4200a1b2",
            "[0;31mE (123) panic[0m",
            "tabhere",
            "lone  surrogate",
            "lineseparator",
            "Backtrace: 0x4200a1b2",
        ]
    }


@pytest.mark.parametrize(
    "bad",
    [
        "Guru Meditation Error",
        ["PC: 0x4200a1b2"],
        {"line": ["PC: 0x4200a1b2"]},
        {"lines": "PC: 0x4200a1b2"},
        {"lines": None},
        7,
    ],
)
async def test_a_crash_that_is_not_an_object_of_lines_is_ignored_and_the_report_kept(
    client: httpx.AsyncClient, db: AsyncSession, bad: object
) -> None:
    device = await claimed(client, db)
    data = acked(await post_telemetry(client, device, {"wifi_rssi": -50, "crash": bad}))
    assert data == {"status": "ok", "crash_stored": False}
    [row] = await stored(db, device)
    assert row.wifi_rssi == -50
    assert row.crash is None


@pytest.mark.parametrize("reason", ["melted", "", "PANIC", 3, None, ["panic"]])
async def test_an_unknown_reset_reason_is_stored_as_null(
    client: httpx.AsyncClient, db: AsyncSession, reason: object
) -> None:
    device = await claimed(client, db)
    acked(
        await post_telemetry(client, device, {"wifi_rssi": -50, "reset_reason": reason})
    )
    [row] = await stored(db, device)
    assert row.reset_reason is None
    assert row.wifi_rssi == -50


# --- the read: the last crash, and each start ---


async def report(
    db: AsyncSession,
    device: dict[str, str],
    at: datetime,
    *,
    uptime: int | None,
    reason: str | None = None,
    crash: dict[str, Any] | None = None,
    firmware: str = FW,
) -> None:
    db.add(
        DeviceTelemetry(
            device_id=uuid.UUID(device["device_id"]),
            time=at,
            firmware_version=firmware,
            firmware_updated=False,
            errors=[],
            uptime_seconds=uptime,
            reset_reason=reason,
            crash=crash,
        )
    )
    await db.flush()


async def test_the_read_is_the_newest_crash_and_each_start_newest_first(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    other = await claimed(client, db, mac="02:00:00:00:00:99")
    now = datetime.now(UTC)
    old_fw = "2026.12.12+3bbe664"
    # Out of range: a crash and a start 31 days ago.
    await report(
        db,
        device,
        now - timedelta(days=31),
        uptime=5,
        reason="panic",
        crash={"lines": ["too old"]},
        firmware=old_fw,
    )
    # A boot, then running; a panic restart that brought its crash; running again.
    await report(db, device, now - timedelta(hours=5), uptime=10, reason="power_on")
    await report(db, device, now - timedelta(hours=4), uptime=3610, reason="power_on")
    await report(
        db,
        device,
        now - timedelta(hours=3),
        uptime=12,
        reason="panic",
        crash={"lines": ["PC: 0x4200a1b2"]},
        firmware=old_fw,
    )
    await report(db, device, now - timedelta(hours=2), uptime=None, reason="panic")
    await report(db, device, now - timedelta(hours=1), uptime=7212, reason="panic")
    # Another display's crash is not this one's.
    await report(
        db,
        other,
        now - timedelta(minutes=5),
        uptime=1,
        reason="brownout",
        crash={"lines": ["other"]},
    )
    [found] = await DeviceCoreService(db).crashes(uuid.UUID(device["device_id"]))
    assert found.last_crash is not None
    assert found.last_crash.lines == ["PC: 0x4200a1b2"]
    assert found.last_crash.firmware_version == old_fw
    assert found.last_crash.reported_at == now - timedelta(hours=3)
    assert [(b.reported_at, b.reset_reason, b.uptime_seconds) for b in found.boots] == [
        (now - timedelta(hours=3), "panic", 12),
        (now - timedelta(hours=5), "power_on", 10),
    ]


async def test_a_display_that_never_crashed_reads_no_crash(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    [found] = await DeviceCoreService(db).crashes(None)
    assert found.id == uuid.UUID(device["device_id"])
    assert found.last_crash is None
    assert found.boots == []


async def test_the_read_skips_a_stored_crash_not_shaped_as_the_intake_stores_one(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """A row written by hand (or by an older server) never fails the read or stands in for a
    real crash."""
    device = await claimed(client, db)
    now = datetime.now(UTC)
    await report(
        db,
        device,
        now - timedelta(hours=2),
        uptime=1,
        crash={"lines": ["PC: 0x4200a1b2", 7, None]},
    )
    await report(
        db, device, now - timedelta(hours=1), uptime=3601, crash={"lines": "x"}
    )
    await report(db, device, now - timedelta(minutes=30), uptime=5401, reason="melted")
    [found] = await DeviceCoreService(db).crashes(uuid.UUID(device["device_id"]))
    assert found.last_crash is not None
    assert found.last_crash.lines == ["PC: 0x4200a1b2"]
    assert [b.reset_reason for b in found.boots] == [None]


async def test_the_script_prints_the_read_as_json(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await claimed(client, db)
    acked(
        await post_telemetry(
            client,
            device,
            {
                "firmware_version": FW,
                "uptime_seconds": 9,
                "reset_reason": "panic",
                "crash": CRASH,
            },
        )
    )
    out = io.StringIO()
    args = device_crashes.parse_args(["--device", device["device_id"]])
    assert await device_crashes.run(args, out) == 0
    [printed] = json.loads(out.getvalue())
    assert printed["id"] == device["device_id"]
    assert printed["last_crash"]["lines"] == CRASH["lines"]
    assert printed["last_crash"]["firmware_version"] == FW
    [boot] = printed["boots"]
    assert (boot["reset_reason"], boot["uptime_seconds"]) == ("panic", 9)


async def test_the_script_names_an_unknown_display(
    db: AsyncSession, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = uuid.uuid4()
    args = device_crashes.parse_args(["--device", str(missing)])
    assert await device_crashes.run(args, io.StringIO()) == 1
    assert str(missing) in capsys.readouterr().err
