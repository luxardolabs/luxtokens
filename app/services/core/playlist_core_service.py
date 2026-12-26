"""Playlists for the desk displays (luxwx's e-ink playlists): create, change, list and delete
the named screen lists displays point at. A display reads its playlist with its config
(device_core_service.playlist_settings)."""

import unicodedata
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import playlist_crud
from app.models.device_model import DevicePlaylist
from app.models.enum_model import DevicePage
from app.schemas.device_schema import Playlist, PlaylistSettings, PlaylistSummary
from app.services.core.device_core_service import (
    BLANK_CHARS,
    NAME_MAX,
    STANDARD_SCREENS_NAME,
    is_device_name,
    known_pages,
    playlist_settings,
    standard_pages,
)


class PlaylistInUseError(Exception):
    """A playlist a display shows is not deleted: the display would have nothing to show."""


# The joiner: between two symbols it makes them one emoji (👩‍💻); elsewhere it draws nothing.
_JOINER = "\u200d"
# What a page draws as nothing (Unicode's Default_Ignorable_Code_Point but the joiner: variation
# selectors, bidi controls, tags), as ranges; and the letters and symbols it draws as a blank.
_IGNORED = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200C),
    (0x200E, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
_DRAWN: dict[int, str | None] = {
    **{code: None for low, high in _IGNORED for code in range(low, high + 1)},
    **{ord(c): " " for c in BLANK_CHARS},
}


def _is_symbol(char: str) -> bool:
    """Whether the character is a symbol an emoji sequence joins (the arrow ↔ is a mathematical
    one), or a skin tone ending one."""
    return (
        unicodedata.category(char) in ("So", "Sm")
        or "\U0001f3fb" <= char <= "\U0001f3ff"
    )


def _as_drawn(name: str) -> str:
    """A name as a page shows it, for telling two apart: without what draws nothing, each run of
    blanks one space (HTML collapses them), an accented letter one way however it is spelled."""
    shown = name.translate(_DRAWN)
    shown = "".join(
        c
        for i, c in enumerate(shown)
        if c != _JOINER
        or (
            0 < i < len(shown) - 1
            and all(map(_is_symbol, (shown[i - 1], shown[i + 1])))
        )
    )
    return " ".join(unicodedata.normalize("NFC", shown).split())


def _checked_name(name: str) -> str:
    """The name as stored, or ValueError when a display could not show it, or when it is the
    name the pages give the standard screens (a display with no playlist)."""
    name = name.strip()
    if not is_device_name(name):
        raise ValueError(
            f"a playlist name is 1 to {NAME_MAX} characters of text, one of them visible"
        )
    if _as_drawn(name).casefold() == STANDARD_SCREENS_NAME.casefold():
        raise ValueError(
            f"{STANDARD_SCREENS_NAME!r} is what a display with no playlist shows: "
            "give the playlist another name"
        )
    return name


def _taken(name: str) -> ValueError:
    return ValueError(f"a playlist is already named '{name}'")


def _store(playlist: DevicePlaylist, wanted: PlaylistSettings, name: str) -> None:
    playlist.name = name
    playlist.pages = [p.value for p in wanted.pages]
    playlist.page_seconds = {p.value: s for p, s in wanted.page_seconds.items()}
    playlist.page_show_seconds = {
        p.value: s for p, s in wanted.page_show_seconds.items()
    }
    playlist.rotate_seconds = wanted.rotate_seconds
    playlist.show_countdown = wanted.show_countdown


def _held_pages(playlist: DevicePlaylist) -> list[DevicePage]:
    """Every screen a playlist holds, those this server cannot fill now included; the standard
    screens for one that holds none the API knows."""
    return known_pages(playlist.pages) or standard_pages()


class PlaylistCoreService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _refuse_a_look_alike(self, name: str) -> None:
        """ValueError when another playlist's name is drawn as `name` is: a list or a display's
        picker would show two of one name."""
        drawn = _as_drawn(name)
        for held in await playlist_crud.names(self.db):
            if held != name and _as_drawn(held) == drawn:
                raise ValueError(
                    f"a playlist is already named '{held}', which reads the same"
                )

    async def list_playlists(self) -> list[PlaylistSummary]:
        """Every playlist by name: its screens and how many displays show it."""
        return [
            PlaylistSummary(
                id=playlist.id,
                name=playlist.name,
                screens=len(_held_pages(playlist)),
                displays=displays,
                created_at=playlist.created_at,
            )
            for playlist, displays in await playlist_crud.list_with_display_counts(
                self.db
            )
        ]

    async def get(self, playlist_id: uuid.UUID) -> Playlist | None:
        """A playlist as its page edits it: every stored screen, those this server cannot fill now
        included, so saving the page keeps them. None when no playlist has this id."""
        playlist = await playlist_crud.get(self.db, playlist_id)
        if playlist is None:
            return None
        settings = playlist_settings(playlist)
        return Playlist(
            id=playlist.id,
            settings=settings.model_copy(update={"pages": _held_pages(playlist)}),
        )

    async def create(self, wanted: PlaylistSettings) -> uuid.UUID:
        """A new playlist; ValueError for a name a display could not show or one taken."""
        name = _checked_name(wanted.name)
        if await playlist_crud.name_taken(self.db, name):
            raise _taken(name)
        await self._refuse_a_look_alike(name)
        playlist = DevicePlaylist(id=uuid.uuid4())
        _store(playlist, wanted, name)
        try:
            # Another save of this name committing since the check loses only its own insert.
            async with self.db.begin_nested():
                await playlist_crud.add(self.db, playlist)
        except IntegrityError:
            raise _taken(name) from None
        return playlist.id

    async def update(self, playlist_id: uuid.UUID, wanted: PlaylistSettings) -> bool:
        """Store a playlist's screens and name; every display showing it reads them at its
        next config call. False when no playlist has this id; ValueError as create."""
        name = _checked_name(wanted.name)
        playlist = await playlist_crud.get_for_update(self.db, playlist_id)
        if playlist is None:
            return False
        if await playlist_crud.name_taken(self.db, name, other_than=playlist_id):
            raise _taken(name)
        # A name that reads as it did stays: only a new one is held against the others.
        if _as_drawn(name) != _as_drawn(playlist.name):
            await self._refuse_a_look_alike(name)
        try:
            # As in create: a name another save took since the check is refused, not a 500.
            async with self.db.begin_nested():
                _store(playlist, wanted, name)
                await playlist_crud.add(self.db, playlist)
        except IntegrityError:
            raise _taken(name) from None
        return True

    async def delete(self, playlist_id: uuid.UUID) -> bool:
        """Delete a playlist no display shows; PlaylistInUseError when one does. False when no
        playlist has this id."""
        playlist = await playlist_crud.get_for_update(self.db, playlist_id)
        if playlist is None:
            return False
        showing = await playlist_crud.displays_showing(self.db, playlist_id)
        if showing:
            raise PlaylistInUseError(
                f"{showing} display{'s' if showing != 1 else ''} show"
                f"{'' if showing != 1 else 's'} this playlist: pick another playlist for "
                f"{'them' if showing != 1 else 'it'} first"
            )
        await playlist_crud.delete(self.db, playlist)
        return True
