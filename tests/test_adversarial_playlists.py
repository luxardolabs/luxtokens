"""Playlists under attack: the sign-in and cross-site checks on their routes, markup in a
playlist name on every admin page that shows it, a pending key, migration 006 on legacy names,
a double-submitted create or rename (the second refused as a taken name, never a 500), and the
standard screens' name refused."""

import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.crud import playlist_crud
from app.main import app
from app.services.core.device_core_service import DEFAULT_ROTATE_SECONDS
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
from tests.test_playlists import before_playlists, legacy_display, playlists_of, to_head

MARKUP = '<img src=x onerror="alert(1)">'


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


# ---- control ------------------------------------------------------------------------------


async def test_control_the_admin_creates_and_shows_a_playlist(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    await show_playlist(admin, device_id, playlist_form(["spark", "now"]))
    assert (await config(admin, device_id, auth)).json()["data"]["pages"] == [
        "spark",
        "now",
    ]


# ---- security -----------------------------------------------------------------------------


async def test_adv_a_stranger_cannot_open_a_displays_edit_page(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as stranger:
        page = await stranger.get(f"/admin/devices/{device_id}/edit")
        assert page.status_code == 303


async def test_adv_a_cross_site_delete_or_display_save_is_refused(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, auth = await display(admin, db)
    shown = await show_playlist(admin, device_id, playlist_form(["spark"]))
    spare = await admin.post("/admin/playlists", data=playlist_form(name="spare"))
    spare_id = playlist_id_of(spare.headers["location"])
    fetch_only = {"Sec-Fetch-Site": "cross-site"}
    gone = await admin.post(
        f"/admin/playlists/{spare_id}/delete",
        data={"confirmed": "1"},
        headers=fetch_only,
    )
    assert gone.status_code == 403
    moved = await admin.post(
        f"/admin/devices/{device_id}",
        data=settings_form(playlist_id=spare_id),
        headers={"Origin": "https://evil.example"},
    )
    assert moved.status_code == 403
    assert (await admin.get(f"/admin/playlists/{spare_id}")).status_code == 200
    device = await row(db, device_id)
    assert device is not None and str(device.playlist_id) == shown
    assert (await config(admin, device_id, auth)).json()["data"]["pages"] == ["spark"]


async def test_adv_markup_in_a_playlist_name_is_escaped_on_every_page(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    playlist_id = await show_playlist(admin, device_id, playlist_form(name=MARKUP))
    for path in (
        "/admin/playlists",
        f"/admin/playlists/{playlist_id}",
        "/admin/",
        f"/admin/devices/{device_id}",
        f"/admin/devices/{device_id}/edit",
    ):
        page = await admin.get(path)
        assert page.status_code == 200, path
        assert "<img src=x" not in page.text, path


async def test_adv_a_pending_key_reads_the_standard_screens_not_the_playlist(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    await show_playlist(admin, device_id, playlist_form(["spark"], rotate_seconds="9"))
    again = await admin.post(
        "/api/v1/devices/register",
        json={
            "mac_address": "70:B8:F6:D0:00:01",
            "hardware_model": "d1001",
            "firmware_version": "fw-1",
        },
    )
    assert again.status_code == 201, again.text
    pending = {"Authorization": f"Bearer {again.json()['data']['api_key']}"}
    data = (await config(admin, device_id, pending)).json()["data"]
    assert data["pages"] == STANDARD
    assert data["rotate_seconds"] == DEFAULT_ROTATE_SECONDS
    assert data["page_show_seconds"] == {}


# ---- data integrity -----------------------------------------------------------------------


async def test_adv_migration_006_survives_a_name_equal_to_a_suffixed_one(
    db: AsyncSession,
) -> None:
    """Two displays named "Desk" and a third whose name is what migration 006 makes of the
    second's: every playlist still gets a name of its own."""
    second = "70:B8:F6:06:10:02"
    await before_playlists(db)
    await legacy_display(db, "70:B8:F6:06:10:01", "Desk", ["overview"], 0)
    await legacy_display(db, second, "Desk", ["overview"], 0)
    await legacy_display(db, "70:B8:F6:06:10:03", f"Desk · {second}", ["hosts"], 0)
    await to_head(db)
    names = (await db.execute(text("SELECT name FROM device_playlist"))).scalars()
    assert len(set(names)) == 3


async def test_adv_migration_006_three_displays_share_a_64_character_emoji_name(
    db: AsyncSession,
) -> None:
    name = "👩‍💻" * 21 + "x"
    assert len(name) == 64
    macs = [f"70:B8:F6:06:30:0{i}" for i in range(1, 4)]
    await before_playlists(db)
    ids = [await legacy_display(db, mac, name, ["overview"], 0) for mac in macs]
    await to_head(db)
    names = [v[0] for v in (await playlists_of(db, *ids)).values()]
    assert len(set(names)) == 3
    assert all(isinstance(n, str) and len(n) <= 64 for n in names)


async def test_adv_a_double_submitted_create_is_not_a_500(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A double-clicked Create: both posts pass the name check before either inserts (the
    check-then-insert has no lock). Simulated by letting the second post's check see no clash,
    as it does when it runs before the first commits."""
    async with signed_in_client(db, raise_app_exceptions=False) as admin:
        first = await admin.post("/admin/playlists", data=playlist_form(name="Desk"))
        assert first.status_code == 303

        async def raced(*_args: object, **_kwargs: object) -> bool:
            return False

        monkeypatch.setattr(playlist_crud, "name_taken", raced)
        second = await admin.post("/admin/playlists", data=playlist_form(name="Desk"))
        assert second.status_code == 422, second.status_code
        assert "a playlist is already named" in second.text


async def test_adv_a_refused_display_save_writes_nothing(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    device_id, _ = await display(admin, db)
    shown = await show_playlist(admin, device_id)
    refused = await admin.post(
        f"/admin/devices/{device_id}",
        data=settings_form(name="renamed", playlist_id=str(uuid.uuid4())),
    )
    assert refused.status_code == 422
    device = await row(db, device_id)
    assert device is not None and device.name == "desk"
    assert str(device.playlist_id) == shown


async def test_adv_a_rename_racing_a_create_is_not_a_500(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same check-then-write on a rename: a save whose name check ran before another post
    committed that name."""
    async with signed_in_client(db, raise_app_exceptions=False) as admin:
        taken = await admin.post("/admin/playlists", data=playlist_form(name="Desk"))
        assert taken.status_code == 303
        other = await admin.post("/admin/playlists", data=playlist_form(name="Kitchen"))
        other_id = playlist_id_of(other.headers["location"])

        async def raced(*_args: object, **_kwargs: object) -> bool:
            return False

        monkeypatch.setattr(playlist_crud, "name_taken", raced)
        renamed = await admin.post(
            f"/admin/playlists/{other_id}", data=playlist_form(name="Desk")
        )
        assert renamed.status_code == 422, renamed.status_code
        assert "a playlist is already named" in renamed.text


async def test_adv_a_playlist_cannot_take_the_standard_screens_name(
    admin: httpx.AsyncClient,
) -> None:
    """The edit page's picker and the display list name no playlist "Standard screens": a
    playlist given that name reads as the standard screens on both."""
    made = await admin.post(
        "/admin/playlists", data=playlist_form(["spark"], name="Standard screens")
    )
    assert made.status_code == 422, made.status_code
    assert "what a display with no playlist shows" in made.text
