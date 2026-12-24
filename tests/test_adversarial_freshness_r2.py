"""Adversarial probes of LUXTOKENS-95, round 2: where the seen write lands (and is rolled back),
the identity map between a key check and /config, and the locks the reader's lookup takes.
Each test states what the change or docs/API.md promises; a failing one is a confirmed break."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.models.device_model import Device, DevicePlaylist
from app.services.core import usage_core_service as core
from app.services.core.device_core_service import DeviceCoreService
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader, claimed_device_key

USAGE = "/api/v1/usage"
API = "/api/v1/devices"
MAC = "70:B8:F6:0D:7E:57"
LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
async def client(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, db: AsyncSession
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr(core, "utc_now", lambda: NOW)
    seed(reader)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        yield c
    await core.usage_core_service.close()


async def display(db: AsyncSession, mac: str = MAC) -> Device:
    found = await db.scalar(
        select(Device)
        .where(Device.mac_address == mac)
        .execution_options(populate_existing=True)
    )
    assert found is not None
    return found


async def long_unseen(db: AsyncSession, mac: str = MAC) -> Device:
    device = await display(db, mac)
    device.last_seen_at = LONG_AGO
    await db.flush()
    return device


async def seen_at(db: AsyncSession, mac: str = MAC) -> datetime | None:
    return (await display(db, mac)).last_seen_at


async def with_playlist(db: AsyncSession, name: str) -> DevicePlaylist:
    playlist = DevicePlaylist(
        name=name,
        pages=["overview", "sessions"],
        page_seconds={"overview": 60},
        page_show_seconds={},
        rotate_seconds=25,
        show_countdown=True,
    )
    db.add(playlist)
    await db.flush()
    device = await display(db)
    device.playlist_id = playlist.id
    await db.flush()
    return playlist


# --- controls ----------------------------------------------------------------------------------


async def test_control_a_usage_read_refused_on_its_query_still_counts_as_seen(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await long_unseen(db)
    answer = await client.get(f"{USAGE}/requests", params={"limit": 0})
    assert answer.status_code == 422
    assert await seen_at(db) != LONG_AGO


async def test_control_a_good_telemetry_counts_as_seen(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await long_unseen(db)
    answer = await client.post(f"{API}/{device.id}/telemetry", json={"wifi_rssi": -50})
    assert answer.status_code in (200, 204), answer.text
    assert await seen_at(db) != LONG_AGO


# --- 1. docs/API.md: "Every call a device makes with its own key counts as it heard from" --------


async def test_a_refused_device_call_records_no_seen_time(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/API.md, "Usage reads": a device call counts as seen when it is answered with
    success; a refused one (4xx) records nothing, its request's writes rolled back. A usage
    read refused on its query still counts (the control above)."""
    device = await long_unseen(db)
    refused = {
        "telemetry, its body refused": await client.post(
            f"{API}/{device.id}/telemetry", json={"firmware_version": "x" * 51}
        ),
        "a claimed display asking for a code": await client.post(
            f"{API}/{device.id}/refresh-claim-code"
        ),
        "a firmware download of no build": await client.get(
            f"{API}/{device.id}/firmware/2026.12.9+ccccccc"
        ),
    }
    for label, answer in refused.items():
        assert 400 <= answer.status_code < 500, (label, answer.text)
    assert await seen_at(db) == LONG_AGO


# --- 2. the identity map between the key check and /config -------------------------------------


async def test_config_reads_the_playlist_committed_since_the_key_check(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """/config's key check loads the device and (selectin) its playlist; config() then reads
    the row again FOR UPDATE with populate_existing. A playlist change committed between the
    two (here: a raw UPDATE on the same connection) must be what config answers, and its
    version the one the next usage read carries."""
    playlist = await with_playlist(db, "r2")
    key = client.headers["Authorization"].removeprefix("Bearer ")
    service = DeviceCoreService(db)
    identity = await service.authenticate(key)
    await db.execute(
        text("UPDATE device_playlist SET rotate_seconds = 99 WHERE id = :id"),
        {"id": playlist.id},
    )
    answered = await service.config(identity, None, "http://localhost")
    fresh = await DeviceCoreService(db).authenticate_reader(key)
    assert answered.rotate_seconds == 99
    assert answered.config_version == fresh.config_version


# --- 2. locks the reader's lookup takes ----------------------------------------------------------


async def test_the_reader_s_lookup_locks_no_playlist_row(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """update_settings takes the playlist FOR SHARE, then the device FOR UPDATE; the reader
    takes the device FOR UPDATE, then loads its playlist. A playlist load FOR UPDATE would
    lock in the other order: a deadlock between a usage read and an admin save."""
    await with_playlist(db, "r2-lock")
    statements: list[str] = []

    def record(*args: object) -> None:
        statements.append(str(args[2]))

    engine = db.sync_session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        answer = await client.get(f"{USAGE}/overview")
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert answer.status_code == 200, answer.text
    playlist_reads = [s for s in statements if "FROM device_playlist" in s]
    assert playlist_reads, statements
    assert not [s for s in playlist_reads if "FOR UPDATE" in s], playlist_reads


# --- 1. an unclaimed display's own key on a usage read --------------------------------------------


async def test_an_unclaimed_display_s_usage_read_is_refused_and_learns_no_version(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """Refused 403 with no config_version; its seen time is kept (docs: any call with its own
    key keeps an unclaimed display from removal)."""
    other = "70:B8:F6:0D:7E:99"
    answer = await client.post(
        f"{API}/register",
        json={"mac_address": other, "hardware_model": "d1001", "firmware_version": "t"},
    )
    assert answer.status_code == 201, answer.text
    key = answer.json()["data"]["api_key"]
    await long_unseen(db, other)
    refused = await client.get(
        f"{USAGE}/overview", headers={"Authorization": f"Bearer {key}"}
    )
    assert refused.status_code == 403
    assert "config_version" not in refused.text
    seen = await seen_at(db, other)
    assert seen is not None
    assert seen > LONG_AGO + timedelta(days=1)


# --- 4. docs/API.md: "(`last_seen_at`, written at most once a minute)" ---------------------------


async def test_a_config_call_records_its_own_time(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/API.md: a device call records the time with what it writes itself, every call (the
    once-a-minute limit is the usage reads'): two config calls a moment apart, two times."""
    device = await display(db)
    first = await client.get(f"{API}/{device.id}/config")
    assert first.status_code == 200, first.text
    once = await seen_at(db)
    second = await client.get(f"{API}/{device.id}/config")
    assert second.status_code == 200, second.text
    again = await seen_at(db)
    assert once is not None and again is not None and again > once
