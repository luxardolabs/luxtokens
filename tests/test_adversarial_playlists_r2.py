"""Playlists under attack, round 2: the savepoint fixes' session state after a refused rename,
migrations 006/007 round trips on shared and standard displays, legacy names the app would not
take, and a legacy playlist with no screens."""

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.crud import playlist_crud
from tests.conftest import signed_in_client
from tests.test_admin_device import (
    STANDARD,
    config,
    display,
    playlist_form,
    playlist_id_of,
    raw_playlist,
    row,
    show_playlist,
)
from tests.test_adversarial_web_shell_r3 import _measure, _sel
from tests.test_playlists import before_playlists, legacy_display, playlists_of, to_head
from tests.test_theme_packs import PACKS


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def test_r2_control_a_playlist_save_reaches_the_display(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id, playlist_form(["spark"]))
    saved = await admin.post(
        f"/admin/playlists/{playlist_id}",
        data=playlist_form(["now", "spark"], name="renamed"),
    )
    assert saved.status_code == 303
    assert (await config(admin, device_id, auth)).json()["data"]["pages"] == [
        "now",
        "spark",
    ]


async def test_r2_a_refused_racing_rename_writes_nothing_and_the_next_save_works(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rename refused by the unique index (savepoint rolled back): the playlist keeps its
    name and screens, the request's commit writes nothing, and a later save goes through."""
    async with signed_in_client(db, raise_app_exceptions=False) as admin:
        device_id, auth = await display(admin, db)
        await admin.post("/admin/playlists", data=playlist_form(name="Desk"))
        other_id = await show_playlist(
            admin, device_id, playlist_form(["hosts"], name="Kitchen")
        )

        async def raced(*_args: object, **_kwargs: object) -> bool:
            return False

        with monkeypatch.context() as m:
            m.setattr(playlist_crud, "name_taken", raced)
            renamed = await admin.post(
                f"/admin/playlists/{other_id}",
                data=playlist_form(["spark", "now"], name="Desk"),
            )
        assert renamed.status_code == 422, renamed.status_code
        got = await db.execute(
            text(
                "SELECT name, pages FROM device_playlist WHERE id = CAST(:id AS uuid)"
            ),
            {"id": other_id},
        )
        assert got.one() == ("Kitchen", ["hosts"])
        assert (await config(admin, device_id, auth)).json()["data"]["pages"] == [
            "hosts"
        ]
        again = await admin.post(
            f"/admin/playlists/{other_id}",
            data=playlist_form(["spark"], name="Kitchen 2"),
        )
        assert again.status_code == 303, again.status_code
        assert (await config(admin, device_id, auth)).json()["data"]["pages"] == [
            "spark"
        ]


async def test_r2_a_full_round_trip_keeps_shared_and_standard_displays_screens(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """head -> 005 -> head: every display's config answer is what it was."""
    a, a_auth = await display(admin, db)
    b, b_auth = await display(admin, db, mac="70:B8:F6:D0:00:02")
    plain, plain_auth = await display(admin, db, mac="70:B8:F6:D0:00:03")
    shared = await show_playlist(
        admin,
        a,
        playlist_form(["spark", "hosts"], show_for_hosts="90", rotate_seconds="20"),
    )
    saved = await admin.post(
        f"/admin/devices/{b}",
        data={
            "name": "b",
            "playlist_id": shared,
            "time_format": "24h",
            "brightness_day": "80",
            "brightness_night": "20",
            "night_start_hour": "22",
            "night_end_hour": "7",
            "theme_pack": "ember",
            "theme_scheme": "dark",
            "auto_update": "1",
        },
    )
    assert saved.status_code == 303

    keys = ("pages", "page_seconds", "page_show_seconds", "rotate_seconds")

    async def answers() -> list[dict[str, object]]:
        out = []
        for device_id, auth in ((a, a_auth), (b, b_auth), (plain, plain_auth)):
            data = (await config(admin, device_id, auth)).json()["data"]
            out.append({k: data[k] for k in keys})
        return out

    before = await answers()
    await before_playlists(db)
    await to_head(db)
    assert await answers() == before
    assert before[2]["pages"] == STANDARD


async def test_r2_migration_006_on_padded_and_tabbed_legacy_names_leaves_pages_working(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """Names an older build or a hand edit left: the playlist and display pages still open."""
    await before_playlists(db)
    padded = await legacy_display(db, "70:B8:F6:06:30:01", " Desk ", ["hosts"], 0)
    tabbed = await legacy_display(db, "70:B8:F6:06:30:02", "Desk\tA", ["hosts"], 0)
    await to_head(db)
    shown = await playlists_of(db, padded, tabbed)
    for device_id in (padded, tabbed):
        device = await row(db, device_id)
        assert device is not None and device.playlist_id is not None
        assert (await admin.get(f"/admin/devices/{device_id}")).status_code == 200
        page = await admin.get(f"/admin/playlists/{device.playlist_id}")
        assert page.status_code == 200
    assert {v[0] for v in shown.values()} == {" Desk ", "Desk\tA"}
    assert (await admin.get("/admin/playlists")).status_code == 200


async def test_r2_a_legacy_playlist_with_no_screens_reads_the_standard_ones(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await raw_playlist(db, device_id, pages="ARRAY[]::text[]")
    assert (await config(admin, device_id, auth)).json()["data"]["pages"] == STANDARD
    assert (await admin.get(f"/admin/playlists/{playlist_id}")).status_code == 200
    assert (await admin.get(f"/admin/devices/{device_id}")).status_code == 200
    assert (await admin.get("/admin/playlists")).status_code == 200


async def test_r2_deleting_a_playlist_two_displays_show_is_refused_and_keeps_both(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    a, a_auth = await display(admin, db)
    b, _ = await display(admin, db, mac="70:B8:F6:D0:00:04")
    made = await admin.post(
        "/admin/playlists", data=playlist_form(["now"], name="pair")
    )
    playlist_id = playlist_id_of(made.headers["location"])
    for device_id in (a, b):
        await admin.post(
            f"/admin/devices/{device_id}",
            data={
                "name": "x",
                "playlist_id": playlist_id,
                "time_format": "12h",
                "brightness_day": "80",
                "brightness_night": "20",
                "night_start_hour": "22",
                "night_end_hour": "7",
                "theme_pack": "ember",
                "theme_scheme": "dark",
            },
        )
    refused = await admin.post(
        f"/admin/playlists/{playlist_id}/delete", data={"confirmed": "1"}
    )
    assert refused.status_code == 422
    assert "2 displays show this playlist" in refused.text
    assert (await config(admin, a, a_auth)).json()["data"]["pages"] == ["now"]


# ---- the new cards' and screen rows' colours, in every pack -----------------------------

CARD = (_sel("bg-surface-800/80"), "background-color")
ROW = (_sel("bg-neutral-800/50"), "background-color")
NEW_PAIRS: list[tuple[str, str, str, list[tuple[str, str]], float]] = [
    ("control: page text", ".text-fg", "color", [], 4.5),
    (
        "card subtitle neutral-400 on card",
        _sel("text-neutral-400"),
        "color",
        [CARD],
        4.5,
    ),
    ("card title white on card", _sel("text-white"), "color", [CARD], 4.5),
    ("screen row label white on row", _sel("text-white"), "color", [CARD, ROW], 4.5),
    (
        "screen row dim neutral-400 on row",
        _sel("text-neutral-400"),
        "color",
        [CARD, ROW],
        4.5,
    ),
    (
        "row position fg on brand-300/20",
        _sel("text-fg"),
        "color",
        [CARD, ROW, (_sel("bg-brand-300/20"), "background-color")],
        4.5,
    ),
    (
        "stat icon brand-200 on brand-300/20 (non-text)",
        _sel("text-brand-200"),
        "color",
        [CARD, (_sel("bg-brand-300/20"), "background-color")],
        3.0,
    ),
    (
        "status_banner neutral neutral-300 on neutral-500/10",
        _sel("text-neutral-300"),
        "color",
        [CARD, (_sel("bg-neutral-500/10"), "background-color")],
        4.5,
    ),
    (
        "row number field text on surface-900",
        ".text-fg",
        "color",
        [CARD, ROW, (_sel("bg-surface-900"), "background-color")],
        4.5,
    ),
    (
        "row number field border (non-text)",
        _sel("border-neutral-400"),
        "border-color",
        [CARD, ROW, (_sel("bg-surface-900"), "background-color")],
        3.0,
    ),
    (
        "row drag handle neutral-400 (non-text)",
        _sel("text-neutral-400"),
        "color",
        [CARD, ROW],
        3.0,
    ),
]


@pytest.mark.parametrize("pair", NEW_PAIRS, ids=[p[0] for p in NEW_PAIRS])
def test_r2_new_card_pairing_is_readable_in_every_pack(
    pair: tuple[str, str, str, list[tuple[str, str]], float],
) -> None:
    name, sel, prop, layers, minimum = pair
    failing = []
    for key in sorted(PACKS):
        ratio, fg, bg = _measure(PACKS[key], sel, prop, layers)
        if ratio < minimum:
            failing.append(f"{key[0]}-{key[1]} {ratio:.2f} ({fg} on {bg})")
    assert failing == [], (
        f"{name}: {len(failing)}/{len(PACKS)} below {minimum}:1\n" + "\n".join(failing)
    )


def test_r2_the_measured_row_position_classes_are_the_templates() -> None:
    """The pairing measured above is the one the screen row draws."""
    macro = Path("app/templates/web/macros/playlists.html").read_text()
    badge = next(line for line in macro.splitlines() if "data-position" in line)
    assert "bg-brand-300/20" in badge and "text-fg " in badge, badge
