"""The admin's pages and actions against what changes under them (a session that ends, a display
that sets itself, a server that loses its InfluxDB), and the USB install."""

import re
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.services.core import device_core_service
from app.services.core.install_core_service import LXCFG_MAGIC
from app.web.session_gate import SESSION_COOKIE
from tests.conftest import signed_in_client
from tests.store_rows import job_ran
from tests.test_admin_device import (
    API,
    FACTORY,
    NEW,
    config,
    display,
    input_value,
    settings_form,
)
from tests.test_firmware import build

INSTALL = f"/admin/install/d1001/{NEW}"
BLOCK = "/admin/install/lxcfg.bin"
STATIC_JS = Path(__file__).resolve().parent.parent / "app" / "static" / "js"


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
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        client.base_url = httpx.URL("https://localhost")
        yield client


# ---- the installer's part downloads once the session has ended -------------------------------


async def test_signed_in_the_installer_gets_the_two_images(
    admin: httpx.AsyncClient, firmware_dir: Path
) -> None:
    build(firmware_dir, NEW, factory=FACTORY)
    factory = await admin.get(f"{INSTALL}/firmware.factory.bin")
    block = await admin.get(BLOCK)
    # 200 with no redirect: the installer's page refuses one.
    assert factory.status_code == 200 and factory.content == FACTORY
    assert block.status_code == 200 and block.content.startswith(LXCFG_MAGIC)


@pytest.mark.parametrize("part", [f"{INSTALL}/firmware.factory.bin", BLOCK])
async def test_a_session_ended_under_the_open_installer_never_flashes_the_login_page(
    admin: httpx.AsyncClient, firmware_dir: Path, part: str
) -> None:
    """The installer's pop-up reads the manifest when it opens and the parts when the admin
    confirms. A session that ended in between answers a part with a redirect to the sign-in page,
    whose 200 the installer would write to the flash: the page's script makes every request for
    an install file refuse a redirect, before the installer can send one."""
    build(firmware_dir, NEW, factory=FACTORY)
    page = (await admin.get("/admin/install")).text
    admin.cookies.delete(SESSION_COOKIE)
    answer = await admin.get(part)
    assert answer.is_redirect and part.startswith("/admin/install/")
    guard = page.index('<script type="module" src="/static/js/install-no-erase.js')
    installer = page.index("/static/js/vendor/esp-web-tools/install-button.js")
    assert guard < installer
    assert re.search(r'<p role="alert"[^>]* data-install-refused hidden></p>', page)
    script = (STATIC_JS / "install-no-erase.js").read_text()
    # Every install file is under the page's own address, /admin/install.
    assert (
        'const INSTALL_FILES = `${location.pathname.replace(/\\/$/, "")}/`;' in script
    )
    wrapped = script[script.index("window.fetch = async (resource, options)") :]
    assert 'plainFetch(resource, { ...options, redirect: "error" })' in wrapped
    assert "throw new Error(NOT_DOWNLOADED)" in wrapped
    assert "Your sign-in has ended" in script and "sign in again" in script


def test_the_installer_downloads_every_part_before_it_erases_and_shows_why_one_failed() -> (
    None
):
    """What the page's script counts on in the vendored installer: a part is read with the page's
    fetch, a failed one ends the install with its message, and only then does it erase."""
    (dialog,) = (STATIC_JS / "vendor" / "esp-web-tools").glob("install-dialog-*.js")
    vendored = dialog.read_text()
    fetched = vendored.index("i=await fetch(t);if(!i.ok)throw")
    failed = vendored.index(
        'n({state:"error",message:e.message,details:{error:"failed_firmware_download"'
    )
    assert fetched < failed < vendored.index("await d.eraseFlash()", fetched)
    assert ".label=${this._installState.message}" in vendored


# ---- the address written into a display ------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"host": "evil.example"},
        {"host": "localhost@evil.example"},
        {"host": "evil.example#localhost"},
        {"host": "localhost/.evil.example"},
        {"host": "localhost:443@evil.example"},
        {"host": "localhost:x.evil.example"},
        {"host": "localhost", "x-forwarded-host": "evil.example"},
        {"host": "localhost", "forwarded": "host=evil.example"},
        {"host": "localhost", "x-forwarded-prefix": "//evil.example"},
    ],
)
async def test_a_forged_host_never_reaches_the_install_block(
    admin: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    answer = await admin.get(BLOCK, headers=headers)
    assert b"evil" not in answer.content or answer.status_code >= 400, answer.content[
        :80
    ]


# ---- what a display's key can plant ----------------------------------------------------------


async def test_a_displays_worst_report_leaves_every_admin_page_open(
    admin: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path
) -> None:
    device_id, auth = await display(admin, db)
    big = 2**63 - 1
    markup = "<script>x</script>'\"><img src=x>{{7*7}}"
    sent = await admin.post(
        f"{API}/{device_id}/telemetry",
        headers=auth,
        json={
            "firmware_version": markup,
            "free_heap_bytes": big,
            "min_heap_bytes": big,
            "uptime_seconds": big,
            "wake_reason": "'\"><b>",
            "current_page": "clock",
            "errors": [{"code": markup, "detail": markup}, {"code": "", "detail": ""}],
        },
    )
    assert sent.status_code == 200, sent.text
    for url in (
        "/admin/",
        f"/admin/?claimed={device_id}",
        "/admin/firmware",
        f"/admin/devices/{device_id}",
        f"/admin/devices/{device_id}/edit",
    ):
        page = await admin.get(url)
        assert page.status_code == 200, url
        assert "<script>x" not in page.text and "<img src=x" not in page.text, url


# ---- edits that undo something silently ------------------------------------------------------


async def test_control_a_gear_panel_change_is_kept(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    changed = await admin.patch(
        f"{API}/{device_id}/settings", headers=auth, json={"brightness": {"day": 33}}
    )
    assert changed.status_code == 200, changed.text
    read = (await config(admin, device_id, auth)).json()["data"]
    assert read["brightness"]["day"] == 33


async def _edit_form(admin: httpx.AsyncClient, device_id: str) -> dict[str, str]:
    """The display's edit form as its page sends it with nothing changed (a new display's
    values), with what the page was drawn with."""
    page = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    drawn = re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', page)
    return settings_form() | dict(drawn)


PANEL = {
    "brightness": {"day": 33, "night": 4},
    "theme": {"pack": "fjord", "scheme": "light"},
}


async def test_an_edit_page_opened_before_a_gear_panel_change_does_not_undo_it(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The edit page is open; brightness and theme are set on the display itself; the page is
    then saved with the name and the night brightness changed."""
    device_id, auth = await display(admin, db)
    form = await _edit_form(admin, device_id)
    changed = await admin.patch(f"{API}/{device_id}/settings", headers=auth, json=PANEL)
    assert changed.status_code == 200, changed.text
    form |= {"name": "kitchen", "brightness_night": "9"}
    saved = await admin.post(f"/admin/devices/{device_id}", data=form)
    assert saved.status_code == 303, saved.text[:300]
    read = (await config(admin, device_id, auth)).json()["data"]
    assert read["name"] == "kitchen"
    assert (read["brightness"]["day"], read["brightness"]["night"]) == (33, 9)
    assert read["theme"] == PANEL["theme"]


async def test_a_refused_edit_still_knows_what_the_page_was_drawn_with(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """A save refused for its name draws the page again: the brightness the admin typed there is
    written by the next save, and the theme the display set meanwhile is kept."""
    device_id, auth = await display(admin, db)
    form = await _edit_form(admin, device_id)
    await admin.patch(f"{API}/{device_id}/settings", headers=auth, json=PANEL)
    form |= {"name": "\u200d", "brightness_day": "55"}
    refused = await admin.post(f"/admin/devices/{device_id}", data=form)
    assert refused.status_code == 422
    drawn = dict(
        re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', refused.text)
    )
    assert drawn["drawn_brightness_day"] == "80"
    saved = await admin.post(
        f"/admin/devices/{device_id}",
        data=settings_form(brightness_day="55") | drawn,
    )
    assert saved.status_code == 303
    read = (await config(admin, device_id, auth)).json()["data"]
    assert read["brightness"]["day"] == 55 and read["brightness"]["night"] == 4
    assert read["theme"] == PANEL["theme"]


async def test_a_form_without_the_drawn_values_writes_what_it_holds(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await admin.patch(f"{API}/{device_id}/settings", headers=auth, json=PANEL)
    await admin.post(f"/admin/devices/{device_id}", data=settings_form())
    read = (await config(admin, device_id, auth)).json()["data"]
    assert read["brightness"]["day"] == 80
    assert read["theme"] == {"pack": "ember", "scheme": "dark"}


async def _hosts_playlist(admin: httpx.AsyncClient) -> str:
    made = await admin.post(
        "/admin/playlists",
        data={
            "name": "wall",
            "page": ["hosts", "clock"],
            "show_for_hosts": "77",
            "rotate_seconds": "30",
        },
    )
    assert made.status_code == 303, made.text[:500]
    return made.headers["location"].partition("?")[0]


async def _posted(admin: httpx.AsyncClient, url: str) -> dict[str, str | list[str]]:
    """The playlist's form as its page sends it with nothing changed."""
    rows = (await admin.get(url)).text.partition("data-spare")[0]
    pages = re.findall(r'name="page" value="([a-z]+)"', rows)
    times = {
        name: input_value(rows, name)
        for page in pages
        for name in (f"show_for_{page}", f"seconds_{page}")
    }
    return {"name": "wall", "page": pages, "rotate_seconds": "30", **times}


async def test_control_a_playlists_hosts_screen_is_on_its_page(
    admin: httpx.AsyncClient,
) -> None:
    url = await _hosts_playlist(admin)
    page = (await admin.get(url)).text
    assert (await _posted(admin, url))["page"] == ["hosts", "clock"]
    assert "Kept in the playlist, but not shown" not in page


async def test_a_playlist_saved_while_no_influxdb_is_set_keeps_its_hosts_screen(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """INFLUX__* unset for a while (it is optional): the playlist's page keeps the hosts screen
    in its place, with its times, and says why no display shows it."""
    url = await _hosts_playlist(admin)
    before = await _posted(admin, url)
    with monkeypatch.context() as without:
        without.setattr(settings, "influx", None)
        page = (await admin.get(url)).text
        assert page.count("Kept in the playlist, but not shown") == 1
        assert "InfluxDB" in page
        saved = await admin.post(url, data=await _posted(admin, url))
        assert saved.status_code == 303, saved.text[:300]
    after = await _posted(admin, url)
    assert after == before
    assert after["page"] == ["hosts", "clock"] and after["show_for_hosts"] == "77"


# ---- names drawn as nothing ------------------------------------------------------------------


async def test_control_a_name_of_spaces_is_refused(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    made = await admin.post(
        "/admin/playlists", data={"name": "  ", "page": "clock", "rotate_seconds": "30"}
    )
    assert made.status_code == 422


@pytest.mark.parametrize(
    "name",
    ["\u200d", "\ufe0f \u200d", "\u3164", "\u2800", "\u115f\u1160", "\u034f", "\u0301"],
)
async def test_a_name_that_draws_nothing_is_refused(
    admin: httpx.AsyncClient, db: AsyncSession, name: str
) -> None:
    made = await admin.post(
        "/admin/playlists", data={"name": name, "page": "clock", "rotate_seconds": "30"}
    )
    assert made.status_code == 422, made.headers.get("location")
    device_id, _ = await display(admin, db)
    saved = await admin.post(
        f"/admin/devices/{device_id}", data=settings_form(name=name)
    )
    assert saved.status_code == 422, saved.headers.get("location")


@pytest.mark.parametrize("name", ["7", "?", "\u6771", "\U0001f5a5\ufe0f", "e\u0301"])
def test_a_name_with_one_visible_character_is_taken(name: str) -> None:
    assert device_core_service.is_device_name(name)


# ---- the Database page -----------------------------------------------------------------------


async def test_control_the_database_page_opens(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    await job_ran(
        db, next_start="2026-12-23 06:00+00", last_success="2026-12-22 06:00+00"
    )
    assert (await admin.get("/admin/database")).status_code == 200


async def test_the_database_page_opens_with_a_job_put_off_for_good(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """TimescaleDB's documented pause: alter_job(id, next_start => 'infinity')."""
    await job_ran(db, next_start="infinity", last_success="2026-12-22 06:00+00")
    assert (await admin.get("/admin/database")).status_code == 200
