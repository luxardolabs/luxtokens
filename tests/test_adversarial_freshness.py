"""Adversarial probes of LUXTOKENS-95 (b9a107b..HEAD): the seen write on every keyed call, and
the config_version every usage answer carries. Each test states what the change promises; a
failing one is a confirmed break."""

import json
import logging
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device, DevicePlaylist
from app.models.enum_model import DeviceStatus, TimeFormat
from app.schemas.device_schema import DeviceIdentity
from app.services.core import usage_core_service as core
from app.services.core.device_core_service import DeviceCoreService, theme_packs
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader, claimed_device_key

USAGE = "/api/v1/usage"
API = "/api/v1/devices"
MAC = "70:B8:F6:0D:7E:57"  # claimed_device_key's display
OTHER_MAC = "70:B8:F6:0D:7E:58"
OLD = "2026.12.4+aaaaaaa"
NEW = "2026.12.5+bbbbbbb"
OTA = b"\xe9" + bytes(range(256)) * 64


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


@pytest.fixture
def firmware_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(settings, "firmware_dir", str(tmp_path))
    return tmp_path


def build(root: Path, version: str, *, mtime: float = 1_800_000_000) -> None:
    d = root / "d1001" / version
    d.mkdir(parents=True)
    (d / "firmware.ota.bin").write_bytes(OTA)
    (d / "version.txt").write_text(version + "\n")
    os.utime(d / "version.txt", (mtime, mtime))


async def display(db: AsyncSession, mac: str = MAC) -> Device:
    found = await db.scalar(
        select(Device)
        .where(Device.mac_address == mac)
        .execution_options(populate_existing=True)
    )
    assert found is not None
    return found


async def config_version(
    client: httpx.AsyncClient,
    db: AsyncSession,
    *,
    running: str | None = None,
    mac: str = MAC,
    headers: dict[str, str] | None = None,
) -> str:
    device = await display(db, mac)
    params = {"firmware_version": running} if running else {}
    answer = await client.get(
        f"{API}/{device.id}/config", params=params, headers=headers
    )
    assert answer.status_code == 200, answer.text
    version: str = answer.json()["data"]["config_version"]
    return version


async def carried(
    client: httpx.AsyncClient,
    path: str = "overview",
    headers: dict[str, str] | None = None,
) -> str:
    answer = await client.get(f"{USAGE}/{path}", headers=headers)
    assert answer.status_code == 200, answer.text
    version: str = answer.json()["data"]["config_version"]
    return version


async def with_playlist(db: AsyncSession, name: str = "desk") -> DevicePlaylist:
    playlist = DevicePlaylist(
        name=name,
        pages=["overview", "sessions", "hosts", "spark"],
        page_seconds={"sessions": 30, "overview": 60, "hosts": 120},
        page_show_seconds={"hosts": 20, "overview": 15, "today": 40},
        rotate_seconds=25,
        show_countdown=True,
    )
    db.add(playlist)
    await db.flush()
    device = await display(db)
    device.playlist_id = playlist.id
    await db.flush()
    return playlist


# --- control -----------------------------------------------------------------------------------


async def test_control_a_usage_read_carries_the_config_s_version(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    version = await config_version(client, db)
    assert len(version) == 16
    assert await carried(client) == version


# --- 1: security --------------------------------------------------------------------------------


async def test_a_pending_key_is_refused_and_marks_nothing(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await display(db)
    long_ago = datetime.now(UTC) - timedelta(minutes=10)
    device.last_seen_at = long_ago
    await db.flush()
    limiter.reset()
    again = await client.post(
        f"{API}/register",
        json={
            "mac_address": MAC,
            "hardware_model": "d1001",
            "firmware_version": "test",
        },
    )
    assert again.status_code == 201, again.text
    pending = {"Authorization": f"Bearer {again.json()['data']['api_key']}"}
    refused = await client.get(f"{USAGE}/overview", headers=pending)
    assert refused.status_code == 403
    assert "config_version" not in refused.text
    assert (await display(db)).last_seen_at == long_ago


async def test_a_disabled_display_s_read_is_refused_without_a_version(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await display(db)
    device.status = DeviceStatus.DISABLED
    await db.flush()
    refused = await client.get(f"{USAGE}/overview")
    assert refused.status_code == 403
    assert set(refused.json()) == {"error", "message", "errors", "request_id"}


async def test_two_displays_each_read_their_own_version(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    limiter.reset()
    other = await client.post(
        f"{API}/register",
        json={
            "mac_address": OTHER_MAC,
            "hardware_model": "d1001",
            "firmware_version": "test",
        },
    )
    assert other.status_code == 201, other.text
    data = other.json()["data"]
    assert await DeviceCoreService(db).claim(data["claim_code"], None) is not None
    await db.flush()
    b = {"Authorization": f"Bearer {data['api_key']}"}

    a_version = await carried(client)
    b_version = await carried(client, headers=b)
    assert a_version != b_version
    assert b_version == await config_version(client, db, mac=OTHER_MAC, headers=b)

    device = await display(db)
    device.brightness_day = 33 if device.brightness_day != 33 else 34
    await db.flush()
    assert await carried(client) != a_version
    assert await carried(client, headers=b) == b_version


# --- 2: data integrity: the version stable for unchanged settings --------------------------------


async def test_the_version_is_stable_with_a_playlist(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await with_playlist(db)
    version = await config_version(client, db)
    for path in ("overview", "sessions", "requests", "breakdown", "hosts", "today"):
        assert await carried(client, path) == version, path
    assert await config_version(client, db) == version


async def test_the_version_is_stable_with_a_firmware_offer(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW)
    device = await display(db)
    device.auto_update = True
    await db.flush()
    answer_version = await config_version(client, db, running=OLD)
    assert await carried(client) == answer_version
    assert await carried(client, "sessions") == answer_version


async def test_the_version_is_stable_on_the_offered_build(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW)
    device = await display(db)
    device.auto_update = True
    await db.flush()
    answer_version = await config_version(client, db, running=NEW)
    assert await carried(client) == answer_version


async def test_the_version_is_stable_for_a_pack_the_stylesheet_no_longer_has(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await display(db)
    device.theme_pack = "a-pack-long-gone"
    await db.flush()
    version = await config_version(client, db)
    assert await carried(client) == version


# --- 2: data integrity: the version changes with every setting the display reads ----------------


async def test_every_playlist_setting_changes_the_version(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    playlist = await with_playlist(db)
    seen = {await carried(client)}

    async def changed(label: str) -> None:
        await db.flush()
        version = await carried(client)
        assert version not in seen, label
        assert version == await config_version(client, db), label
        seen.add(version)

    playlist.pages = ["sessions", "overview", "hosts", "spark"]
    await changed("page order")
    playlist.page_show_seconds = {"hosts": 21, "overview": 15}
    await changed("a show time")
    playlist.page_seconds = {"sessions": 31, "overview": 60, "hosts": 120}
    await changed("a cadence")
    playlist.rotate_seconds = 26
    await changed("rotate_seconds")
    playlist.show_countdown = False
    await changed("show_countdown")
    device = await display(db)
    device.playlist_id = None
    await changed("playlist removed")


async def test_every_device_setting_changes_the_version(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    device = await display(db)
    device.firmware_version = OLD
    device.auto_update = False
    await db.flush()
    seen = {await carried(client)}

    async def changed(label: str) -> None:
        await db.flush()
        version = await carried(client)
        assert version not in seen, label
        seen.add(version)

    device = await display(db)
    device.brightness_day = 41
    await changed("brightness day")
    device.brightness_night = 3
    await changed("brightness night")
    device.night_start_hour = 21
    await changed("night start")
    device.night_end_hour = 6
    await changed("night end")
    device.theme_pack = next(p for p in theme_packs() if p != device.theme_pack)
    await changed("theme pack")
    device.time_format = (
        TimeFormat.TWENTY_FOUR
        if device.time_format is TimeFormat.TWELVE
        else TimeFormat.TWELVE
    )
    await changed("time format")
    device.name = "renamed desk"
    await changed("name")
    # A build offered is no part of the version: it reaches the display at its next config
    # call, and a usage read never reads the firmware folder.
    unchanged = await carried(client)
    build(firmware_dir, NEW)
    device.auto_update = True
    await db.flush()
    assert await carried(client) == unchanged, "auto update on, a build offered"
    build(firmware_dir, "2026.12.6+ccccccc", mtime=1_900_000_000)
    assert await carried(client) == unchanged, "a newer build offered"


# --- 2: the seen write --------------------------------------------------------------------------


async def test_one_key_check_per_usage_read(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0
    real = DeviceCoreService.authenticate_reader

    async def counted(self: DeviceCoreService, key: str) -> DeviceIdentity:
        nonlocal calls
        calls += 1
        return await real(self, key)

    monkeypatch.setattr(DeviceCoreService, "authenticate_reader", counted)
    await carried(client)
    assert calls == 1


async def test_usage_reads_log_no_firmware_folder_warnings(
    client: httpx.AsyncClient,
    db: AsyncSession,
    firmware_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A half-copied build (no version.txt yet) is logged by the config call that scans the
    folder; since this change a usage read (every 10 to 60 s per display) scans it too."""
    build(firmware_dir, NEW)
    (firmware_dir / "d1001" / "2026.12.6+ccccccc").mkdir()
    device = await display(db)
    device.auto_update = True
    device.firmware_version = OLD
    await db.flush()
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        for path in ("overview", "sessions", "requests", "breakdown", "hosts", "today"):
            await carried(client, path)
    skipped = [r for r in caplog.records if "firmware build skipped" in r.getMessage()]
    assert skipped == []


# --- 3: the real stack's contract ---------------------------------------------------------------


def test_the_committed_openapi_is_what_the_code_generates() -> None:
    committed = json.loads(Path("openapi.json").read_text())
    assert committed == json.loads(json.dumps(app.openapi()))


async def test_with_no_board_the_read_is_still_the_documented_503(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, db: AsyncSession
) -> None:
    reader.error = ConnectionError("InfluxDB is down")
    monkeypatch.setattr(core, "utc_now", lambda: datetime(2026, 11, 20, 22, tzinfo=UTC))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        key = await claimed_device_key(c, db)
        answer = await c.get(
            f"{USAGE}/overview", headers={"Authorization": f"Bearer {key}"}
        )
    await core.usage_core_service.close()
    assert answer.status_code == 503
    assert answer.headers["Retry-After"] == "30"
    assert set(answer.json()) == {"error", "message", "errors", "request_id"}
    assert answer.json()["error"] == "SERVICE_UNAVAILABLE"
