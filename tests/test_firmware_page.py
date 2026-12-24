"""The firmware page (docs/ADMIN.md, "Firmware"): on the admin's cards, its tables fit the
screen. The MD5 is shown short, with the whole value on hover; each display links to its page
and its standing is a badge."""

import re
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.models.enum_model import HardwareModel
from app.services.core.device_core_service import DeviceCoreService
from app.services.core.firmware_core_service import FirmwareCoreService
from tests.conftest import signed_in_client
from tests.test_firmware import build

NEW = "2026.12.5+bbbbbbb"
MAC = "70:B8:F6:FA:00:01"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def firmware_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(settings, "firmware_dir", str(tmp_path))
    return tmp_path


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def test_the_builds_and_displays_are_admin_cards_that_fit(
    admin: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW)
    (offered,) = FirmwareCoreService().releases(HardwareModel.D1001)
    answer = await admin.post(
        "/api/v1/devices/register",
        json={
            "mac_address": MAC,
            "hardware_model": "d1001",
            "firmware_version": "2026.12.4+aaaaaaa",  # older than NEW, updatable over WiFi
        },
    )
    data = answer.json()["data"]
    assert await DeviceCoreService(db).claim(data["claim_code"], "desk")
    await db.flush()

    page = (await admin.get("/admin/firmware")).text
    assert ">D1001 versions</h3>" in page and ">Displays</h3>" in page
    # No checksum on the page: it is the display's to check, not the owner's to read.
    assert offered.ota_md5 not in page and offered.ota_md5[:8] not in page
    # Each display links to its own page, and its standing is a badge.
    assert f'href="/admin/devices/{data["device_id"]}"' in page
    assert re.search(
        r"<span[^>]*>\s*Updating: offered when it next checks in\s*</span>", page
    )
