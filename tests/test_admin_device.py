"""A display's settings page (docs/ADMIN.md, "A display's page") and the browser installer
("Installing a display"): the admin sets a display's name, screens, cadence, brightness, theme and
auto-update, and its next config answer carries them; turns it off and on; replaces its key (it
registers again and is claimed back on its settings); deletes it; reads its last hour's reports.
The installer's manifest flashes the offered build's factory image and a block naming this
server, all behind the sign-in."""

import re
import struct
import uuid
import zlib
from collections.abc import AsyncIterator, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device, DeviceTelemetry
from app.models.enum_model import DeviceStatus
from app.services.core.device_core_service import DeviceCoreService
from app.services.core.install_core_service import (
    LXCFG_OFFSET,
    LXCFG_SIZE,
    lxcfg_block,
)
from tests.conftest import signed_in_client
from tests.test_firmware import build

API = "/api/v1/devices"
MAC = "70:B8:F6:D0:00:01"
NEW = "2026.12.5+bbbbbbb"
FACTORY = b"\xff" * 0x2000 + b"\xe9" + b"\0" * 64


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
        client.base_url = httpx.URL("https://localhost")
        yield client


async def display(
    client: httpx.AsyncClient, db: AsyncSession, *, claim: bool = True, mac: str = MAC
) -> tuple[str, dict[str, str]]:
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
    if claim:
        assert await DeviceCoreService(db).claim(data["claim_code"], "desk")
        await db.flush()
    return data["device_id"], {"Authorization": f"Bearer {data['api_key']}"}


async def config(
    client: httpx.AsyncClient, device_id: str, auth: dict[str, str]
) -> httpx.Response:
    return await client.get(f"{API}/{device_id}/config", headers=auth)


STANDARD = ["overview", "sessions", "requests", "breakdown", "hosts", "today", "trends"]


def settings_form(**changes: str) -> dict[str, str]:
    """A display's edit form as the page fills it for a new display (the standard screens),
    with `changes`."""
    form = {
        "name": "desk",
        "playlist_id": "",
        "time_format": "12h",
        "brightness_day": "80",
        "brightness_night": "20",
        "night_start_hour": "22",
        "night_end_hour": "7",
        "theme_pack": "ember",
        "theme_scheme": "dark",
        "auto_update": "1",
    }
    return form | changes


def input_value(page: str, name: str) -> str:
    """The value of the page's one <input> named `name`, read from that tag alone (the field
    macro writes its attributes one to a line, in its own order)."""
    tags = [
        t
        for t in re.findall(r"<input\b[^>]*>", page)
        if re.search(rf'\bname="{re.escape(name)}"', t)
    ]
    assert len(tags) == 1, f"{len(tags)} inputs named {name}"
    value = re.search(r'\bvalue="([^"]*)"', tags[0])
    assert value is not None, f"the input named {name} has no value attribute"
    return value.group(1)


def playlist_form(
    pages: Sequence[str] = STANDARD, **changes: str
) -> dict[str, str | list[str]]:
    """A playlist's form: `pages` in order (one `page` field each, as the rows post them), each
    refreshing every 30 s, with `changes`."""
    form: dict[str, str | list[str]] = {
        "name": "desk screens",
        "rotate_seconds": "0",
        "page": list(pages),
    }
    for page in pages:
        form[f"seconds_{page}"] = "30"
    return form | changes


def playlist_id_of(location: str) -> str:
    """The playlist id in a playlist page's address."""
    return location.split("?", 1)[0].rstrip("/").rsplit("/", 1)[1]


async def raw_playlist(
    db: AsyncSession,
    device_id: str,
    *,
    pages: str = "ARRAY['overview']",
    page_seconds: str = "'{}'::jsonb",
    page_show_seconds: str = "'{}'::jsonb",
    rotate_seconds: str = "0",
) -> str:
    """Point the display at a playlist stored as these SQL values, as a hand edit or an older
    build could leave one (the app's own checks bypassed); its id."""
    playlist_id = str(uuid.uuid4())
    await db.execute(
        text(
            "INSERT INTO device_playlist"
            " (id, name, pages, page_seconds, page_show_seconds, rotate_seconds)"
            f" VALUES (CAST(:id AS uuid), :name, {pages}, {page_seconds},"
            f" {page_show_seconds}, {rotate_seconds})"
        ),
        {"id": playlist_id, "name": f"raw {playlist_id[:8]}"},
    )
    await db.execute(
        text(
            "UPDATE device SET playlist_id = CAST(:playlist AS uuid)"
            " WHERE id = CAST(:id AS uuid)"
        ),
        {"playlist": playlist_id, "id": device_id},
    )
    return playlist_id


async def show_playlist(
    client: httpx.AsyncClient,
    device_id: str,
    form: dict[str, str | list[str]] | None = None,
    **device_changes: str,
) -> str:
    """Create a playlist from `form` and point the display at it; its id."""
    made = await client.post("/admin/playlists", data=form or playlist_form())
    assert made.status_code == 303, made.text
    playlist_id = playlist_id_of(made.headers["location"])
    saved = await client.post(
        f"/admin/devices/{device_id}",
        data=settings_form(playlist_id=playlist_id, **device_changes),
    )
    assert saved.status_code == 303, saved.text
    return playlist_id


async def row(db: AsyncSession, device_id: str) -> Device | None:
    found: Device | None = await db.scalar(
        select(Device)
        .where(Device.id == device_id)
        .execution_options(populate_existing=True)
    )
    return found


# ---- the settings page -------------------------------------------------------------------


async def test_the_device_list_links_each_display_to_its_page_and_the_page_shows_it(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    # Two displays: with one, the landing is that display's page (tests/test_admin_landing.py).
    await display(admin, db, mac="70:B8:F6:12:34:99")
    listing = await admin.get("/admin/")
    assert f'href="/admin/devices/{device_id}"' in listing.text
    # Each row names the firmware the display runs and its WiFi signal.
    for heading in ("Signal", "Firmware"):
        assert re.search(rf">\s*{heading}\s*</th>", listing.text), heading
    assert re.search(r">\s*fw-1\s*</td>", listing.text)
    page = await admin.get(f"/admin/devices/{device_id}")
    assert page.status_code == 200
    assert MAC in page.text
    assert "Standard screens" in page.text  # a new display shows the standard screens
    assert "ltd_" not in page.text  # never the key


async def test_saved_settings_reach_the_displays_next_config(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    # Only spark and overview, spark first; overview refreshes every 12 s; 45 s each.
    screens = playlist_form(
        ["spark", "overview"], rotate_seconds="45", seconds_overview="12"
    )
    made = await admin.post("/admin/playlists", data=screens)
    assert made.status_code == 303, made.text
    form = settings_form(
        name="kitchen",
        playlist_id=playlist_id_of(made.headers["location"]),
        theme_pack="fjord",
        theme_scheme="light",
        brightness_day="55",
        night_start_hour="21",
        auto_update="",
    )
    saved = await admin.post(f"/admin/devices/{device_id}", data=form)
    assert saved.status_code == 303
    assert saved.headers["location"] == f"/admin/devices/{device_id}?done=saved"

    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["name"] == "kitchen"
    assert data["pages"] == ["spark", "overview"]
    assert data["page_seconds"]["overview"] == 12
    assert data["rotate_seconds"] == 45
    assert data["brightness"]["day"] == 55
    assert data["brightness"]["night_start_hour"] == 21
    assert data["theme"] == {"pack": "fjord", "scheme": "light"}
    device = await row(db, device_id)
    assert device is not None and device.auto_update is False
    page = await admin.get(saved.headers["location"])
    assert "Saved: the display reads its settings" in page.text
    assert "desk screens" in page.text  # the playlist it shows, by name


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"brightness_day": "101"}, "less than or equal to 100"),
        ({"brightness_night": "dim"}, "Night brightness: enter a whole number"),
        ({"night_end_hour": "24"}, "less than or equal to 23"),
        ({"theme_pack": "plaid"}, "no theme pack is named"),
        ({"theme_scheme": "sepia"}, "is not a valid ThemeScheme"),
        ({"name": "‮desk"}, "a device name is 1 to 64 characters"),
        ({"playlist_id": "next"}, "Playlist: pick one from the list"),
    ],
)
async def test_a_refused_setting_shows_the_page_again_and_changes_nothing(
    admin: httpx.AsyncClient,
    db: AsyncSession,
    change: dict[str, str],
    message: str,
) -> None:
    device_id, _ = await display(admin, db)
    refused = await admin.post(
        f"/admin/devices/{device_id}", data=settings_form(**change)
    )
    assert refused.status_code == 422
    assert message in refused.text
    device = await row(db, device_id)
    assert device is not None
    assert device.brightness_day == 80 and device.theme_pack == "ember"


async def test_a_refused_save_shows_what_was_typed_not_what_is_stored(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """One field the form cannot read (a brightness that is not a number): the page comes back
    with every field as the admin typed it, an unticked box unticked, so nothing is lost."""
    device_id, _ = await display(admin, db)
    refused = await admin.post(
        f"/admin/devices/{device_id}",
        data=settings_form(
            name="kitchen",
            brightness_day="dim",
            night_end_hour="9",
            theme_scheme="light",
            time_format="24h",
            auto_update="",
        ),
    )
    assert refused.status_code == 422
    page = refused.text
    assert 'value="kitchen"' in page and 'value="dim"' in page
    assert '<option value="9" selected>' in page
    assert 'name="theme_scheme" value="light" checked' in page
    assert '<option value="24h" selected>' in page
    assert 'name="auto_update" value="1" checked' not in page  # unticked, as sent
    device = await row(db, device_id)
    assert device is not None and device.name == "desk"


async def test_a_playlist_no_one_has_made_is_refused_and_changes_nothing(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    refused = await admin.post(
        f"/admin/devices/{device_id}",
        data=settings_form(playlist_id="00000000-0000-4000-8000-000000000000"),
    )
    assert refused.status_code == 422
    device = await row(db, device_id)
    assert device is not None and device.playlist_id is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"rotate_seconds": "-1"}, "Default show time: enter 0 to 3600 seconds"),
        ({"seconds_overview": "0"}, "Overview refresh: enter 1 to 3600 seconds"),
        ({"show_for_overview": "0"}, "Overview shows for: enter 1 to 3600 seconds"),
        ({"show_for_overview": "soon"}, "Overview shows for: enter a whole number"),
        ({"name": "  "}, "Name: give the playlist a name"),
    ],
)
async def test_a_refused_playlist_shows_its_page_again_and_changes_nothing(
    admin: httpx.AsyncClient,
    db: AsyncSession,
    change: dict[str, str],
    message: str,
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id)
    refused = await admin.post(
        f"/admin/playlists/{playlist_id}", data=playlist_form(**change)
    )
    assert refused.status_code == 422
    assert message in refused.text
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["pages"] == STANDARD
    assert data["page_seconds"]["overview"] == 30


async def test_a_playlist_with_no_screen_is_refused(
    admin: httpx.AsyncClient,
) -> None:
    refused = await admin.post("/admin/playlists", data=playlist_form([]))
    assert refused.status_code == 422
    assert "Add at least one screen" in refused.text


async def test_a_screen_taken_out_of_a_playlist_leaves_every_display_showing_it(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    first, first_auth = await display(admin, db)
    second, second_auth = await display(admin, db, mac="70:B8:F6:D0:00:02")
    playlist_id = await show_playlist(admin, first)
    assert (
        await admin.post(
            f"/admin/devices/{second}", data=settings_form(playlist_id=playlist_id)
        )
    ).status_code == 303
    fewer = [p for p in STANDARD if p != "hosts"]
    saved = await admin.post(
        f"/admin/playlists/{playlist_id}", data=playlist_form(fewer)
    )
    assert saved.status_code == 303, saved.text
    for device_id, auth in ((first, first_auth), (second, second_auth)):
        data = (await config(admin, device_id, auth)).json()["data"]
        assert data["pages"] == fewer


async def test_an_unknown_display_is_404_on_every_route(
    admin: httpx.AsyncClient,
) -> None:
    missing = "/admin/devices/00000000-0000-4000-8000-000000000000"
    assert (await admin.get(missing)).status_code == 404
    assert (await admin.post(missing, data=settings_form())).status_code == 404
    for action in ("enable", "disable"):
        assert (await admin.post(f"{missing}/{action}")).status_code == 404
    for action in ("key", "delete"):
        answer = await admin.post(f"{missing}/{action}", data={"confirmed": "1"})
        assert answer.status_code == 404


async def test_the_settings_page_needs_the_sign_in(db: AsyncSession) -> None:
    async with signed_in_client(db) as admin_client:
        device_id, _ = await display(admin_client, db)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost"
    ) as stranger:
        page = await stranger.get(f"/admin/devices/{device_id}")
        assert page.status_code == 303
        saved = await stranger.post(
            f"/admin/devices/{device_id}", data=settings_form(name="mine")
        )
        assert saved.status_code in (303, 401, 403)
        gone = await stranger.post(
            f"/admin/devices/{device_id}/delete", data={"confirmed": "1"}
        )
        assert gone.status_code in (303, 401, 403)
    device = await row(db, device_id)
    assert device is not None and device.name == "desk"


# ---- turning off and on --------------------------------------------------------------------


async def test_turning_a_display_off_and_on_reaches_its_config(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    off = await admin.post(f"/admin/devices/{device_id}/disable")
    assert off.headers["location"] == f"/admin/devices/{device_id}?done=disabled"
    assert (await config(admin, device_id, auth)).json()["data"]["status"] == "disabled"
    on = await admin.post(f"/admin/devices/{device_id}/enable")
    assert on.headers["location"] == f"/admin/devices/{device_id}?done=enabled"
    assert (await config(admin, device_id, auth)).json()["data"]["status"] == "active"


async def test_an_unclaimed_display_cannot_be_turned_on(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db, claim=False)
    refused = await admin.post(f"/admin/devices/{device_id}/enable")
    assert refused.status_code == 422
    assert "claim the display before turning it on or off" in refused.text
    device = await row(db, device_id)
    assert device is not None and device.status is DeviceStatus.UNCLAIMED


# ---- a new key -----------------------------------------------------------------------------


async def test_a_new_key_needs_the_box_ticked(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    refused = await admin.post(f"/admin/devices/{device_id}/key")
    assert refused.status_code == 422
    assert "Press the button again to confirm" in refused.text
    assert (await config(admin, device_id, auth)).status_code == 200


async def test_a_new_key_sends_the_display_through_a_claim_back_onto_its_settings(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    form = settings_form(name="kitchen", theme_pack="fjord")
    assert (
        await admin.post(f"/admin/devices/{device_id}", data=form)
    ).status_code == 303
    replaced = await admin.post(
        f"/admin/devices/{device_id}/key", data={"confirmed": "1"}
    )
    assert replaced.headers["location"] == f"/admin/devices/{device_id}?done=key"
    # The key it held answers 401: the display registers again.
    assert (await config(admin, device_id, auth)).status_code == 401
    again = await admin.post(
        f"{API}/register",
        json={
            "mac_address": MAC,
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    data = again.json()["data"]
    assert data["device_id"] == device_id
    new_auth = {"Authorization": f"Bearer {data['api_key']}"}
    waiting = (await config(admin, device_id, new_auth)).json()["data"]
    assert waiting["status"] == "unclaimed"
    page = await admin.get(f"/admin/devices/{device_id}")
    assert "registered again and shows a claim code" in page.text

    assert await DeviceCoreService(db).claim(data["claim_code"], None)
    await db.flush()
    back = (await config(admin, device_id, new_auth)).json()["data"]
    assert back["status"] == "active"
    assert back["name"] == "kitchen"
    assert back["theme"]["pack"] == "fjord"


# ---- deleting ------------------------------------------------------------------------------


async def test_deleting_removes_the_display_and_its_reports(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    report = await admin.post(
        f"{API}/{device_id}/telemetry", json={"wifi_rssi": -50}, headers=auth
    )
    assert report.status_code in (200, 201, 204), report.text
    refused = await admin.post(f"/admin/devices/{device_id}/delete")
    assert refused.status_code == 422
    assert await row(db, device_id) is not None

    gone = await admin.post(
        f"/admin/devices/{device_id}/delete", data={"confirmed": "1"}
    )
    assert gone.headers["location"] == "/admin/?deleted=1"
    assert await row(db, device_id) is None
    left = await db.scalar(
        select(func.count())
        .select_from(DeviceTelemetry)
        .where(DeviceTelemetry.device_id == device_id)
    )
    assert left == 0
    assert (await config(admin, device_id, auth)).status_code == 401
    listing = await admin.get(gone.headers["location"])
    assert "Deleted." in listing.text


# ---- reports -------------------------------------------------------------------------------


async def test_the_page_lists_the_last_hours_reports_newest_first(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    now = datetime.now(UTC)
    for minutes, rssi in ((90, -91), (40, -62), (5, -48)):
        db.add(
            DeviceTelemetry(
                device_id=device_id,
                time=now - timedelta(minutes=minutes),
                firmware_version="fw-1",
                wifi_rssi=rssi,
                battery_voltage=None,
                free_heap_bytes=204800,
                min_heap_bytes=None,
                uptime_seconds=600,
                wake_reason="timer",
                firmware_updated=False,
                errors=[{"code": "HTTP_TIMEOUT", "detail": "usage/overview"}],
            )
        )
    await db.flush()
    page = (await admin.get(f"/admin/devices/{device_id}")).text
    # The signal in words (-48 strong, -62 fair), newest first; -91 (weak) is older than an hour.
    reports = page[page.index(">Reports<") :]
    assert "strong" in reports and "fair" in reports and "dBm" not in page
    assert reports.index("strong") < reports.index("fair")
    assert "weak" not in reports
    # An error says its detail, never its code or time.
    assert "usage/overview" in reports and "HTTP_TIMEOUT" not in page
    assert "200 KB" in page


# ---- the installer -------------------------------------------------------------------------


def test_the_block_is_the_firmwares_layout() -> None:
    block = lxcfg_block("https://localhost")
    url = b"https://localhost"
    assert len(block) == LXCFG_SIZE
    assert block[:8] == b"LXCFG1\0\0"
    assert struct.unpack("<H", block[8:10])[0] == len(url)
    assert block[10 : 10 + len(url)] == url
    crc = block[10 + len(url) : 14 + len(url)]
    assert struct.unpack("<I", crc)[0] == zlib.crc32(url)
    assert set(block[14 + len(url) :]) == {0xFF}


@pytest.mark.parametrize(
    "origin", ["http://luxtokens.example", "https://" + "a" * 200, "ftp://x.example"]
)
def test_the_block_refuses_an_address_a_display_would_not_take(origin: str) -> None:
    with pytest.raises(ValueError):
        lxcfg_block(origin)


async def test_the_install_page_flashes_the_offered_build_and_names_this_server(
    admin: httpx.AsyncClient, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW, factory=FACTORY)
    page = await admin.get("/admin/install")
    assert page.status_code == 200
    manifest_url = f"/admin/install/d1001/{NEW}/manifest.json"
    assert f'manifest="{manifest_url}"' in page.text
    assert "https://localhost" in page.text

    manifest = (await admin.get(manifest_url)).json()
    assert manifest["version"] == NEW
    (only,) = manifest["builds"]
    assert only["chipFamily"] == "ESP32-P4"
    factory, block = only["parts"]
    assert factory["offset"] == 0 and block["offset"] == LXCFG_OFFSET

    image = await admin.get(factory["path"])
    assert image.status_code == 200 and image.content == FACTORY
    served = await admin.get(block["path"])
    assert served.content == lxcfg_block("https://localhost")


async def test_the_install_page_says_so_with_no_usb_image_or_no_https(
    db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW)  # no factory image
    async with signed_in_client(db) as plain:
        none = await plain.get("/admin/install")
        assert "No firmware with a USB image" in none.text
        assert "esp-web-install-button" not in none.text
        assert (
            await plain.get(f"/admin/install/d1001/{NEW}/manifest.json")
        ).status_code == 404
        assert (
            await plain.get(f"/admin/install/d1001/{NEW}/firmware.factory.bin")
        ).status_code == 404
        # Served over http: the block would name an address no display takes.
        assert (await plain.get("/admin/install/lxcfg.bin")).status_code == 404


async def test_an_older_build_is_not_flashed(
    admin: httpx.AsyncClient, firmware_dir: Path
) -> None:
    build(firmware_dir, "2026.12.4+aaaaaaa", factory=FACTORY, mtime=1_700_000_000)
    build(firmware_dir, NEW, factory=FACTORY, mtime=1_800_000_000)
    old = "d1001/2026.12.4+aaaaaaa"
    manifest = await admin.get(f"/admin/install/{old}/manifest.json")
    assert manifest.status_code == 404
    image = await admin.get(f"/admin/install/{old}/firmware.factory.bin")
    assert image.status_code == 404


async def test_the_installer_files_need_the_sign_in(
    db: AsyncSession, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW, factory=FACTORY)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="https://localhost"
    ) as stranger:
        for path in (
            "/admin/install",
            f"/admin/install/d1001/{NEW}/manifest.json",
            f"/admin/install/d1001/{NEW}/firmware.factory.bin",
            "/admin/install/lxcfg.bin",
        ):
            answer = await stranger.get(path)
            assert answer.status_code in (303, 401), path
            assert answer.content != FACTORY


async def test_every_admin_page_links_back_to_today_and_trends_and_marks_admin(
    admin: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    device_id, _ = await display(admin, db)
    for path in (
        "/admin/",
        f"/admin/devices/{device_id}",
        "/admin/devices/claim",
        "/admin/firmware",
        "/admin/install",
    ):
        page = (await admin.get(path)).text
        assert '<main class="wrap">' in page, path
        assert '<a class="nav-link" href="/">Today</a>' in page, path
        assert '<a class="nav-link" href="/trends">Trends</a>' in page, path
        assert (
            '<a class="nav-link on" href="/admin/" aria-current="page">Admin</a>'
            in page
        ), path


def _tabs(page: str) -> list[tuple[str, bool]]:
    """The admin tabs a page draws: each label, and whether it is the marked one."""
    row = page.split('<nav class="toggle tabs" aria-label="Admin">', 1)[1]
    row = row.split("</nav>", 1)[0]
    return [
        (label, cls == "on")
        for cls, label in re.findall(
            r'<a class="(on)?" href="[^"]*"[^>]*>([^<]*)</a>', row
        )
    ]


async def test_every_admin_page_draws_the_same_tabs_with_its_own_marked(
    admin: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    device_id, _ = await display(admin, db)
    marked = {
        "/admin/": "Displays",
        f"/admin/devices/{device_id}": "Displays",
        "/admin/devices/claim": "Claim",
        "/admin/firmware": "Firmware",
        "/admin/database": "Database",
        f"/admin/devices/{device_id}/edit": "Displays",
        "/admin/playlists": "Playlists",
        "/admin/playlists/new": "Playlists",
        "/admin/install": "USB",
        "/admin/components": "Components",
        "/account/password": "Password",
    }
    for path, tab in marked.items():
        page = (await admin.get(path)).text
        tabs = _tabs(page)
        assert [label for label, _ in tabs] == [
            "Displays",
            "Playlists",
            "USB",
            "Claim",
            "Firmware",
            "Database",
            "Components",
            "Password",
        ], path
        assert [label for label, on in tabs if on] == [tab], path
        # The layout draws the account and sign-out; no page adds links of its own.
        assert page.count('action="/logout"') == 1, path
        assert '<span class="dim account">deskadmin</span>' in page, path
        assert "All displays" not in page, path
        assert "Install a display</a>" not in page, path
