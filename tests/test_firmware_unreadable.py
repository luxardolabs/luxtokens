"""A firmware folder the server cannot fully read (a file's mode or owner after a copy) skips the
build it cannot read: every display's /config still answers, and so does the firmware page. And
the release's firmware step names a target the display build has."""

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.services.core.device_core_service import DeviceCoreService
from tests.conftest import signed_in_client

API = "/api/v1/devices"
OLD = "2026.12.4+aaaaaaa"
NEW = "2026.12.5+bbbbbbb"
OTA = b"\xe9" + bytes(range(256)) * 64
REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def firmware_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(settings, "firmware_dir", str(tmp_path))
    return tmp_path


def build(root: Path, version: str, mtime: float = 1_800_000_000) -> Path:
    d = root / "d1001" / version
    d.mkdir(parents=True)
    (d / "firmware.ota.bin").write_bytes(OTA)
    (d / "version.txt").write_text(version + "\n")
    os.utime(d / "version.txt", (mtime, mtime))
    return d


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport, base_url="https://localhost"
    ) as c:
        yield c


async def display(
    client: httpx.AsyncClient, db: AsyncSession, mac: str = "70:B8:F6:F1:AD:01"
) -> tuple[str, dict[str, str]]:
    answer = await client.post(
        f"{API}/register",
        json={"mac_address": mac, "hardware_model": "d1001", "firmware_version": OLD},
    )
    assert answer.status_code == 201, answer.text
    data = answer.json()["data"]
    assert await DeviceCoreService(db).claim(data["claim_code"], "desk")
    await db.flush()
    return data["device_id"], {"Authorization": f"Bearer {data['api_key']}"}


async def test_control_a_readable_build_is_offered(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW)
    device_id, auth = await display(client, db)
    answer = await client.get(
        f"{API}/{device_id}/config", params={"firmware_version": OLD}, headers=auth
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["data"]["firmware_version"] == NEW


async def test_an_unreadable_version_txt_is_skipped_not_a_500_on_every_config(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    """A build copied in root-owned with mode 0600 cannot be read by the app's user: it is
    skipped and logged, and the display's settings still come back."""
    build(firmware_dir, NEW)
    device_id, auth = await display(client, db)
    (firmware_dir / "d1001" / NEW / "version.txt").chmod(0)
    answer = await client.get(
        f"{API}/{device_id}/config", params={"firmware_version": OLD}, headers=auth
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["data"]["firmware_url"] is None


async def test_an_unreadable_model_folder_is_not_a_500_on_every_config(
    client: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW)
    device_id, auth = await display(client, db)
    (firmware_dir / "d1001").chmod(0o300)  # enter, not list
    try:
        answer = await client.get(
            f"{API}/{device_id}/config", params={"firmware_version": OLD}, headers=auth
        )
    finally:
        (firmware_dir / "d1001").chmod(0o700)
    assert answer.status_code == 200, answer.text


async def test_the_firmware_page_survives_an_unreadable_build(
    db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW)
    (firmware_dir / "d1001" / NEW / "version.txt").chmod(0)
    async with signed_in_client(db, raise_app_exceptions=False) as admin:
        page = await admin.get("/admin/firmware")
    assert page.status_code == 200


def test_the_release_step_s_make_target_exists() -> None:
    """The release skill's repo step runs `make -C firmware/d1001 release-firmware DIST=…`."""
    makefile = REPO / "firmware" / "d1001" / "Makefile"
    assert makefile.is_file(), f"not in the test image: {makefile}"
    text = makefile.read_text()
    assert any(line.startswith("release-firmware:") for line in text.splitlines()), (
        "firmware/d1001/Makefile has no release-firmware target"
    )
