"""The admin's edit form as a browser posts it (every pair of settings from two tabs, a refused save
shown again, a playlist or a theme pack gone meanwhile), names with emoji, addresses that name
nothing on every admin route, and the way back from a claim form after signing in again. Each has a
control."""

import itertools
import uuid
from collections.abc import AsyncIterator, Iterator
from html.parser import HTMLParser
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.models.device_model import DevicePlaylist
from app.web.session_gate import SESSION_COOKIE
from tests.conftest import ADMIN_LOGIN, signed_in_client
from tests.test_admin_device import FACTORY, NEW, display, playlist_form, playlist_id_of
from tests.test_firmware import build


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        client.base_url = httpx.URL("https://localhost")
        yield client


class _Form(HTMLParser):
    """The fields a browser posts for a page's one form with nothing touched: a select with no
    selected option posts its first, an unticked box or radio posts nothing."""

    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, str] = {}
        self._select: str | None = None
        self._first = True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        name, value = a.get("name"), a.get("value") or ""
        if tag == "select" and name:
            self._select, self._first = name, True
        elif tag == "option" and self._select:
            if self._first or "selected" in a:
                self.fields[self._select] = value
            self._first = False
        elif tag == "input" and name:
            if a.get("type") in ("checkbox", "radio") and "checked" not in a:
                return
            self.fields[name] = value

    def handle_endtag(self, tag: str) -> None:
        if tag == "select":
            self._select = None


def _browser_form(page: str) -> dict[str, str]:
    """The fields of the page's own form: the one inside its content (the top bar has one too)."""
    form = _Form()
    content = page[page.index('<div class="page gap-4">') :]
    form.feed(content[content.index('<form method="post"') :].split("</form>")[0])
    return form.fields


async def _open(admin: httpx.AsyncClient, device_id: str) -> dict[str, str]:
    page = await admin.get(f"/admin/devices/{device_id}/edit")
    assert page.status_code == 200
    return _browser_form(page.text)


def _with(form: dict[str, str], change: dict[str, str]) -> dict[str, str]:
    """The form with `change`; "" on a checkbox unticks it."""
    boxes = ("clock_flip", "auto_update")
    return {k: v for k, v in (form | change).items() if v or k not in boxes}


async def _stored(db: AsyncSession, device_id: str) -> dict[str, str]:
    row = (
        (
            await db.execute(
                text("SELECT * FROM device WHERE id = :id"),
                {"id": uuid.UUID(device_id)},
            )
        )
        .mappings()
        .one()
    )
    return {
        k: ("1" if v else "") if isinstance(v, bool) else "" if v is None else str(v)
        for k, v in row.items()
    }


async def _playlist(admin: httpx.AsyncClient, name: str) -> str:
    made = await admin.post("/admin/playlists", data=playlist_form(["now"], name=name))
    assert made.status_code == 303, made.text[:300]
    return playlist_id_of(made.headers["location"])


# ---- the twelve settings, two tabs --------------------------------------------------------------


async def test_every_pair_of_settings_from_two_tabs_is_kept(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    changes = {
        "name": ("kitchen", "desk"),
        "playlist_id": (await _playlist(admin, "wall"), ""),
        "time_format": ("24h", "12h"),
        "brightness_day": ("55", "80"),
        "brightness_night": ("9", "20"),
        "night_start_hour": ("21", "22"),
        "night_end_hour": ("6", "7"),
        "night_mode": ("off", "dim"),
        "clock_flip": ("1", ""),
        "theme_pack": ("fjord", "ember"),
        "theme_scheme": ("light", "dark"),
        "auto_update": ("", "1"),
    }
    url = f"/admin/devices/{device_id}"
    wrong = []
    for a, b in itertools.permutations(changes, 2):
        before = await _stored(db, device_id)
        old = await _open(admin, device_id)
        want = {}
        for k in (a, b):
            new = next(v for v in changes[k] if v != before[k])
            want[k] = new
            saved = await admin.post(url, data=_with(old, {k: new}))
            assert saved.status_code == 303, saved.text[:300]
        now = await _stored(db, device_id)
        expected = {k: want.get(k, before[k]) for k in changes}
        if {k: now[k] for k in changes} != expected:
            wrong.append((a, b))
    assert not wrong


async def test_a_form_of_the_released_version_writes_what_it_shows(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """It carries four drawn values: the brightness and the theme."""
    device_id, _ = await display(admin, db)
    kept = ("brightness_day", "brightness_night", "theme_pack", "theme_scheme")
    old = {
        k: v
        for k, v in (await _open(admin, device_id)).items()
        if not k.startswith("drawn_") or k.removeprefix("drawn_") in kept
    }
    await db.execute(text("UPDATE device SET brightness_day = 33"))
    saved = await admin.post(
        f"/admin/devices/{device_id}",
        data=_with(old, {"auto_update": "", "time_format": "24h"}),
    )
    assert saved.status_code == 303
    now = await _stored(db, device_id)
    assert (now["auto_update"], now["time_format"], now["brightness_day"]) == (
        "",
        "24h",
        "33",
    )


async def test_the_gear_panel_is_kept_through_a_refused_save(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    url = f"/admin/devices/{device_id}"
    old = await _open(admin, device_id)
    await db.execute(
        text("UPDATE device SET brightness_day = 33, theme_pack = 'fjord'")
    )
    refused = await admin.post(
        url, data=_with(old, {"brightness_night": "101", "auto_update": ""})
    )
    assert refused.status_code == 422
    again = _browser_form(refused.text)
    assert "auto_update" not in again
    saved = await admin.post(url, data=again | {"brightness_night": "11"})
    assert saved.status_code == 303
    now = await _stored(db, device_id)
    assert [
        now[k]
        for k in ("brightness_day", "brightness_night", "theme_pack", "auto_update")
    ] == ["33", "11", "fjord", ""]


async def test_a_theme_pack_removed_since_leaves_the_page_saving(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    url = f"/admin/devices/{device_id}"
    await db.execute(text("UPDATE device SET theme_pack = 'gone'"))
    form = await _open(admin, device_id)
    assert (await admin.post(url, data=form | {"name": "one"})).status_code == 303
    # A tab from before the pack went posts its name still.
    old = form | {"theme_pack": "gone", "drawn_theme_pack": "gone"}
    refused = await admin.post(url, data=old | {"brightness_day": "101"})
    again = _browser_form(refused.text)
    assert "theme_pack" not in again
    saved = await admin.post(url, data=again | {"brightness_day": "44", "name": "two"})
    assert saved.status_code == 303, saved.text[:300]
    now = await _stored(db, device_id)
    assert (now["name"], now["brightness_day"]) == ("two", "44")


@pytest.mark.parametrize("deleted", [False, True], ids=["control-kept", "deleted"])
async def test_a_refused_save_keeps_the_playlist_another_tab_chose(
    admin: httpx.AsyncClient, db: AsyncSession, deleted: bool
) -> None:
    """Tab one shows playlist P. Tab two moves the display to Q (and deletes P). Tab one types a
    brightness of 101, is refused, types 11 and saves: it never touched the playlist."""
    device_id, _ = await display(admin, db)
    url = f"/admin/devices/{device_id}"
    first, second = await _playlist(admin, "first"), await _playlist(admin, "second")
    form = await _open(admin, device_id)
    assert (await admin.post(url, data=form | {"playlist_id": first})).is_redirect
    tab_one = await _open(admin, device_id)
    assert (await admin.post(url, data=tab_one | {"playlist_id": second})).is_redirect
    if deleted:
        gone = await admin.post(
            f"/admin/playlists/{first}/delete", data={"confirmed": "1"}
        )
        assert gone.status_code == 303
    refused = await admin.post(url, data=tab_one | {"brightness_day": "101"})
    assert refused.status_code == 422
    again = _browser_form(refused.text)
    assert (await admin.post(url, data=again | {"brightness_day": "11"})).is_redirect
    now = await _stored(db, device_id)
    assert (now["brightness_day"], now["playlist_id"]) == ("11", second)


@pytest.mark.parametrize(
    "missing", ["theme_pack", "theme_scheme"], ids=["control-pack", "scheme"]
)
async def test_a_theme_choice_the_form_does_not_carry_is_kept(
    admin: httpx.AsyncClient, db: AsyncSession, missing: str
) -> None:
    device_id, _ = await display(admin, db)
    form = await _open(admin, device_id)
    del form[missing]
    saved = await admin.post(
        f"/admin/devices/{device_id}", data=form | {"name": "kitchen"}
    )
    assert saved.status_code == 303, _alert(saved.text)


def _alert(page: str) -> str:
    return page.partition('role="alert"')[2][:200]


# ---- names ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("kitchen", "Küche"),
        ("कार्यालय", "कार्यालया"),
        ("🏳️‍🌈", "🏳️"),
        ("👩‍💻", "👩💻"),
        ("👨‍👩‍👧", "👨👩👧"),
    ],
    ids=["control-latin", "devanagari", "flags", "technologist", "family"],
)
async def test_two_names_drawn_apart_are_both_taken(
    admin: httpx.AsyncClient, first: str, second: str
) -> None:
    for name in (first, second):
        made = await admin.post(
            "/admin/playlists", data=playlist_form(["now"], name=name)
        )
        assert made.status_code == 303, _alert(made.text)


@pytest.mark.parametrize(
    "name", ["👩\u200d💻", "wall \u2019s"], ids=["emoji", "control-quote"]
)
async def test_a_taken_name_is_said_as_it_is_drawn(
    admin: httpx.AsyncClient, name: str
) -> None:
    for again in (name, name, f"{name}\u200d"):
        made = await admin.post(
            "/admin/playlists", data=playlist_form(["now"], name=again)
        )
    assert made.status_code == 422
    assert f"a playlist is already named &#39;{name}&#39;" in made.text


async def test_look_alikes_from_before_can_be_saved_and_told_apart(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    ids = {}
    for name in ("wall one", "wall  one"):
        row = DevicePlaylist(
            id=uuid.uuid4(),
            name=name,
            pages=["now"],
            page_seconds={"now": 30},
            page_show_seconds={},
            rotate_seconds=30,
            show_countdown=True,
        )
        db.add(row)
        ids[name] = row.id
    await db.flush()
    for name, new, status in (
        ("wall one", "wall one", 303),
        ("wall  one", "wall  one", 303),
        ("wall  one", "wall one", 422),
        ("wall  one", "wall two", 303),
        ("wall  one", "wall  one", 422),
    ):
        saved = await admin.post(
            f"/admin/playlists/{ids[name]}", data=playlist_form(["clock"], name=new)
        )
        assert saved.status_code == status, (name, new)


# ---- addresses that name nothing --------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["not-an-id", "%00", "%ff", "0", "x" * 3000])
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/admin/devices/{}"),
        ("GET", "/admin/devices/{}/edit"),
        ("POST", "/admin/devices/{}"),
        ("POST", "/admin/devices/{}/enable"),
        ("POST", "/admin/devices/{}/disable"),
        ("POST", "/admin/devices/{}/key"),
        ("POST", "/admin/devices/{}/delete"),
        ("GET", "/admin/playlists/{}"),
        ("POST", "/admin/playlists/{}"),
        ("POST", "/admin/playlists/{}/delete"),
    ],
)
async def test_a_malformed_id_is_not_found_on_every_route(
    admin: httpx.AsyncClient, method: str, path: str, bad: str
) -> None:
    data = {"confirmed": "1"} if method == "POST" else None
    answer = await admin.request(method, path.format(bad), data=data)
    assert answer.status_code == 404, answer.text[:200]


@pytest.mark.parametrize("file", ["manifest.json", "firmware.factory.bin"])
@pytest.mark.parametrize(
    "build_path",
    ["d1001/2026.1.1", "d1002/2026.1.1", "d1001/.hidden", "d1001/" + "9" * 51],
    ids=["control-unknown-version", "model", "odd-version", "long-version"],
)
async def test_an_install_file_of_no_build_is_not_found(
    admin: httpx.AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build_path: str,
    file: str,
) -> None:
    monkeypatch.setattr(settings, "firmware_dir", str(tmp_path))
    build(tmp_path, NEW, factory=FACTORY)
    answer = await admin.get(f"/admin/install/{build_path}/{file}")
    assert answer.status_code == 404, answer.text[:200]


@pytest.mark.parametrize(
    "path",
    ["/admin/devices/claim", "/admin/devices/claim/verify"],
    ids=["control-claim", "verify"],
)
async def test_the_claim_forms_address_opened_as_a_page_holds_no_code(
    admin: httpx.AsyncClient, path: str
) -> None:
    """Check code pressed after the session ended: signing in leads back to the form's address
    (session gate), opened as a page. No display and no link gave a code."""
    browser = {"accept": "text/html", "sec-fetch-dest": "document"}
    admin.cookies.clear()
    pressed = await admin.post(path, data={"claim_code": "WX7K3M"}, headers=browser)
    assert pressed.status_code == 401
    again = await admin.get(path, headers=browser)
    login, password = ADMIN_LOGIN
    signed = await admin.post(
        "/login",
        data={
            "login": login,
            "password": password,
            "next_path": str(httpx.URL(again.headers["location"]).params["next_path"]),
        },
    )
    token = signed.cookies.get(SESSION_COOKIE)
    assert token
    admin.cookies.clear()
    admin.cookies.set(SESSION_COOKIE, token)
    page = await admin.get(
        signed.headers["location"], headers=browser, follow_redirects=True
    )
    assert page.status_code == 200
    assert "claim_code" in _browser_form(page.text) or page.url.path == "/"
    assert "came from a link" not in page.text and 'value="VERIFY"' not in page.text


async def test_the_claim_check_opened_as_a_page_carries_no_code(
    admin: httpx.AsyncClient,
) -> None:
    page = await admin.get("/admin/devices/claim/verify?code=WX7K3M&claim_code=WX7K3M")
    assert page.status_code == 303
    assert page.headers["location"] == "/admin/devices/claim"
    assert "WX7K3M" not in page.text


# ---- the docs and releases tabs after Back --------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"HX-Request": "true", "HX-History-Restore-Request": "true"},
    ],
    ids=["control-plain", "restore"],
)
@pytest.mark.parametrize("path", ["/docs", "/docs/api", "/releases/change-logs"])
async def test_a_page_is_whole_and_its_tabs_drawn_once(
    admin: httpx.AsyncClient, path: str, headers: dict[str, str]
) -> None:
    page = await admin.get(path, headers=headers)
    assert page.status_code == 200 and "<html" in page.text
    plain = await admin.get(path)
    assert page.text.count('class="toggle tabs"') == plain.text.count(
        'class="toggle tabs"'
    )
    assert plain.text.count('class="toggle tabs"') > 0
    assert "hx-swap-oob" not in page.text
