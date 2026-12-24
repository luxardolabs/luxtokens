"""Web dependencies: the pages' view services (ported from luxcapital app/web/deps.py). The
signed-in user is the session gate's `signed_in` (app/web/session_gate.py)."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.services.views.admin_view_service import AdminViewService
from app.services.views.change_logs_view_service import ChangeLogsViewService
from app.services.views.docs_view_service import DocsViewService
from app.services.views.playlist_view_service import PlaylistViewService
from app.services.views.release_notes_view_service import ReleaseNotesViewService

DbSession = Annotated[AsyncSession, Depends(get_db, scope="function")]


def get_admin_view_service(db: DbSession) -> AdminViewService:
    return AdminViewService(db)


AdminView = Annotated[AdminViewService, Depends(get_admin_view_service)]


def get_playlist_view_service(db: DbSession) -> PlaylistViewService:
    return PlaylistViewService(db)


PlaylistView = Annotated[PlaylistViewService, Depends(get_playlist_view_service)]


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
