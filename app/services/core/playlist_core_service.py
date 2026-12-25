"""Playlists for the desk displays (luxwx's e-ink playlists): create, change, list and delete
the named screen lists displays point at. A display reads its playlist with its config
(device_core_service.playlist_settings)."""

import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import playlist_crud
from app.models.device_model import DevicePlaylist
from app.schemas.device_schema import Playlist, PlaylistSettings, PlaylistSummary
from app.services.core.device_core_service import (
    NAME_MAX,
    STANDARD_SCREENS_NAME,
    is_device_name,
    known_pages,
    playlist_settings,
)


class PlaylistInUseError(Exception):
    """A playlist a display shows is not deleted: the display would have nothing to show."""


# Drawn with no width: a name holding one reads as the name without it.
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\ufe0e\ufe0f"))


def _as_drawn(name: str) -> str:
    """A name as a page shows it, for telling two apart: no zero-width characters, each run of
    whitespace one space (HTML collapses them), case folded."""
    return " ".join(name.translate(_ZERO_WIDTH).split()).casefold()


def _checked_name(name: str) -> str:
    """The name as stored, or ValueError when a display could not show it, or when it is the
    name the pages give the standard screens (a display with no playlist)."""
    name = name.strip()
    if not is_device_name(name):
        raise ValueError(
            f"a playlist name is 1 to {NAME_MAX} characters of text, one of them visible"
        )
    if _as_drawn(name) == _as_drawn(STANDARD_SCREENS_NAME):
        raise ValueError(
            f"{STANDARD_SCREENS_NAME!r} is what a display with no playlist shows: "
            "give the playlist another name"
        )
    return name


def _taken(name: str) -> ValueError:
    return ValueError(f"a playlist is already named {name!r}")


def _store(playlist: DevicePlaylist, wanted: PlaylistSettings, name: str) -> None:
    playlist.name = name
    playlist.pages = [p.value for p in wanted.pages]
    playlist.page_seconds = {p.value: s for p, s in wanted.page_seconds.items()}
    playlist.page_show_seconds = {
        p.value: s for p, s in wanted.page_show_seconds.items()
    }
    playlist.rotate_seconds = wanted.rotate_seconds
    playlist.show_countdown = wanted.show_countdown


class PlaylistCoreService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def list_playlists(self) -> list[PlaylistSummary]:
        """Every playlist by name: its screens and how many displays show it."""
        return [
            PlaylistSummary(
                id=playlist.id,
                name=playlist.name,
                screens=len(playlist_settings(playlist).pages),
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
        pages = known_pages(playlist.pages) or settings.pages
        return Playlist(
            id=playlist.id, settings=settings.model_copy(update={"pages": pages})
        )

    async def create(self, wanted: PlaylistSettings) -> uuid.UUID:
        """A new playlist; ValueError for a name a display could not show or one taken."""
        name = _checked_name(wanted.name)
        if await playlist_crud.name_taken(self.db, name):
            raise _taken(name)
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
