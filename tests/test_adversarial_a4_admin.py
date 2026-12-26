"""The admin's edit pages with an older copy open, names that look alike, playlists whose screens
the server cannot fill, the USB page beside a build with no USB image, the
Database page on a store missing its rollup, and a temporary password. Each has a control."""

import re
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.crud import playlist_crud
from app.models.device_model import DevicePlaylist
from app.models.user_model import User
from app.services.core.database_core_service import DatabaseCoreService
from app.services.core.device_core_service import SETTINGS_FIELDS
from app.web.session_gate import SESSION_COOKIE
from tests.conftest import ADMIN_LOGIN, signed_in_client
from tests.store_rows import cost, event, insert
from tests.test_admin_device import (
    API,
    FACTORY,
    NEW,
    config,
    display,
    playlist_form,
    settings_form,
)
from tests.test_firmware import build

OLD = "2026.12.4+aaaaaaa"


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


async def _edit_form(admin: httpx.AsyncClient, device_id: str) -> dict[str, str]:
    """A new display's edit form as its page sends it with nothing changed."""
    page = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    drawn = re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', page)
    assert len(drawn) == len(SETTINGS_FIELDS)
    return settings_form() | dict(drawn)


# ---- an edit page opened before another save ------------------------------------------------


@pytest.mark.parametrize("reopened", [True, False], ids=["control-reopened", "old-tab"])
async def test_an_older_edit_tab_does_not_undo_another_tabs_save(
    admin: httpx.AsyncClient, db: AsyncSession, reopened: bool
) -> None:
    """Auto-update is turned off and the clock set to 24-hour in one tab; a tab opened before it
    then saves only a new name."""
    device_id, auth = await display(admin, db)
    old = await _edit_form(admin, device_id)
    other = old | {"time_format": "24h"}
    del other["auto_update"]
    assert (
        await admin.post(f"/admin/devices/{device_id}", data=other)
    ).status_code == 303
    form = (other if reopened else old) | {"name": "kitchen"}
    assert (
        await admin.post(f"/admin/devices/{device_id}", data=form)
    ).status_code == 303
    read = (await config(admin, device_id, auth)).json()["data"]
    page = (await admin.get(f"/admin/devices/{device_id}")).text
    assert read["name"] == "kitchen"
    assert read["time_format"] == "24h"
    assert "Auto-update off" in page or ">Off</dd>" in page


# What another tab saves of each field; "" unticks a box.
OTHER_VALUES = {
    "name": "kitchen",
    "time_format": "24h",
    "brightness_day": "55",
    "brightness_night": "9",
    "night_start_hour": "21",
    "night_end_hour": "6",
    "night_mode": "off",
    "clock_flip": "1",
    "theme_pack": "fjord",
    "theme_scheme": "light",
    "auto_update": "",
}


def _posted(form: dict[str, str]) -> dict[str, str]:
    """The form as a browser posts it: an unticked box is not sent."""
    boxes = ("clock_flip", "auto_update")
    return {k: v for k, v in form.items() if v or k not in boxes}


async def _drawn(admin: httpx.AsyncClient, device_id: str) -> dict[str, str]:
    page = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    return dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', page))


@pytest.mark.parametrize("field", list(OTHER_VALUES))
async def test_every_field_another_tab_saved_is_kept(
    admin: httpx.AsyncClient, db: AsyncSession, field: str
) -> None:
    device_id, _ = await display(admin, db)
    drawn = await _drawn(admin, device_id)
    old = {k.removeprefix("drawn_"): v for k, v in drawn.items()} | drawn
    other = "night_end_hour" if field == "brightness_day" else "brightness_day"
    for change in ({field: OTHER_VALUES[field]}, {other: "3"}):
        saved = await admin.post(
            f"/admin/devices/{device_id}", data=_posted(old | change)
        )
        assert saved.status_code == 303, saved.text[:300]
    now = await _drawn(admin, device_id)
    assert (now[f"drawn_{field}"], now[f"drawn_{other}"]) == (OTHER_VALUES[field], "3")


@pytest.mark.parametrize("field", list(OTHER_VALUES))
async def test_a_form_without_what_it_was_drawn_with_writes_every_field(
    admin: httpx.AsyncClient, db: AsyncSession, field: str
) -> None:
    device_id, _ = await display(admin, db)
    form = settings_form(night_mode="dim", clock_flip="") | {field: OTHER_VALUES[field]}
    saved = await admin.post(f"/admin/devices/{device_id}", data=_posted(form))
    assert saved.status_code == 303
    assert (await _drawn(admin, device_id))[f"drawn_{field}"] == OTHER_VALUES[field]


async def test_the_edit_page_gone_back_to_is_read_again(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """80 is changed to 55 and saved; the page the browser kept still holds "drawn at 80", so 80
    put back on it would read as unchanged. The page reloads when it is shown from that cache."""
    device_id, _ = await display(admin, db)
    page = (await admin.get(f"/admin/devices/{device_id}/edit")).text
    src = re.search(r'src="(/static/js/fresh-on-return\.js)', page)
    assert src
    script = (await admin.get(src.group(1))).text
    assert re.search(
        r'addEventListener\("pageshow",.*event\.persisted\).*location\.reload\(\)',
        script,
        re.S,
    )


# ---- names a page draws alike ----------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "Standard screens\u200d",
        "Standard screens\u034f",
        "Standard screens\ufe00",
        "Standard screens\U000e0100",
        "Standard\u3164screens",
    ],
    ids=["control-joiner", "grapheme-joiner", "vs1", "vs17", "hangul-filler"],
)
async def test_no_playlist_is_drawn_as_the_standard_screens(
    admin: httpx.AsyncClient, name: str
) -> None:
    made = await admin.post("/admin/playlists", data=playlist_form(["now"], name=name))
    assert made.status_code == 422, made.headers.get("location")


@pytest.mark.parametrize(
    "second",
    ["wall one", "wall  one", "wall one\u200d", "wall\u3164one"],
    ids=["control-same", "two-spaces", "joiner", "hangul-filler"],
)
async def test_no_two_playlists_are_drawn_alike(
    admin: httpx.AsyncClient, second: str
) -> None:
    first = await admin.post(
        "/admin/playlists", data=playlist_form(["now"], name="wall one")
    )
    assert first.status_code == 303
    made = await admin.post(
        "/admin/playlists", data=playlist_form(["clock"], name=second)
    )
    assert made.status_code == 422, made.headers.get("location")


async def test_a_playlist_is_renamed_only_to_a_name_that_reads_as_no_other(
    admin: httpx.AsyncClient,
) -> None:
    """A name in other capitals reads as another; a playlist keeps its own name on a save."""
    for name in ("wall one", "Wall One"):
        made = await admin.post(
            "/admin/playlists", data=playlist_form(["now"], name=name)
        )
        assert made.status_code == 303, name
    url = made.headers["location"].partition("?")[0]
    for name, status in (("Wall One", 303), ("Wall  One", 303), ("wall  one", 422)):
        saved = await admin.post(url, data=playlist_form(["clock"], name=name))
        assert saved.status_code == status, name


# ---- a playlist whose screens cannot be filled ------------------------------------------------


@pytest.mark.parametrize("influx", [True, False], ids=["control-influx", "no-influx"])
@pytest.mark.parametrize("pages", [["hosts", "clock"], ["hosts"]], ids=["two", "one"])
async def test_the_list_counts_the_screens_the_playlist_holds(
    admin: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    influx: bool,
    pages: list[str],
) -> None:
    made = await admin.post("/admin/playlists", data=playlist_form(pages, name="wall"))
    assert made.status_code == 303
    if not influx:
        monkeypatch.setattr(settings, "influx", None)
    listed = (await admin.get("/admin/playlists")).text
    counts = re.findall(r"(\d+) screens?\b", listed)
    assert counts == [str(len(pages))]


# ---- the USB page and the firmware folder ------------------------------------------------------


@pytest.mark.parametrize("newest_has_one", [True, False], ids=["control", "ota-only"])
async def test_the_usb_page_flashes_the_newest_build_that_has_a_usb_image(
    admin: httpx.AsyncClient, firmware_dir: Path, newest_has_one: bool
) -> None:
    """docs/ADMIN.md: "It flashes the newest build in the server's firmware folder that has a
    USB image"."""
    build(firmware_dir, OLD, factory=FACTORY, mtime=1_700_000_000)
    build(firmware_dir, NEW, factory=FACTORY if newest_has_one else None)
    page = (await admin.get("/admin/install")).text
    assert "No firmware with a USB image is in the server" not in page
    shown = NEW if newest_has_one else OLD
    assert shown in page
    files = f"/admin/install/d1001/{shown}"
    manifest = await admin.get(f"{files}/manifest.json")
    assert manifest.json()["version"] == shown
    assert (await admin.get(f"{files}/firmware.factory.bin")).content == FACTORY
    other = OLD if newest_has_one else NEW
    assert (
        await admin.get(f"/admin/install/d1001/{other}/manifest.json")
    ).status_code == 404


# ---- odd addresses and forms --------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        f"/admin/devices/{uuid.UUID(int=1)}",
        "/admin/devices/not-a-display",
        "/admin/devices/not-a-display/edit",
        "/admin/playlists/not-a-playlist",
    ],
    ids=["control-unknown-id", "display", "edit", "playlist"],
)
async def test_an_address_naming_nothing_is_not_found(
    admin: httpx.AsyncClient, path: str
) -> None:
    answer = await admin.get(path, headers={"accept": "text/html"})
    assert answer.status_code == 404, answer.text[:200]


@pytest.mark.parametrize("length", [64, 65], ids=["control-64", "65"])
async def test_a_long_claim_code_shows_the_claim_page(
    admin: httpx.AsyncClient, length: int
) -> None:
    answer = await admin.post(
        "/admin/devices/claim/verify",
        data={"claim_code": "A" * length},
        headers={"accept": "text/html"},
    )
    assert answer.status_code == 422
    assert "Enter the 6-character code" in answer.text, answer.text[:200]


@pytest.mark.parametrize("given", ["porch", ""], ids=["control-renamed", "cleared"])
async def test_a_name_cleared_while_claiming_again_is_not_kept(
    admin: httpx.AsyncClient, db: AsyncSession, given: str
) -> None:
    """Step 2 shows a display that registered again with its name; the admin changes it."""
    device_id, _ = await display(admin, db)
    again = await admin.post(
        f"{API}/register",
        json={
            "mac_address": "70:B8:F6:D0:00:01",
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    key = again.json()["data"]
    claimed = await admin.post(
        "/admin/devices/claim", data={"claim_code": key["claim_code"], "name": given}
    )
    assert claimed.status_code == 303
    auth = {"Authorization": f"Bearer {key['api_key']}"}
    read = (await config(admin, device_id, auth)).json()["data"]
    assert read["name"] == (given or None)


# ---- the Database page on a store with a part missing -------------------------------------------


@pytest.mark.parametrize("rollup", [True, False], ids=["control", "no-rollup"])
async def test_the_database_page_opens_with_no_rollup(
    admin: httpx.AsyncClient, db: AsyncSession, rollup: bool
) -> None:
    if not rollup:
        await db.execute(text("DROP MATERIALIZED VIEW claude_event_daily CASCADE"))
    await insert(db, event("user_prompt", datetime.now(UTC) - timedelta(minutes=1)))
    page = await admin.get("/admin/database")
    assert page.status_code == 200
    assert ("daily rollup (claude_event_daily) is missing" in page.text) is not rollup
    health = await DatabaseCoreService(db).health(datetime.now(UTC))
    assert sum(d.events for d in health.days) == 1


# ---- a temporary password -----------------------------------------------------------------------


@pytest.mark.parametrize("temporary", [False, True], ids=["control-own", "temporary"])
async def test_a_temporary_password_opens_and_changes_nothing_in_the_admin(
    admin: httpx.AsyncClient, db: AsyncSession, firmware_dir: Path, temporary: bool
) -> None:
    build(firmware_dir, NEW, factory=FACTORY)
    device_id, auth = await display(admin, db)
    login, password = ADMIN_LOGIN
    await db.execute(update(User).values(must_change_password=temporary))
    admin.cookies.clear()
    signed = await admin.post("/login", data={"login": login, "password": password})
    token = signed.cookies.get(SESSION_COOKIE)
    assert token
    admin.cookies.clear()
    admin.cookies.set(SESSION_COOKIE, token)
    asked = 0
    for method, path in [
        ("GET", "/admin/"),
        ("GET", "/admin/database"),
        ("GET", "/admin/firmware"),
        ("GET", "/admin/install"),
        ("GET", "/admin/install/lxcfg.bin"),
        ("GET", f"/admin/install/d1001/{NEW}/manifest.json"),
        ("GET", f"/admin/install/d1001/{NEW}/firmware.factory.bin"),
        ("GET", "/admin/devices/claim/ABC234"),
        ("GET", f"/admin/devices/{device_id}"),
        ("GET", f"/admin/devices/{device_id}/edit"),
        ("GET", "/admin/playlists"),
        ("GET", "/admin/playlists/new"),
        ("POST", "/admin/playlists"),
        ("POST", f"/admin/devices/{device_id}"),
        ("POST", f"/admin/devices/{device_id}/disable"),
        ("POST", f"/admin/devices/{device_id}/enable"),
        ("POST", f"/admin/devices/{device_id}/key"),
        ("POST", f"/admin/devices/{device_id}/delete"),
    ]:
        data = {"confirmed": "1"} if method == "POST" else None
        answer = await admin.request(method, path, data=data)
        # The gate sends a page to the change form and refuses a write.
        held = (
            answer.headers.get("location") == "/account/password"
            or answer.status_code == 403
        )
        assert held is temporary, (method, path, answer.status_code)
        asked += 1
    assert asked == 18
    status = (await config(admin, device_id, auth)).status_code
    assert status == (200 if temporary else 401)


# ---- forms with a field missing, out of range, repeated or in an odd encoding --------------------


@pytest.mark.parametrize(
    "missing", ["brightness_day", "time_format", "night_mode", "name"]
)
async def test_a_setting_the_form_does_not_carry_is_kept(
    admin: httpx.AsyncClient, db: AsyncSession, missing: str
) -> None:
    """A form with no day brightness is refused, and changes nothing either."""
    device_id, auth = await display(admin, db)
    full = settings_form(time_format="24h", night_mode="off")
    assert (
        await admin.post(f"/admin/devices/{device_id}", data=full)
    ).status_code == 303
    del full[missing]
    saved = await admin.post(f"/admin/devices/{device_id}", data=full)
    read = (await config(admin, device_id, auth)).json()["data"]
    kept = (read["time_format"], read["night_mode"], read["name"])
    assert kept == ("24h", "off", "desk")
    assert saved.status_code == (422 if missing == "brightness_day" else 303)


@pytest.mark.parametrize("typed", ["bright", "101"], ids=["control-text", "101"])
async def test_a_refused_brightness_says_which_field(
    admin: httpx.AsyncClient, db: AsyncSession, typed: str
) -> None:
    device_id, _ = await display(admin, db)
    saved = await admin.post(
        f"/admin/devices/{device_id}", data=settings_form(brightness_day=typed)
    )
    assert saved.status_code == 422
    alerts = re.findall(r'<p role="alert"[^>]*>([^<]*)</p>', saved.text)
    assert len(alerts) == 1 and "Day brightness" in alerts[0], alerts


@pytest.mark.parametrize("fields", [10, 200_000], ids=["control", "200k"])
async def test_a_form_of_many_fields_is_answered_soon(
    admin: httpx.AsyncClient, fields: int
) -> None:
    started = time.monotonic()
    answer = await admin.post(
        "/admin/playlists",
        content="page=clock&" * fields + "name=many&rotate_seconds=30",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert answer.status_code in (303, 400)
    assert time.monotonic() - started < 10


# ---- a playlist saved in two tabs at once ----------------------------------------------------


@pytest.mark.parametrize("between", [False, True], ids=["control", "between"])
async def test_a_playlist_is_stored_whole_when_another_save_lands_during_it(
    admin: httpx.AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    between: bool,
) -> None:
    """The other save commits after this one read the playlist and before it locked it."""
    made = await admin.post(
        "/admin/playlists", data=playlist_form(["clock"], rotate_seconds="30")
    )
    url = made.headers["location"].partition("?")[0]
    locked = playlist_crud.get_for_update

    async def after_the_other(
        session: AsyncSession, playlist_id: uuid.UUID
    ) -> DevicePlaylist | None:
        if between:
            await session.execute(
                text("UPDATE device_playlist SET rotate_seconds = 60 WHERE id = :id"),
                {"id": playlist_id},
            )
        return await locked(session, playlist_id)

    monkeypatch.setattr(playlist_crud, "get_for_update", after_the_other)
    saved = await admin.post(url, data=playlist_form(["now"], rotate_seconds="30"))
    assert saved.status_code == 303
    row = (
        await db.execute(text("SELECT rotate_seconds, pages FROM device_playlist"))
    ).one()
    assert tuple(row) == (30, ["now"])


# ---- the growth of a store whose first rows came in the evening -------------------------------


@pytest.mark.parametrize("hour", [12, 20], ids=["control-noon", "evening"])
async def test_the_first_days_bytes_are_counted(
    admin: httpx.AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    hour: int,
) -> None:
    """A store's first point on a Wednesday: chunks start on Thursday 00:00 UTC, which is
    Wednesday 18:00 in Chicago."""
    wednesday = datetime(2026, 12, 2, hour, tzinfo=ZoneInfo("America/Chicago"))
    await insert(db, cost(wednesday, 1.0))
    health = await DatabaseCoreService(db).health(
        wednesday.astimezone(UTC) + timedelta(minutes=30)
    )
    today = health.days[0]
    assert today.metrics == 1
    assert today.metric_bytes > 0


# ---- a display's worst reports, after the first one ----------------------------------------------


async def test_a_displays_odd_readings_leave_its_page_open(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    bodies = [
        '{"battery_voltage": NaN, "wifi_rssi": -0}',
        '{"battery_voltage": 1e999, "uptime_seconds": 1' + "0" * 400 + "}",
        '{"firmware_version": "\\u202e\\u2066x", "errors": [{"code": "\\u202e", "at": "0001-01-01T00:00:00Z"}]}',
        '{"errors": [{"code": "", "detail": "' + "W" * 200 + '", "at": null}]}',
    ]
    taken = []
    for body in bodies:
        sent = await admin.post(
            f"{API}/{device_id}/telemetry",
            headers=auth | {"content-type": "application/json"},
            content=body,
        )
        taken.append(sent.status_code)
        for url in ("/admin/", "/admin/firmware", f"/admin/devices/{device_id}"):
            assert (await admin.get(url)).status_code == 200, (url, body[:80])
    assert taken.count(200) >= 2 and set(taken) <= {200, 422}, taken
