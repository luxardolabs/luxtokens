"""The admin's playlist pages (luxwx's e-ink playlists): the list, and one playlist's page, where
its name, its default show time and its screens (in order, each with its show time and refresh)
are set."""

import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import FormData

from app.models.enum_model import DevicePage
from app.schemas.admin_schema import DeviceDone, DevicePageView
from app.schemas.device_schema import PlaylistSettings
from app.services.core.device_core_service import (
    DEFAULT_PAGE_SECONDS,
    DEFAULT_ROTATE_SECONDS,
    NAME_MAX,
    PAGE_SECONDS_RANGE,
    offered_pages,
    standard_pages,
)
from app.services.core.playlist_core_service import (
    PlaylistCoreService,
    PlaylistInUseError,
)
from app.services.views.admin_view_service import (
    CONFIRM_ERROR,
    FORM_VALUE_MAX,
    PAGE_LABELS,
    refusals,
)

NO_SCREEN_ERROR = "Add at least one screen"
# On the row of a stored screen this server cannot fill (offered_pages).
KEPT_NOTE = (
    "Kept in the playlist, but not shown: this server has no InfluxDB to read hosts from "
    "(INFLUX__URL, METRIC_HOSTS)."
)
# Added to it when no screen of the playlist can be shown.
STANDARD_NOTE = (
    " Until it has one, a display with this playlist shows the standard screens."
)
NAME_REQUIRED = "Name: give the playlist a name"
# What a playlist's page says after each change (?done=…).
DONE_NOTICES = {
    "saved": "Saved: every display showing it reads it within five minutes.",
    "created": "Created. Pick it for a display on that display's Edit page.",
}


def _fields(form: FormData) -> dict[str, str]:
    """The posted form's text fields, each cut to FORM_VALUE_MAX."""
    return {k: v[:FORM_VALUE_MAX] for k, v in form.multi_items() if isinstance(v, str)}


def _posted_pages(form: FormData) -> list[DevicePage]:
    """The screens the form's rows name (`page`, repeated), in the order sent, each once."""
    known = {p.value: p for p in DevicePage}
    return list(
        dict.fromkeys(
            known[v]
            for k, v in form.multi_items()
            if k == "page" and isinstance(v, str) and v in known
        )
    )


def _row(page: DevicePage, show_for: int | str, seconds: int | str) -> dict[str, Any]:
    """One screen's row, with a note when this server cannot fill the screen now."""
    return {
        "id": page.value,
        "label": PAGE_LABELS[page],
        "show_for": show_for,
        "seconds": seconds,
        "note": None if page in offered_pages() else KEPT_NOTE,
    }


def show_default_label(rotate_seconds: int | str) -> str:
    """What a screen with no show time of its own gets, as its Shows box says it: the default
    show time in seconds, or until swiped for 0 (static/js/playlist-editor.js says the same as
    the admin types)."""
    seconds = str(rotate_seconds).strip()
    if not seconds.isdecimal() or int(seconds) == 0:
        return "until swiped"
    return f"{int(seconds)} s"


@dataclass(frozen=True)
class _Shown:
    """What a playlist's page fills its form with: the name, the default show time (a stored
    number, or the text the admin typed when a save was refused), whether the countdown line
    shows, and the screen rows."""

    name: str
    rotate_seconds: int | str
    show_countdown: bool
    rows: list[dict[str, Any]]


def _no_playlist() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "no such playlist")


def _number(raw: str, label: str, low: int, errors: list[str]) -> int | None:
    """A whole number of seconds the admin typed, from `low` to the longest a screen's time may
    be; None for a blank, an error naming its field for anything else."""
    raw = raw.strip()
    if not raw:
        return None
    longest = PAGE_SECONDS_RANGE[1]
    try:
        seconds = int(raw)
    except ValueError:
        errors.append(f"{label}: enter a whole number")
        return None
    if not low <= seconds <= longest:
        errors.append(f"{label}: enter {low} to {longest} seconds")
        return None
    return seconds


def read_playlist(form: FormData, errors: list[str]) -> PlaylistSettings | None:
    """The playlist form as the admin sent it: its name, default show time, and the screens in
    the order their rows came (`page`, repeated), each row's show time (blank: the default)
    and refresh (blank: the screen's default). None, with `errors`, when it cannot stand."""
    fields = _fields(form)
    pages = _posted_pages(form)
    if not pages:
        errors.append(NO_SCREEN_ERROR)
    cadence: dict[DevicePage, int] = {}
    show_for: dict[DevicePage, int] = {}
    for page in pages:
        label = PAGE_LABELS[page]
        refresh = _number(
            fields.get(f"seconds_{page.value}", ""), f"{label} refresh", 1, errors
        )
        cadence[page] = DEFAULT_PAGE_SECONDS[page] if refresh is None else refresh
        shows = _number(
            fields.get(f"show_for_{page.value}", ""), f"{label} shows for", 1, errors
        )
        if shows is not None:
            show_for[page] = shows
    # 0: each screen stays until swiped.
    rotate = _number(fields.get("rotate_seconds", ""), "Default show time", 0, errors)
    name = fields.get("name", "").strip()
    if not name:
        errors.append(NAME_REQUIRED)
    if errors:
        return None
    try:
        return PlaylistSettings(
            name=name,
            pages=pages,
            page_seconds=cadence,
            page_show_seconds=show_for,
            rotate_seconds=rotate or 0,
            # A checkbox posts only when ticked.
            show_countdown="show_countdown" in fields,
        )
    except ValueError as refused:
        errors.extend(refusals(refused, {}))
        return None


class PlaylistViewService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self._playlists = PlaylistCoreService(db)

    @staticmethod
    def _url(request: Request, name: str, **key: str) -> str:
        return str(request.app.url_path_for(name, **key))

    async def list_context(self, request: Request) -> dict[str, Any]:
        """The Playlists tab: every playlist with its screens and the displays showing it."""
        playlists = await self._playlists.list_playlists()
        return {
            "playlists": [
                {
                    "name": p.name,
                    "screens": p.screens,
                    "displays": p.displays,
                    "created_at": p.created_at,
                    "url": self._url(
                        request, "admin.playlists.edit", playlist_id=str(p.id)
                    ),
                }
                for p in playlists
            ],
            "new_url": self._url(request, "admin.playlists.new"),
            "deleted": request.query_params.get("deleted") == "1",
        }

    @classmethod
    def _stored(cls, wanted: PlaylistSettings) -> _Shown:
        """A stored playlist as its page shows it."""
        return _Shown(
            name=wanted.name,
            rotate_seconds=wanted.rotate_seconds,
            show_countdown=wanted.show_countdown,
            rows=cls._rows(wanted),
        )

    @staticmethod
    def _rows(wanted: PlaylistSettings) -> list[dict[str, Any]]:
        """A stored playlist's screens as the page's rows."""
        return [
            _row(
                page,
                wanted.page_show_seconds.get(page, ""),
                wanted.page_seconds.get(page, DEFAULT_PAGE_SECONDS[page]),
            )
            for page in wanted.pages
        ]

    def _form_context(
        self,
        request: Request,
        shown_as: _Shown,
        playlist_id: uuid.UUID | None,
        errors: list[str] | None = None,
        action_error: str | None = None,
    ) -> dict[str, Any]:
        """A playlist's page (luxwx's playlist editor): its name, default show time and screens
        as rows in order (as stored, or as the admin sent them after a refused save), then the
        screens it does not show, for Add screen."""
        rows = shown_as.rows
        if rows and all(row["note"] for row in rows):
            rows = [{**row, "note": KEPT_NOTE + STANDARD_NOTE} for row in rows]
        shown = {row["id"] for row in rows}
        spare = [
            _row(page, "", DEFAULT_PAGE_SECONDS[page])
            for page in offered_pages()
            if page.value not in shown
        ]
        key = {"playlist_id": str(playlist_id)} if playlist_id else {}
        return {
            "is_new": playlist_id is None,
            "name": shown_as.name,
            "rotate_seconds": shown_as.rotate_seconds,
            "show_default": show_default_label(shown_as.rotate_seconds),
            "show_countdown": shown_as.show_countdown,
            "rows": rows,
            "spare": spare,
            "name_max": NAME_MAX,
            "form_url": (
                self._url(request, "admin.playlists.update", **key)
                if playlist_id
                else self._url(request, "admin.playlists.create")
            ),
            "delete_url": (
                self._url(request, "admin.playlists.delete", **key)
                if playlist_id
                else None
            ),
            "playlists_url": self._url(request, "admin.playlists"),
            "notice": DONE_NOTICES.get(request.query_params.get("done", "")),
            "errors": errors or [],
            "action_error": action_error,
        }

    def new_context(self, request: Request) -> dict[str, Any]:
        """A new playlist's page, starting from the standard screens."""
        wanted = PlaylistSettings(
            name="",
            pages=standard_pages(),
            page_seconds=dict(DEFAULT_PAGE_SECONDS),
            rotate_seconds=DEFAULT_ROTATE_SECONDS,
        )
        return self._form_context(request, self._stored(wanted), None)

    async def edit_context(
        self, request: Request, playlist_id: uuid.UUID
    ) -> dict[str, Any]:
        """A playlist's page; 404 when no playlist has this id."""
        playlist = await self._playlists.get(playlist_id)
        if playlist is None:
            raise _no_playlist()
        return self._form_context(request, self._stored(playlist.settings), playlist.id)

    def _done(self, request: Request, playlist_id: uuid.UUID, done: str) -> DeviceDone:
        url = self._url(request, "admin.playlists.edit", playlist_id=str(playlist_id))
        return DeviceDone(location=f"{url}?done={done}")

    def _refused(
        self,
        request: Request,
        form: FormData,
        playlist_id: uuid.UUID | None,
        errors: list[str],
    ) -> DevicePageView:
        """The page again with what was wrong (422), holding what the admin sent: the name,
        the default show time, and each row in the order sent with the values typed."""
        fields = _fields(form)
        rows = [
            _row(
                page,
                fields.get(f"show_for_{page.value}", ""),
                fields.get(f"seconds_{page.value}", ""),
            )
            for page in _posted_pages(form)
        ]
        typed = _Shown(
            name=fields.get("name", ""),
            rotate_seconds=fields.get("rotate_seconds", ""),
            show_countdown="show_countdown" in fields,
            rows=rows,
        )
        return DevicePageView(
            context=self._form_context(request, typed, playlist_id, errors),
            status_code=422,
        )

    async def create(
        self, request: Request, form: FormData
    ) -> DevicePageView | DeviceDone:
        errors: list[str] = []
        wanted = read_playlist(form, errors)
        if wanted is not None:
            try:
                created = await self._playlists.create(wanted)
            except ValueError as refused:
                errors.append(str(refused))
            else:
                return self._done(request, created, "created")
        return self._refused(request, form, None, errors)

    async def update(
        self, request: Request, playlist_id: uuid.UUID, form: FormData
    ) -> DevicePageView | DeviceDone:
        if await self._playlists.get(playlist_id) is None:
            raise _no_playlist()
        errors: list[str] = []
        wanted = read_playlist(form, errors)
        if wanted is not None:
            try:
                stored = await self._playlists.update(playlist_id, wanted)
            except ValueError as refused:
                errors.append(str(refused))
            else:
                if not stored:
                    raise _no_playlist()
                return self._done(request, playlist_id, "saved")
        return self._refused(request, form, playlist_id, errors)

    async def delete(
        self, request: Request, playlist_id: uuid.UUID, confirmed: bool
    ) -> DevicePageView | DeviceDone:
        """Delete a playlist no display shows, once the admin pressed again to confirm; back to
        the list."""
        playlist = await self._playlists.get(playlist_id)
        if playlist is None:
            raise _no_playlist()
        message: str | None = None if confirmed else CONFIRM_ERROR
        if message is None:
            try:
                deleted = await self._playlists.delete(playlist_id)
            except PlaylistInUseError as refused:
                message = str(refused)
            else:
                if not deleted:
                    raise _no_playlist()
                return DeviceDone(
                    location=f"{self._url(request, 'admin.playlists')}?deleted=1"
                )
        return DevicePageView(
            context=self._form_context(
                request,
                self._stored(playlist.settings),
                playlist_id,
                action_error=message,
            ),
            status_code=422,
        )
