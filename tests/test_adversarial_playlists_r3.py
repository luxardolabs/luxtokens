"""Playlists under attack, round 3 (LUXTOKENS-77): the colour pairings the new admin pages draw
that rounds 1 and 2 did not measure (section headers on their tinted bands, the icon boxes,
stat icons, status banners, the Current badge on a screen row, the new button variants), what
the playlist and edit pages' rendered forms post, the config answer's size with the largest
playlist, and look-alikes of the standard screens' name. The author moves this file into the
suite or deletes it."""

import re
import uuid
from collections.abc import AsyncIterator, Iterator
from html.parser import HTMLParser
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.services.core.device_core_service import palettes
from tests.conftest import signed_in_client
from tests.test_admin_device import (
    STANDARD,
    config,
    display,
    playlist_form,
    playlist_id_of,
    settings_form,
    show_playlist,
)
from tests.test_adversarial_web_shell_r2 import _hex, _over, _prop, _resolve, _to_hex
from tests.test_adversarial_web_shell_r3 import ZEBRA, _sel
from tests.test_theme_packs import PACKS, contrast


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


# ---- colours ------------------------------------------------------------------------------


def _expr(sel: str, prop: str) -> str:
    """A built rule's colour, a gradient stop's position dropped."""
    return re.sub(
        r"\s+var\(--tw-gradient-(?:from|to)-position\)$", "", _prop(sel, prop)
    )


def _ratio(pack: dict[str, str], fg: str, layers: list[str]) -> tuple[float, str, str]:
    under = _hex(pack["bg"])
    for layer in layers:
        under = _over(_resolve(layer, pack), under)
    top = _to_hex(_over(_resolve(fg, pack), under))
    bottom = _to_hex(under)
    return contrast(top, bottom), top, bottom


def _failing(fg: str, layers: list[str], minimum: float) -> list[str]:
    out = []
    for key in sorted(PACKS):
        ratio, top, bottom = _ratio(PACKS[key], fg, layers)
        if ratio < minimum:
            out.append(f"{key[0]}-{key[1]} {ratio:.2f} ({top} on {bottom})")
    return out


def _bg(cls: str) -> str:
    return _expr(_sel(cls), "background-color")


def _fg(cls: str) -> str:
    return _expr(_sel(cls), "color")


def _from(cls: str) -> str:
    return _expr(_sel(cls), "--tw-gradient-from")


CARD = _bg("bg-surface-800/80")
ROW = _bg("bg-neutral-800/50")
ZEBRA_ROW = _expr(ZEBRA, "background-color")

# section_card's header band: card_section_header's `from-…/15` at its start, under the title.
HEADER_FROM = {
    "brand": "from-brand-300/15",
    "success": "from-emerald-400/15",
    "warning": "from-amber-400/15",
    "danger": "from-red-500/15",
    "neutral": "from-neutral-500/15",
}
HEADER_TO = {
    "brand": "to-brand-400/5",
    "success": "to-teal-500/5",
    "warning": "to-orange-500/5",
    "danger": "to-rose-600/5",
    "neutral": "to-neutral-700/5",
}
STAT_ICONS = (
    ("text-emerald-200", "bg-emerald-500/20"),
    ("text-amber-200", "bg-amber-500/20"),
    ("text-red-200", "bg-red-500/20"),
    ("text-neutral-400", "bg-neutral-500/20"),
)
BANNERS = (
    ("text-emerald-200", "bg-emerald-500/10"),
    ("text-amber-200", "bg-amber-500/10"),
    ("text-red-200", "bg-red-500/10"),
    ("text-neutral-300", "bg-neutral-500/10"),
)

PAIRS: list[tuple[str, str, list[str], float]] = [
    ("control: card title white on card", _fg("text-white"), [CARD], 4.5),
    *(
        (f"header title on {c} band", _fg("text-white"), [CARD, _from(f)], 4.5)
        for c, f in HEADER_FROM.items()
    ),
    *(
        (
            f"header subtitle neutral-200 on {c} band",
            _fg("text-neutral-200"),
            [CARD, _from(f)],
            4.5,
        )
        for c, f in HEADER_FROM.items()
    ),
    # The same, at the band's midpoint (half of each stop): the subtitle sits left of it.
    *(
        (
            f"header subtitle neutral-200 mid {c} band",
            _fg("text-neutral-200"),
            [
                CARD,
                f"color-mix(in srgb, {_from(f)} 50%, "
                f"{_expr(_sel(HEADER_TO[c]), '--tw-gradient-to')} 50%)",
            ],
            4.5,
        )
        for c, f in HEADER_FROM.items()
    ),
    # stat_card_compact's icon on its tint (non-text).
    *(
        (f"stat icon {t} on {b} (non-text)", _fg(t), [CARD, _bg(b)], 3.0)
        for t, b in STAT_ICONS
    ),
    # status_banner: on the page itself (device.html draws it outside any card).
    *((f"status banner {t} on {b}", _fg(t), [_bg(b)], 4.5) for t, b in BANNERS),
    (
        "Current badge success on a screen row",
        _fg("text-emerald-200"),
        [CARD, ROW, _bg("bg-emerald-500/10")],
        4.5,
    ),
    (
        "secondary icon on the brand header band (non-text)",
        _fg("text-fg"),
        [CARD, _from("from-brand-300/15"), _bg("bg-surface-2")],
        3.0,
    ),
    (
        "secondary icon on a zebra table row (non-text)",
        _fg("text-fg"),
        [CARD, ZEBRA_ROW, _bg("bg-surface-2")],
        3.0,
    ),
    (
        "secondary icon on a screen row (non-text)",
        _fg("text-fg"),
        [CARD, ROW, _bg("bg-surface-2")],
        3.0,
    ),
    (
        "error text and arm_button danger label on card",
        _fg("text-danger-text"),
        [CARD],
        4.5,
    ),
    ("arm_button warning label on card", _fg("text-warning"), [CARD], 4.5),
    (
        "secondary label on card",
        _fg("text-fg"),
        [CARD, _bg("bg-surface-2")],
        4.5,
    ),
    (
        "playlists 'none' neutral-400 on zebra row",
        _fg("text-neutral-400"),
        [CARD, ZEBRA_ROW],
        4.5,
    ),
]


@pytest.mark.parametrize("pair", PAIRS, ids=[p[0] for p in PAIRS])
def test_r3_new_page_pairing_is_readable_in_every_pack(
    pair: tuple[str, str, list[str], float],
) -> None:
    name, fg, layers, minimum = pair
    failing = _failing(fg, layers, minimum)
    assert failing == [], (
        f"{name}: {len(failing)}/{len(PACKS)} below {minimum}:1\n" + "\n".join(failing)
    )


# icon_box: the icon is the page's colour (text-surface-900) on a filled two-stop gradient;
# measured at the box's centre, where the icon sits: half of each stop.
ICON_BOX = {
    "brand": ("from-brand-300", "to-brand-400"),
    "success": ("from-emerald-400", "to-teal-500"),
    "warning": ("from-amber-400", "to-orange-500"),
    "danger": ("from-red-500", "to-rose-600"),
    "neutral": ("from-neutral-200", "to-neutral-300"),
}


@pytest.mark.parametrize("color", sorted(ICON_BOX))
def test_r3_icon_box_icon_is_visible_on_its_gradient_in_every_pack(color: str) -> None:
    start, end = ICON_BOX[color]
    a = _expr(_sel(start), "--tw-gradient-from")
    b = _expr(_sel(end), "--tw-gradient-to")
    centre = f"color-mix(in srgb, {a} 50%, {b} 50%)"
    failing = _failing(_fg("text-surface-900"), [CARD, centre], 3.0)
    assert failing == [], (
        f"icon_box {color}: {len(failing)}/{len(PACKS)} below 3:1\n"
        + "\n".join(failing)
    )


def test_r3_the_measured_icon_box_and_header_classes_are_the_templates() -> None:
    cards = Path("app/templates/web/macros/cards.html").read_text()
    for start, end in ICON_BOX.values():
        assert f"'{start} {end}'" in cards, (start, end)
    for c, f in HEADER_FROM.items():
        assert f"'{f} {HEADER_TO[c]}'" in cards, f
    for t, b in STAT_ICONS:
        assert f"'icon_bg': '{b}', 'text': '{t}'" in cards, (t, b)
    for t, b in BANNERS:
        assert f"{b} {t}'" in cards, (t, b)
    assert (
        '<span class="text-xs text-neutral-200 min-w-0 sm:truncate">{{ subtitle }}</span>'
        in cards
    )
    device = Path("app/templates/web/pages/admin/device.html").read_text()
    assert '"Reports", "The last hour", "chart-bar", "neutral"' in device


# ---- what the rendered forms post ---------------------------------------------------------


class _Form(HTMLParser):
    """The fields a browser posts from the form whose action is `action`: enabled named inputs
    (checked boxes and radio buttons only) and each select's selected (else first) option, in
    document order."""

    def __init__(self, action: str) -> None:
        super().__init__()
        self.action = action
        self.inside = False
        self.fields: list[tuple[str, str]] = []
        self._select: str | None = None
        self._options: list[tuple[str, bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        if tag == "form":
            self.inside = a.get("action") == self.action
            return
        if not self.inside:
            return
        if tag == "input" and a.get("name") and "disabled" not in a:
            kind = a.get("type", "text")
            if kind in ("checkbox", "radio") and "checked" not in a:
                return
            self.fields.append((a["name"], a.get("value", "")))
        elif tag == "select":
            self._select = a.get("name", "")
            self._options = []
        elif tag == "option" and self._select is not None:
            self._options.append((a.get("value", ""), "selected" in a))

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.inside = False
        elif tag == "select" and self._select is not None:
            if self._select and self._options:
                chosen = [v for v, s in self._options if s] or [self._options[0][0]]
                self.fields.append((self._select, chosen[-1]))
            self._select = None


def _posted(html: str, action: str) -> list[tuple[str, str]]:
    parser = _Form(action)
    parser.feed(html)
    assert parser.fields, f"no form posting to {action}"
    return parser.fields


def _as_data(fields: list[tuple[str, str]]) -> dict[str, list[str]]:
    data: dict[str, list[str]] = {}
    for k, v in fields:
        data.setdefault(k, []).append(v)
    return data


KEYS = ("pages", "page_seconds", "page_show_seconds", "rotate_seconds")


async def test_r3_control_the_playlist_page_posts_what_it_shows(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The playlist page as rendered, posted unchanged: the display's config is unchanged."""
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(
        admin,
        device_id,
        playlist_form(
            ["spark", "hosts", "now"],
            show_for_hosts="90",
            seconds_spark="12",
            rotate_seconds="20",
        ),
    )
    before = (await config(admin, device_id, auth)).json()["data"]
    action = f"/admin/playlists/{playlist_id}"
    page = await admin.get(action)
    fields = _posted(page.text, action)
    assert [v for k, v in fields if k == "page"] == ["spark", "hosts", "now"]
    saved = await admin.post(action, data=_as_data(fields))
    assert saved.status_code == 303, saved.text
    after = (await config(admin, device_id, auth)).json()["data"]
    assert {k: after[k] for k in KEYS} == {k: before[k] for k in KEYS}


async def test_r3_the_new_playlist_page_as_rendered_makes_the_standard_screens(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """A new playlist, only named: a display on it reads what a display on none reads."""
    plain, plain_auth = await display(admin, db)
    shown, shown_auth = await display(admin, db, mac="70:B8:F6:D0:03:01")
    page = await admin.get("/admin/playlists/new")
    fields = [
        (k, "fresh" if k == "name" else v)
        for k, v in _posted(page.text, "/admin/playlists")
    ]
    made = await admin.post("/admin/playlists", data=_as_data(fields))
    assert made.status_code == 303, made.text
    pid = playlist_id_of(made.headers["location"])
    saved = await admin.post(
        f"/admin/devices/{shown}", data=settings_form(playlist_id=pid)
    )
    assert saved.status_code == 303
    a = (await config(admin, plain, plain_auth)).json()["data"]
    b = (await config(admin, shown, shown_auth)).json()["data"]
    assert {k: b[k] for k in KEYS} == {k: a[k] for k in KEYS}
    assert a["pages"] == STANDARD


async def test_r3_the_edit_page_as_rendered_saves_the_display_unchanged(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await show_playlist(
        admin,
        device_id,
        playlist_form(["now"], name="kept"),
        name="kitchen",
        time_format="24h",
        brightness_day="55",
        night_start_hour="21",
        night_end_hour="6",
        theme_pack="fjord",
        theme_scheme="light",
    )
    before = (await config(admin, device_id, auth)).json()["data"]
    edit = await admin.get(f"/admin/devices/{device_id}/edit")
    assert edit.status_code == 200
    action = f"/admin/devices/{device_id}"
    fields = _posted(edit.text, action)
    saved = await admin.post(action, data=_as_data(fields))
    assert saved.status_code == 303, saved.text
    after = (await config(admin, device_id, auth)).json()["data"]
    for answer in (before, after):
        answer.pop("server_time_utc", None)
    assert after == before


# ---- the config answer's size --------------------------------------------------------------


async def test_r3_the_largest_playlist_config_answer_fits_8_kib(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """Every screen, each with its own show time and refresh, the widest playlist and display
    names, on every pack and scheme: the answer stays under the firmware's 8 KiB."""
    every = [*STANDARD, "spark", "now", "month"]
    wide = "\U0001d54f" * 64
    form = playlist_form(every, name=wide, rotate_seconds="3600")
    for page in every:
        form[f"seconds_{page}"] = "3600"
        form[f"show_for_{page}"] = "3600"
    device_id, auth = await display(admin, db)
    await show_playlist(admin, device_id, form, name=wide)
    biggest = 0
    for pack, scheme in palettes():
        await db.execute(
            text("UPDATE device SET theme_pack = :p, theme_scheme = :s WHERE id = :id"),
            {"p": pack, "s": scheme.value, "id": uuid.UUID(device_id)},
        )
        answer = await config(admin, device_id, auth)
        assert answer.status_code == 200
        assert len(answer.json()["data"]["pages"]) == len(every)
        biggest = max(biggest, len(answer.content))
    assert biggest < 8192, biggest


# ---- the standard screens' name ------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["Standard  screens", "Standard screens‍", "standard \u200bSCREENS"],
    ids=["double space", "trailing joiner", "other case, zero-width space"],
)
async def test_r3_a_look_alike_of_the_standard_screens_name_is_refused(
    admin: httpx.AsyncClient, name: str
) -> None:
    """The page draws each of these as 'Standard screens', or as it in another case (HTML
    collapses whitespace; a zero-width character has no width): the Playlist select would offer
    two alike."""
    made = await admin.post("/admin/playlists", data=playlist_form(["now"], name=name))
    assert made.status_code == 422, (made.status_code, made.headers.get("location"))
