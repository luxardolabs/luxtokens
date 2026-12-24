"""Admin's landing (docs/ADMIN.md, "Displays"): with one display, /admin/ is that display's page;
with none or two and more, it is the list of displays."""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.services.core.device_core_service import DeviceCoreService
from tests.conftest import signed_in_client

API = "/api/v1/devices"
FIRST = "70:B8:F6:10:00:01"
SECOND = "70:B8:F6:10:00:02"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def claimed(
    client: httpx.AsyncClient, db: AsyncSession, mac: str, name: str
) -> str:
    answer = await client.post(
        f"{API}/register",
        json={
            "mac_address": mac,
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    assert answer.status_code == 201, answer.text
    data = answer.json()["data"]
    assert await DeviceCoreService(db).claim(data["claim_code"], name)
    await db.flush()
    device_id: str = data["device_id"]
    return device_id


def is_list(page: str) -> bool:
    return ">Displays</h3>" in page


async def test_with_no_display_the_landing_is_the_list(
    admin: httpx.AsyncClient,
) -> None:
    page = await admin.get("/admin/")
    assert page.status_code == 200
    assert is_list(page.text)


async def test_with_one_display_the_landing_is_its_page(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id = await claimed(admin, db, FIRST, "desk")
    page = await admin.get("/admin/")
    assert page.status_code == 200
    assert not is_list(page.text)
    assert FIRST in page.text  # the display's page: its MAC under its name
    assert f'href="/admin/devices/{device_id}/edit"' in page.text  # its Edit
    # The claim page's message reaches it there.
    claimed_page = await admin.get(f"/admin/?claimed={device_id}")
    assert "Claimed desk" in claimed_page.text


async def test_with_two_displays_the_landing_is_the_list_of_both(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    first = await claimed(admin, db, FIRST, "desk")
    second = await claimed(admin, db, SECOND, "kitchen")
    page = await admin.get("/admin/")
    assert page.status_code == 200
    assert is_list(page.text)
    for device_id in (first, second):
        assert f'href="/admin/devices/{device_id}"' in page.text
