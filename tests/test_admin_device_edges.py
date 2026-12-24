"""A display's page and the installer at their edges: the display's and its playlist's own
forms save unchanged; a cross-site post changes nothing; stored and refused text is escaped; a
row with legacy settings renders and saves; the install block refuses an address the firmware refuses; a save racing a
delete says the display is gone, not saved."""

import struct
import uuid
import zlib
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.models.device_model import Device, DeviceTelemetry
from app.schemas.device_schema import DeviceDetail
from app.services.core import install_core_service
from app.services.core.device_core_service import DeviceCoreService
from tests.conftest import signed_in_client
from tests.test_admin_device import (
    config,
    display,
    playlist_form,
    row,
    settings_form,
    show_playlist,
)
from tests.test_adversarial_web_shell import forms_of

# The firmware's own cap (portal_input.h: SERVER_URL_MAX = 128, valid_server_url).
FIRMWARE_SERVER_URL_MAX = 128


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        client.base_url = httpx.URL("https://localhost")
        yield client


def _rendered_form(html: str, action: str) -> dict[str, list[str]]:
    """What a browser posts, untouched, from the page's form that posts to `action`: each
    field's values in the page's order."""
    (form,) = [f for f in forms_of(html) if f.action == action]
    posted: dict[str, list[str]] = {}
    for name, value in form.fields:
        posted.setdefault(name, []).append(value)
    return posted


# ---- controls ------------------------------------------------------------------------------


async def test_control_the_rendered_forms_save_unchanged(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(
        admin, device_id, playlist_form(["spark", "hosts"], show_for_hosts="90")
    )
    before = (await config(admin, device_id, auth)).json()["data"]
    for page_url, action in (
        (f"/admin/devices/{device_id}/edit", f"/admin/devices/{device_id}"),
        (f"/admin/playlists/{playlist_id}", f"/admin/playlists/{playlist_id}"),
    ):
        page = await admin.get(page_url)
        saved = await admin.post(action, data=_rendered_form(page.text, action))
        assert saved.status_code == 303, (action, saved.text[:2000])
    after = (await config(admin, device_id, auth)).json()["data"]
    for answer in (before, after):
        answer.pop("server_time_utc")
    assert after == before


async def test_control_a_cross_site_post_cannot_change_a_display(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    for action in ("delete", "key", "disable"):
        answer = await admin.post(
            f"/admin/devices/{device_id}/{action}",
            data={"confirmed": "1"},
            headers={"Origin": "https://evil.example"},
        )
        assert answer.status_code == 403, (action, answer.status_code)
    answer = await admin.post(
        f"/admin/devices/{device_id}",
        data=settings_form(name="pwned"),
        headers={"Origin": "https://evil.example"},
    )
    assert answer.status_code == 403
    device = await row(db, device_id)
    assert device is not None and device.name == "desk"
    assert device.status.value == "active"


async def test_control_injection_is_escaped(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    db.add(
        DeviceTelemetry(
            device_id=device_id,
            time=datetime.now(UTC),
            firmware_version="<b>fw</b>",
            wifi_rssi=-50,
            battery_voltage=None,
            free_heap_bytes=None,
            min_heap_bytes=None,
            uptime_seconds=None,
            wake_reason="<i>w</i>",
            firmware_updated=False,
            errors=[{"code": "<script>alert(1)</script>", "detail": "x"}],
        )
    )
    await db.flush()
    page = await admin.get(f"/admin/devices/{device_id}")
    assert "<script>alert(1)" not in page.text and "<b>fw" not in page.text
    refused = await admin.post(
        f"/admin/devices/{device_id}",
        data=settings_form(theme_scheme="<script>x</script>"),
    )
    assert refused.status_code == 422
    assert "<script>x</script>" not in refused.text


# ---- findings ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "origin",
    [
        "https://" + "a" * 120 + ".example",  # 136 characters: past the firmware's 128
        "https://user@luxtokens.example",
        "https://luxtokens.example?x=1",
        "https://luxtokens.example#top",
        "https://.luxtokens.example",
        "https://:443",
    ],
)
def test_block_is_refused_for_an_address_the_firmware_refuses(origin: str) -> None:
    """The firmware's valid_server_url (portal_input.h) drops each of these: the page must not
    say it can be written, and no block names it."""
    assert not install_core_service.server_url_usable(origin)
    with pytest.raises(ValueError):
        install_core_service.lxcfg_block(origin)


def test_the_longest_address_the_firmware_takes_is_written() -> None:
    origin = (
        "https://"
        + "a" * (FIRMWARE_SERVER_URL_MAX - len("https://.example"))
        + ".example"
    )
    assert len(origin) == FIRMWARE_SERVER_URL_MAX
    block = install_core_service.lxcfg_block(origin)
    url = origin.encode()
    assert struct.unpack("<H", block[8:10])[0] == len(url)
    assert struct.unpack("<I", block[10 + len(url) : 14 + len(url)])[0] == zlib.crc32(
        url
    )


async def test_a_save_racing_a_delete_does_not_say_saved(
    admin: httpx.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings page open in a second tab: the display deleted between the page's read and
    the store. update_settings answers False and the view still redirects to ?done=saved."""
    device_id, _ = await display(admin, db)
    original = DeviceCoreService.detail

    async def detail_then_deleted(
        self: DeviceCoreService, wanted_id: uuid.UUID
    ) -> DeviceDetail | None:
        found = await original(self, wanted_id)
        await db.execute(delete(Device).where(Device.id == wanted_id))
        await db.flush()
        return found

    monkeypatch.setattr(DeviceCoreService, "detail", detail_then_deleted)
    saved = await admin.post(f"/admin/devices/{device_id}", data=settings_form())
    assert saved.status_code == 404, (saved.status_code, saved.headers.get("location"))


async def test_control_a_dirty_row_renders_and_saves(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id)
    await db.execute(
        text(
            "UPDATE device_playlist SET pages = ARRAY['bogus', 'spark', 'spark'],"
            " page_seconds = CAST(:s AS jsonb) WHERE id = CAST(:id AS uuid)"
        ),
        {"s": '{"spark": "x", "overview": 0, "gone": 5}', "id": playlist_id},
    )
    device = await row(db, device_id)
    assert device is not None
    device.theme_pack = "retired"
    device.name = None
    await db.flush()
    for page_url, action in (
        (f"/admin/devices/{device_id}/edit", f"/admin/devices/{device_id}"),
        (f"/admin/playlists/{playlist_id}", f"/admin/playlists/{playlist_id}"),
    ):
        page = await admin.get(page_url)
        assert page.status_code == 200, page_url
        saved = await admin.post(action, data=_rendered_form(page.text, action))
        assert saved.status_code == 303, (action, saved.text[:2000])
    stored = await db.scalar(
        text("SELECT pages FROM device_playlist WHERE id = CAST(:id AS uuid)"),
        {"id": playlist_id},
    )
    assert stored == ["spark"]
