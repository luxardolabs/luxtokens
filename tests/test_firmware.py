"""Firmware updates (docs/API.md, "Firmware"): the server offers the newest build in its firmware
folder to each active display with auto-update on that runs another build, on the address the
display called; the display downloads it with its key; a broken build is never offered; the
admin's firmware page shows the builds and each display's standing."""

import hashlib
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device
from app.models.enum_model import HardwareModel
from app.services.core.device_core_service import DeviceCoreService
from app.services.core.firmware_core_service import FirmwareCoreService
from tests.conftest import signed_in_client

API = "/api/v1/devices"
OLD = "2026.12.4+aaaaaaa"
NEW = "2026.12.5+bbbbbbb"
OTA = b"\xe9" + bytes(range(256)) * 64


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def firmware_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(settings, "firmware_dir", str(tmp_path))
    return tmp_path


def build(
    root: Path,
    version: str,
    *,
    ota: bytes = OTA,
    stamp: str | None = None,
    mtime: float = 1_800_000_000,
    factory: bytes | None = None,
) -> Path:
    d = root / "d1001" / version
    d.mkdir(parents=True)
    (d / "firmware.ota.bin").write_bytes(ota)
    if factory is not None:
        (d / "firmware.factory.bin").write_bytes(factory)
    (d / "version.txt").write_text((stamp if stamp is not None else version) + "\n")
    os.utime(d / "version.txt", (mtime, mtime))
    return d


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="https://localhost"
    ) as c:
        yield c


async def display(
    client: httpx.AsyncClient,
    db: AsyncSession,
    *,
    claim: bool = True,
    mac: str = "70:B8:F6:F1:00:01",
) -> tuple[str, dict[str, str]]:
    answer = await client.post(
        f"{API}/register",
        json={"mac_address": mac, "hardware_model": "d1001", "firmware_version": OLD},
    )
    assert answer.status_code == 201, answer.text
    data = answer.json()["data"]
    if claim:
        assert await DeviceCoreService(db).claim(data["claim_code"], "desk")
        await db.flush()
    return data["device_id"], {"Authorization": f"Bearer {data['api_key']}"}


async def config(
    client: httpx.AsyncClient, device_id: str, auth: dict[str, str], running: str = OLD
) -> dict[str, object]:
    answer = await client.get(
        f"{API}/{device_id}/config", params={"firmware_version": running}, headers=auth
    )
    assert answer.status_code == 200, answer.text
    data: dict[str, object] = answer.json()["data"]
    return data


async def test_an_active_display_on_another_build_is_offered_the_newest_on_its_own_address(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, OLD, mtime=1_700_000_000)
    build(firmware_dir, NEW, mtime=1_800_000_000)
    device_id, auth = await display(client, db)
    data = await config(client, device_id, auth)
    assert data["firmware_version"] == NEW
    assert data["firmware_md5"] == hashlib.md5(OTA, usedforsecurity=False).hexdigest()
    assert data["firmware_url"] == (
        f"https://localhost{API}/{device_id}/firmware/{NEW}"
    )


async def test_no_update_on_the_offered_build_with_auto_update_off_or_unclaimed(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW)
    device_id, auth = await display(client, db)
    assert (await config(client, device_id, auth, running=NEW))["firmware_url"] is None

    row = await db.scalar(select(Device).where(Device.id == device_id))
    assert row is not None
    row.auto_update = False
    await db.flush()
    assert (await config(client, device_id, auth))["firmware_url"] is None

    other_id, other_auth = await display(
        client, db, claim=False, mac="70:B8:F6:F1:00:02"
    )
    assert (await config(client, other_id, other_auth))["firmware_url"] is None


async def test_an_empty_folder_offers_nothing(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    device_id, auth = await display(client, db)
    data = await config(client, device_id, auth)
    assert (data["firmware_version"], data["firmware_url"], data["firmware_md5"]) == (
        None,
        None,
        None,
    )


async def test_the_display_downloads_the_offered_image_with_its_key_and_nothing_else(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, OLD, mtime=1_700_000_000)
    build(firmware_dir, NEW, mtime=1_800_000_000)
    device_id, auth = await display(client, db)
    url = str((await config(client, device_id, auth))["firmware_url"])

    image = await client.get(url, headers=auth)
    assert image.status_code == 200
    assert image.content == OTA
    assert image.headers["x-md5"] == hashlib.md5(OTA, usedforsecurity=False).hexdigest()

    assert (await client.get(url)).status_code == 401
    older = f"{API}/{device_id}/firmware/{quote(OLD, safe='')}"
    assert (await client.get(older, headers=auth)).status_code == 404
    escape = f"{API}/{device_id}/firmware/..%2F..%2Fversion.txt"
    # A path holding `..` is never public to the session gate: it serves nothing.
    assert (await client.get(escape, headers=auth)).status_code in (303, 404)

    other_id, other_auth = await display(
        client, db, claim=False, mac="70:B8:F6:F1:00:03"
    )
    assert (await client.get(url, headers=other_auth)).status_code == 403
    own = f"{API}/{other_id}/firmware/{quote(NEW, safe='')}"
    assert (await client.get(own, headers=other_auth)).status_code == 404


def test_a_broken_build_is_never_offered(firmware_dir: Path) -> None:
    good = build(firmware_dir, OLD, mtime=1_600_000_000)
    build(firmware_dir, "2026.12.5+notapp", ota=b"\x00" + OTA, mtime=1_900_000_000)
    build(firmware_dir, "2026.12.6+wrong", stamp="2026.12.9+other", mtime=1_900_000_001)
    missing = build(firmware_dir, "2026.12.7+nostamp", mtime=1_900_000_002)
    (missing / "version.txt").unlink()
    build(firmware_dir, "2026.12.8+empty", ota=b"", mtime=1_900_000_003)
    (firmware_dir / "d1001" / "2026.12.9+link").symlink_to(good)

    service = FirmwareCoreService()
    assert [r.version for r in service.releases(HardwareModel.D1001)] == [OLD]
    offer = service.offered(HardwareModel.D1001)
    assert offer is not None and offer.version == OLD


def test_a_factory_image_is_listed_only_when_it_is_a_flash_image(
    firmware_dir: Path,
) -> None:
    build(firmware_dir, OLD, factory=b"\xff" * 0x2000 + b"\xe9" + b"\0" * 64)
    build(firmware_dir, NEW, factory=b"\x00" * 0x3000, mtime=1_900_000_000)
    by_version = {
        r.version: r for r in FirmwareCoreService().releases(HardwareModel.D1001)
    }
    assert by_version[OLD].factory_bytes == 0x2000 + 65
    assert by_version[NEW].factory_bytes is None


async def test_the_firmware_page_lists_the_builds_and_each_display_s_standing(
    db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW)
    async with signed_in_client(db) as admin:
        await display(admin, db)
        page = await admin.get("/admin/firmware")
        assert page.status_code == 200
        assert NEW in page.text
        assert "Updating: offered when it next checks in" in page.text
        assert OLD in page.text


async def test_the_firmware_page_needs_a_sign_in(firmware_dir: Path) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        answer = await c.get("/admin/firmware")
        assert answer.status_code == 303
        assert answer.headers["location"] == "/login?next_path=%2Fadmin%2Ffirmware"


@pytest.mark.parametrize(
    "running",
    [
        "2026.12.2+0a1b2c3",
        "2026.12.2+0a1b2c3-dirty",
        "2026.12.2",
        "2026.12.1+5a73c9f",
        "0.1.0",
        "2026.12.4-dirty",
        "fw-1",
    ],
)
async def test_a_build_too_old_to_keep_its_server_is_not_updated_over_wifi(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path, running: str
) -> None:
    build(firmware_dir, NEW)
    device_id, auth = await display(client, db)
    assert (await config(client, device_id, auth, running=running))[
        "firmware_url"
    ] is None


@pytest.mark.parametrize(
    "running",
    [
        "2026.12.2+5a73c9f",
        "2026.12.2+4d26848",
        "2026.12.2+5a73c9f-dirty",
        "2026.12.3+28be528",
        "2026.12.3+28be528-dirty",
        "2026.12.3",
        "2027.1.0",
    ],
)
async def test_the_floor_and_newer_builds_are_updated(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path, running: str
) -> None:
    build(firmware_dir, NEW)
    device_id, auth = await display(client, db)
    assert (await config(client, device_id, auth, running=running))[
        "firmware_version"
    ] == NEW


async def test_the_firmware_page_offers_a_dirty_build_after_the_floor_not_a_usb_flash(
    db: AsyncSession, firmware_dir: Path
) -> None:
    """A display flashed from a tree with uncommitted changes reports <build>-dirty: it keeps
    its server, so it is updated over WiFi like any build after the floor."""
    build(firmware_dir, NEW)
    async with signed_in_client(db) as admin:
        device_id, _ = await display(admin, db)
        row = await db.scalar(select(Device).where(Device.id == device_id))
        assert row is not None
        row.firmware_version = "2026.12.3+28be528-dirty"
        await db.flush()
        page = await admin.get("/admin/firmware")
    assert "Updating: offered when it next checks in" in page.text
    assert "flash it over USB" not in page.text
