"""Web dependencies: the pages' view services (ported from luxcapital app/web/deps.py). The
signed-in user is the session gate's `signed_in` (app/web/session_gate.py)."""

from typing import Annotated

from fastapi import Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.database import get_db
from app.models.enum_model import HostSpan, ServerSort
from app.services.views.admin_view_service import AdminViewService
from app.services.views.change_logs_view_service import ChangeLogsViewService
from app.services.views.docs_view_service import DocsViewService
from app.services.views.playlist_view_service import PlaylistViewService
from app.services.views.release_notes_view_service import ReleaseNotesViewService
from app.services.views.servers_view_service import ServersChoice, ServersViewService

DbSession = Annotated[AsyncSession, Depends(get_db, scope="function")]


def get_admin_view_service(db: DbSession) -> AdminViewService:
    return AdminViewService(db)


AdminView = Annotated[AdminViewService, Depends(get_admin_view_service)]


def get_playlist_view_service(db: DbSession) -> PlaylistViewService:
    return PlaylistViewService(db)


PlaylistView = Annotated[PlaylistViewService, Depends(get_playlist_view_service)]


def get_servers_view_service(db: DbSession) -> ServersViewService:
    return ServersViewService(db)


ServersPageView = Annotated[ServersViewService, Depends(get_servers_view_service)]

SERVER_NAME_MAX = 255


def get_servers_choice(
    sort: ServerSort = ServerSort.NAME,
    span: HostSpan = HostSpan.H6,
    q: Annotated[str, Query(max_length=SERVER_NAME_MAX)] = "",
    open_: Annotated[str, Query(alias="open", max_length=SERVER_NAME_MAX)] = "",
) -> ServersChoice:
    """The view of the Servers page its address names; not found while there is no server to
    show."""
    if not settings.servers_shown:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return ServersChoice(sort=sort, span=span, query=q.strip(), open=open_)


ServersPageChoice = Annotated[ServersChoice, Depends(get_servers_choice)]


def get_release_notes_view_service(db: DbSession) -> ReleaseNotesViewService:
    return ReleaseNotesViewService(db)


ReleaseNotesView = Annotated[
    ReleaseNotesViewService, Depends(get_release_notes_view_service)
]


def get_change_logs_view_service(db: DbSession) -> ChangeLogsViewService:
    return ChangeLogsViewService(db)


ChangeLogsView = Annotated[ChangeLogsViewService, Depends(get_change_logs_view_service)]


def get_docs_view_service() -> DocsViewService:
    return DocsViewService()


DocsView = Annotated[DocsViewService, Depends(get_docs_view_service)]
