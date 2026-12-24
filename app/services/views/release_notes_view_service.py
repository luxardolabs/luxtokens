"""
Release Notes view service (WEB ONLY; bb-boutique's ReleaseNotesViewService, BOUTIQUE-159).

Builds page context for the Releases page's Release notes tab and its version picker's partial.
Composes ReleaseNotesCoreService - does NOT access CRUD or the filesystem directly.
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.schemas.release_notes_schema import ReleaseEntry
from app.services.core.release_notes_core_service import ReleaseNotesCoreService
from app.services.views._releases_tabs import (
    NOTES,
    neighbours,
    releases_tabs,
    version_url,
)


class ReleaseNotesViewService:
    """Prepare the release notes for the Releases page - WEB ONLY."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.release_notes_service = ReleaseNotesCoreService()

    def get_index_context(
        self, request: Request, version: str | None = None
    ) -> dict[str, Any]:
        """Context for the release-notes tab and its picker partial.

        An unknown version shows the latest entry under a not-found notice.
        """
        entries = self.release_notes_service.list_entries()

        selected: ReleaseEntry | None = None
        found = False
        if entries:
            requested = (
                self.release_notes_service.get_entry(version) if version else None
            )
            found = requested is not None
            selected = requested or entries[0]
        # The Older and Newer buttons either side of the picker.
        older, newer = neighbours(
            [e.version for e in entries], selected.version if selected else None
        )

        return {
            "active_tab": "release_notes",
            "release_tabs": releases_tabs(
                request, NOTES, selected.version if found and selected else None
            ),
            "content_url": str(request.app.url_path_for("releases.notes.content")),
            "empty_label": "No release notes yet.",
            "entries": entries,
            "version_options": [
                {"value": e.version, "label": e.version} for e in entries
            ],
            "selected": selected,
            "older": older,
            "newer": newer,
            "selected_not_found": bool(version) and not found and selected is not None,
            "requested_version": version,
            "push_url": version_url(request, NOTES, selected.version)
            if selected
            else None,
        }
