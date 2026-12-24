"""Playlists (docs/ADMIN.md, "Playlists"): the Playlists tab lists each one with the displays
showing it; a playlist is created and saved on its own page, its name unique; one a display
shows is not deleted; every route is behind the sign-in and refuses a cross-site post; and
migration 006 turns each display's own screens into a playlist it shows, 007 drops the display's
copies, and 007's downgrade puts them back from the playlist."""

import re
import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.services.core.device_core_service import DEFAULT_ROTATE_SECONDS
from app.services.views.playlist_view_service import show_default_label
from tests.conftest import signed_in_client
from tests.test_admin_device import (
    STANDARD,
    config,
    display,
    playlist_form,
    playlist_id_of,
    row,
    settings_form,
    show_playlist,
)

MISSING = "00000000-0000-4000-8000-000000000000"


def _alembic(sync_conn: object, action: str, target: str) -> None:
    """Alembic on the test's own connection (env.py takes a passed connection)."""
    from alembic.config import Config

    from alembic import command

    cfg = Config("alembic.ini")
    cfg.attributes["connection"] = sync_conn
    getattr(command, action)(cfg, target)


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


# ---- the list and a playlist's page ------------------------------------------------------


async def test_a_new_playlist_is_listed_with_the_displays_showing_it(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    empty = (await admin.get("/admin/playlists")).text
    assert "desk screens" not in empty
    device_id, _ = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id)
    listing = (await admin.get("/admin/playlists")).text
    assert f'href="/admin/playlists/{playlist_id}"' in listing
    assert "desk screens" in listing
    page = (await admin.get(f"/admin/playlists/{playlist_id}")).text
    for screen in STANDARD:
        assert f'name="page" value="{screen}">' in page, screen


async def test_a_new_playlist_turns_its_screens_every_30_s_and_each_box_says_so(
    admin: httpx.AsyncClient,
) -> None:
    """A new playlist starts at the default show time (30 s), not until swiped, and each empty
    Shows box names what the screen gets; the numbers beside it are its data refresh."""
    page = (await admin.get("/admin/playlists/new")).text
    assert 'name="rotate_seconds"' in page
    assert f'value="{DEFAULT_ROTATE_SECONDS}"' in page
    assert f'placeholder="{DEFAULT_ROTATE_SECONDS} s"' in page
    assert 'placeholder="until swiped"' not in page
    assert "Data refresh" in page


async def test_a_playlist_kept_at_0_says_until_swiped_in_each_empty_box(
    admin: httpx.AsyncClient,
) -> None:
    made = await admin.post(
        "/admin/playlists", data=playlist_form(name="Swipe", rotate_seconds="0")
    )
    page = (await admin.get(made.headers["location"])).text
    assert 'placeholder="until swiped"' in page
    assert f'placeholder="{DEFAULT_ROTATE_SECONDS} s"' not in page


@pytest.mark.parametrize(
    ("typed", "label"),
    [
        (0, "until swiped"),
        (45, "45 s"),
        ("20", "20 s"),
        ("", "until swiped"),
        ("x", "until swiped"),
    ],
)
def test_the_empty_box_names_the_default_show_time(
    typed: int | str, label: str
) -> None:
    assert show_default_label(typed) == label


async def test_creating_one_goes_to_its_page_and_says_so(
    admin: httpx.AsyncClient,
) -> None:
    made = await admin.post("/admin/playlists", data=playlist_form(["now"]))
    assert made.status_code == 303
    assert made.headers["location"].endswith("?done=created")
    page = (await admin.get(made.headers["location"])).text
    assert "Created. Pick it for a display" in page


async def test_the_list_is_in_the_names_order_whatever_their_case(
    admin: httpx.AsyncClient,
) -> None:
    """The database image's own text order puts every capital first."""
    for name in ("Zulu", "alpha", "Bravo"):
        await admin.post("/admin/playlists", data=playlist_form(["now"], name=name))
    page = (await admin.get("/admin/playlists")).text
    at = [page.index(f">{name}<") for name in ("alpha", "Bravo", "Zulu")]
    assert at == sorted(at)


async def test_a_name_another_playlist_has_is_refused(
    admin: httpx.AsyncClient,
) -> None:
    first = await admin.post("/admin/playlists", data=playlist_form(name="Desk"))
    assert first.status_code == 303
    again = await admin.post("/admin/playlists", data=playlist_form(name=" Desk "))
    assert again.status_code == 422
    assert "a playlist is already named &#39;Desk&#39;" in again.text
    other = await admin.post("/admin/playlists", data=playlist_form(name="Kitchen"))
    renamed = await admin.post(
        f"/admin/playlists/{playlist_id_of(other.headers['location'])}",
        data=playlist_form(name="Desk"),
    )
    assert renamed.status_code == 422
    # Saving one under its own name is no clash.
    same = await admin.post(
        f"/admin/playlists/{playlist_id_of(first.headers['location'])}",
        data=playlist_form(name="Desk", rotate_seconds="20"),
    )
    assert same.status_code == 303


@pytest.mark.parametrize("name", ["‮desk", "x" * 65])
async def test_a_name_a_display_could_not_show_is_refused(
    admin: httpx.AsyncClient, name: str
) -> None:
    refused = await admin.post("/admin/playlists", data=playlist_form(name=name))
    assert refused.status_code == 422
    assert "a playlist name is 1 to 64 characters" in refused.text


async def test_an_unknown_playlist_is_404_on_every_route(
    admin: httpx.AsyncClient,
) -> None:
    missing = f"/admin/playlists/{MISSING}"
    assert (await admin.get(missing)).status_code == 404
    assert (await admin.post(missing, data=playlist_form())).status_code == 404
    gone = await admin.post(f"{missing}/delete", data={"confirmed": "1"})
    assert gone.status_code == 404


# ---- deleting ---------------------------------------------------------------------------


async def test_a_playlist_a_display_shows_is_not_deleted(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id, playlist_form(["spark"]))
    unticked = await admin.post(f"/admin/playlists/{playlist_id}/delete")
    assert unticked.status_code == 422
    assert "Press the button again to confirm" in unticked.text
    shown = await admin.post(
        f"/admin/playlists/{playlist_id}/delete", data={"confirmed": "1"}
    )
    assert shown.status_code == 422
    assert "1 display shows this playlist" in shown.text
    assert (await config(admin, device_id, auth)).json()["data"]["pages"] == ["spark"]


async def test_a_playlist_no_display_shows_is_deleted(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id, playlist_form(["spark"]))
    back = await admin.post(f"/admin/devices/{device_id}", data=settings_form())
    assert back.status_code == 303
    gone = await admin.post(
        f"/admin/playlists/{playlist_id}/delete", data={"confirmed": "1"}
    )
    assert gone.status_code == 303
    assert gone.headers["location"] == "/admin/playlists?deleted=1"
    assert (await admin.get(f"/admin/playlists/{playlist_id}")).status_code == 404
    assert (await config(admin, device_id, auth)).json()["data"]["pages"] == STANDARD


# ---- the sign-in and cross-site posts ---------------------------------------------------


async def test_every_playlist_route_needs_the_sign_in(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost"
    ) as stranger:
        for path in (
            "/admin/playlists",
            "/admin/playlists/new",
            f"/admin/playlists/{playlist_id}",
        ):
            assert (await stranger.get(path)).status_code == 303, path
        made = await stranger.post("/admin/playlists", data=playlist_form(name="mine"))
        assert made.status_code in (303, 401, 403)
        saved = await stranger.post(
            f"/admin/playlists/{playlist_id}", data=playlist_form(["now"])
        )
        assert saved.status_code in (303, 401, 403)
        gone = await stranger.post(
            f"/admin/playlists/{playlist_id}/delete", data={"confirmed": "1"}
        )
        assert gone.status_code in (303, 401, 403)
    listing = (await admin.get("/admin/playlists")).text
    assert "mine" not in listing
    page = (await admin.get(f"/admin/playlists/{playlist_id}")).text
    assert 'name="page" value="overview">' in page


async def test_a_cross_site_post_cannot_change_a_playlist(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id)
    evil = {"Origin": "https://evil.example"}
    for path, data in (
        ("/admin/playlists", playlist_form(name="evil")),
        (f"/admin/playlists/{playlist_id}", playlist_form(["now"])),
    ):
        answer = await admin.post(path, data=data, headers=evil)
        assert answer.status_code == 403, path
    assert (await config(admin, device_id, auth)).json()["data"]["pages"] == STANDARD


# ---- migrations 006 and 007 -------------------------------------------------------------


async def before_playlists(db: AsyncSession) -> None:
    """The test's database taken back to 005: each display holds its own screens."""
    conn = await db.connection()
    await conn.run_sync(_alembic, "downgrade", "005_device_time_format")


async def to_head(db: AsyncSession) -> None:
    conn = await db.connection()
    await conn.run_sync(_alembic, "upgrade", "head")


async def legacy_display(
    db: AsyncSession, mac: str, name: str | None, pages: list[str], rotate: int
) -> str:
    """A display as revision 005 stored it, its screens on its own row."""
    device_id = str(uuid.uuid4())
    await db.execute(
        text(
            """INSERT INTO device (id, mac_address, name, hardware_model, status, api_key_prefix,
            api_key_hash, pages, page_seconds, page_show_seconds, brightness_day,
            brightness_night, night_start_hour, night_end_hour, theme_pack, theme_scheme,
            auto_update, rotate_seconds)
            VALUES (:id, :mac, :name, 'd1001', 'active', :prefix, 'h', CAST(:pages AS text[]),
            CAST(:ps AS jsonb), CAST(:pss AS jsonb), 80, 20, 22, 7, 'ember', 'dark', true,
            :rotate)"""
        ),
        {
            "id": device_id,
            "mac": mac,
            "name": name,
            "prefix": f"m006{device_id[:8]}",
            "pages": pages,
            "ps": '{"overview": 12, "hosts": 60, "spark": 30}',
            "pss": '{"hosts": 90}',
            "rotate": rotate,
        },
    )
    return device_id


async def playlists_of(
    db: AsyncSession, *device_ids: str
) -> dict[str, tuple[object, ...]]:
    """Each display's playlist: its name, pages, cadence, show times and default show time."""
    got = await db.execute(
        text(
            "SELECT d.id::text, p.name, p.pages, p.page_seconds, p.page_show_seconds,"
            " p.rotate_seconds FROM device d JOIN device_playlist p ON p.id = d.playlist_id"
            " WHERE d.id::text = ANY(CAST(:ids AS text[]))"
        ),
        {"ids": list(device_ids)},
    )
    return {r[0]: tuple(r[1:]) for r in got}


SHOWN = {"overview": 12, "hosts": 60, "spark": 30}


async def test_migration_006_gives_each_display_a_playlist_of_its_own_screens(
    db: AsyncSession,
) -> None:
    await before_playlists(db)
    desk = await legacy_display(db, "70:B8:F6:06:00:01", "desk", ["spark", "hosts"], 20)
    twin = await legacy_display(db, "70:B8:F6:06:00:02", "desk", ["overview"], 0)
    unnamed = await legacy_display(db, "70:B8:F6:06:00:03", None, ["hosts"], 45)
    await to_head(db)
    assert await playlists_of(db, desk, twin, unnamed) == {
        desk: ("desk", ["spark", "hosts"], SHOWN, {"hosts": 90}, 20),
        twin: ("desk · 70:B8:F6:06:00:02", ["overview"], SHOWN, {"hosts": 90}, 0),
        unnamed: ("70:B8:F6:06:00:03", ["hosts"], SHOWN, {"hosts": 90}, 45),
    }


async def test_migration_006_never_names_two_playlists_alike_or_the_standard_screens(
    db: AsyncSession,
) -> None:
    """A display already named another's name-with-MAC, or another's MAC, or "Standard
    screens": every playlist still gets a name of its own, the upgrade never stops."""
    m1, m2, m3, m4 = (f"70:B8:F6:06:20:0{n}" for n in range(1, 5))
    await before_playlists(db)
    first = await legacy_display(db, m1, "Desk", ["overview"], 0)
    second = await legacy_display(db, m2, "Desk", ["overview"], 0)
    suffixed = await legacy_display(db, m3, f"Desk · {m2}", ["hosts"], 0)
    standard = await legacy_display(db, m4, "standard SCREENS", ["hosts"], 0)
    await to_head(db)
    names = {
        k: v[0]
        for k, v in (await playlists_of(db, first, second, suffixed, standard)).items()
    }
    assert len(set(names.values())) == 4, names
    assert names[standard] == f"standard SCREENS · {m4}"
    assert all(len(n) <= 64 for n in names.values())


async def test_a_display_keeps_its_screens_through_migrations_006_and_007(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The config answer a display reads is the same after the migrations as before them."""
    device_id, auth = await display(admin, db)
    await before_playlists(db)
    await db.execute(
        text(
            "UPDATE device SET pages = ARRAY['spark', 'hosts'], rotate_seconds = 20,"
            " page_show_seconds = '{\"hosts\": 90}'::jsonb WHERE id = CAST(:id AS uuid)"
        ),
        {"id": device_id},
    )
    await to_head(db)
    data = (await config(admin, device_id, auth)).json()["data"]
    assert data["pages"] == ["spark", "hosts"]
    assert data["page_show_seconds"] == {"hosts": 90}
    assert data["rotate_seconds"] == 20
    device = await row(db, device_id)
    assert device is not None and device.playlist_id is not None


async def test_the_countdown_line_is_on_by_default_and_the_playlist_turns_it_off(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """LUXTOKENS-80: /config's show_countdown is the playlist's Countdown line box, true by
    default and with no playlist."""
    new = (await admin.get("/admin/playlists/new")).text
    assert re.search(r'name="show_countdown" value="1"\s+checked', new)
    device_id, auth = await display(admin, db)
    assert (await config(admin, device_id, auth)).json()["data"][
        "show_countdown"
    ] is True
    off = await show_playlist(admin, device_id, playlist_form(name="Quiet"))
    assert (await config(admin, device_id, auth)).json()["data"][
        "show_countdown"
    ] is False
    page = (await admin.get(f"/admin/playlists/{off}")).text
    assert not re.search(r'name="show_countdown" value="1"\s+checked', page)
    ticked = await admin.post(
        f"/admin/playlists/{off}",
        data=playlist_form(name="Quiet", show_countdown="1"),
    )
    assert ticked.status_code == 303, ticked.text
    assert (await config(admin, device_id, auth)).json()["data"][
        "show_countdown"
    ] is True


async def test_migration_008_keeps_every_existing_playlists_countdown_on(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await show_playlist(
        admin, device_id, playlist_form(name="Kept", show_countdown="1")
    )
    conn = await db.connection()
    await conn.run_sync(_alembic, "downgrade", "007_drop_device_screens")
    await to_head(db)
    assert (await config(admin, device_id, auth)).json()["data"][
        "show_countdown"
    ] is True
    stored = await db.execute(text("SELECT show_countdown FROM device_playlist"))
    assert stored.scalars().all() == [True]


async def test_migration_007_drops_the_device_screen_columns_and_its_downgrade_refills_them(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    shows, _ = await display(admin, db)
    await show_playlist(admin, shows, playlist_form(["spark"], show_for_spark="45"))
    plain, _ = await display(admin, db, mac="70:B8:F6:07:00:02")
    columns = (
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'device'"
        " AND column_name IN ('pages', 'page_seconds', 'page_show_seconds', 'rotate_seconds')"
    )
    assert (await db.execute(text(columns))).all() == []
    conn = await db.connection()
    await conn.run_sync(_alembic, "downgrade", "006_device_playlists")
    got = await db.execute(
        text(
            "SELECT id::text, pages, page_seconds->>'spark', page_show_seconds,"
            " rotate_seconds FROM device WHERE id::text = ANY(CAST(:ids AS text[]))"
        ),
        {"ids": [shows, plain]},
    )
    refilled = {r[0]: tuple(r[1:]) for r in got}
    assert refilled[shows] == (["spark"], "30", {"spark": 45}, 0)
    assert refilled[plain] == (STANDARD, "30", {}, DEFAULT_ROTATE_SECONDS)
    await to_head(db)
    assert (await db.execute(text(columns))).all() == []
