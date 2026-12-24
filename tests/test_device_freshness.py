"""A display's freshness (docs/API.md, "Usage reads"): every read it makes counts as seen, written
at most once a minute, and every usage answer carries `config_version`, the version of the
settings /config answers, so a changed setting reaches the display at its next data read."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.models.device_model import Device
from app.models.enum_model import ThemeScheme
from app.services.core import usage_core_service as core
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader, claimed_device_key

USAGE = "/api/v1/usage"
MAC = "70:B8:F6:0D:7E:57"  # claimed_device_key's display


@pytest.fixture
async def client(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, db: AsyncSession
) -> AsyncIterator[httpx.AsyncClient]:
    """The board read at NOW from the seeded rows, by a claimed display's key."""
    monkeypatch.setattr(core, "utc_now", lambda: NOW)
    seed(reader)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        yield c
    await core.usage_core_service.close()


async def display(db: AsyncSession) -> Device:
    found = await db.scalar(
        select(Device)
        .where(Device.mac_address == MAC)
        .execution_options(populate_existing=True)
    )
    assert found is not None
    return found


async def config_version(client: httpx.AsyncClient, db: AsyncSession) -> str:
    device = await display(db)
    answer = await client.get(f"/api/v1/devices/{device.id}/config")
    assert answer.status_code == 200, answer.text
    version: str = answer.json()["data"]["config_version"]
    return version


async def test_a_usage_read_counts_as_seen_at_most_once_a_minute(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    device = await display(db)
    long_ago = datetime.now(UTC) - timedelta(minutes=4)
    device.last_seen_at = long_ago
    await db.flush()

    assert (await client.get(f"{USAGE}/overview")).status_code == 200
    seen = (await display(db)).last_seen_at
    assert seen is not None and seen > long_ago + timedelta(minutes=3)

    # Within the minute the read is served and the row is not written again.
    just_now = datetime.now(UTC) - timedelta(seconds=20)
    device = await display(db)
    device.last_seen_at = just_now
    await db.flush()
    assert (await client.get(f"{USAGE}/sessions")).status_code == 200
    assert (await display(db)).last_seen_at == just_now


async def test_every_usage_answer_carries_the_config_version(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    version = await config_version(client, db)
    assert version
    for path in ("overview", "sessions", "requests", "breakdown", "hosts", "today"):
        body = (await client.get(f"{USAGE}/{path}")).json()
        assert list(body) == ["data"], path
        assert body["data"]["config_version"] == version, path
    # The same settings read again: the same version.
    assert await config_version(client, db) == version


async def test_a_changed_setting_changes_the_version_the_next_read_carries(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    before = await config_version(client, db)
    device = await display(db)
    device.theme_scheme = (
        ThemeScheme.LIGHT
        if device.theme_scheme is ThemeScheme.DARK
        else ThemeScheme.DARK
    )
    await db.flush()
    carried = (await client.get(f"{USAGE}/overview")).json()["data"]["config_version"]
    assert carried != before
    assert await config_version(client, db) == carried
