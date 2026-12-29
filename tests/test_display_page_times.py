"""A display's page (docs/ADMIN.md, "A display's page"): when it was last seen is the actual
local time ("Dec 7, 4:36 PM", how long ago in brackets and on hover), not only "1d ago"; and
turning it off, a new key and deleting it are three cards side by side."""

import re
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.models.device_model import Device
from app.services.core.device_core_service import DeviceCoreService
from tests.conftest import signed_in_client
from tests.markup import elements

MAC = "70:B8:F6:7E:00:01"
# A day and two hours before the run, to the minute: "how long ago" stays "1d" on every date.
SEEN = (datetime.now(UTC) - timedelta(hours=26)).replace(second=0, microsecond=0)


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def claimed_display(client: httpx.AsyncClient, db: AsyncSession) -> str:
    answer = await client.post(
        "/api/v1/devices/register",
        json={
            "mac_address": MAC,
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    data = answer.json()["data"]
    assert await DeviceCoreService(db).claim(data["claim_code"], "desk")
    device = await db.scalar(select(Device).where(Device.mac_address == MAC))
    assert device is not None
    device.last_seen_at = SEEN
    await db.flush()
    device_id: str = data["device_id"]
    return device_id


async def test_last_seen_is_the_local_time_it_was(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id = await claimed_display(admin, db)
    page = (await admin.get(f"/admin/devices/{device_id}")).text
    local = SEEN.astimezone(ZoneInfo("America/Chicago"))
    label = f"{local:%b} {local.day}, {local.hour % 12 or 12}:{local:%M %p}"
    assert f"last seen {label} (1d ago)" in page


async def test_turn_off_new_key_and_delete_are_rows_of_one_actions_card(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """docs/DESIGN.md §9: the actions on one display are one card, a row each (its title and
    note on the left, its button on the right), not a card per action; the two that cannot be
    undone press again to confirm (§8)."""
    device_id = await claimed_display(admin, db)
    page = (await admin.get(f"/admin/devices/{device_id}")).text
    assert ">Actions</h3>" in page
    rows = re.findall(r'<form method="post" action="[^"]*" class="action-row">', page)
    assert len(rows) == 3
    titles = re.findall(r'<p class="action-title">([^<]*)</p>', page)
    assert titles == ["Turn off", "New key", "Delete"]
    assert len(elements(page, "button", data_arm="", type="submit")) == 2
    for title in ("Turn off", "New key", "Delete"):
        assert f">{title}</h3>" not in page, title
