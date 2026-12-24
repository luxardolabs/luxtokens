"""
Change Logs view service (WEB ONLY; bb-boutique's ChangelogViewService, BOUTIQUE-159).

Builds page context for the Releases page's Change log tab and its version picker's partial.
Composes ChangeLogsCoreService - does NOT access CRUD or the filesystem directly.
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.schemas.change_logs_schema import ChangeLogEntry
from app.services.core.change_logs_core_service import ChangeLogsCoreService
from app.services.views._releases_tabs import (
    CHANGES,
    neighbours,
    releases_tabs,
    version_url,
)


class ChangeLogsViewService:
    """Prepare the technical change logs for the Releases page - WEB ONLY."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.change_logs_service = ChangeLogsCoreService()

    def get_index_context(
        self, request: Request, version: str | None = None
    ) -> dict[str, Any]:
        """Context for the change-log tab and its picker partial.

        An unknown version shows the latest entry under a not-found notice.
        """
        entries = self.change_logs_service.list_entries()

        selected: ChangeLogEntry | None = None
        found = False
        if entries:
            requested = self.change_logs_service.get_entry(version) if version else None
            found = requested is not None
            selected = requested or entries[0]
        # The Older and Newer buttons either side of the picker.
        older, newer = neighbours(
            [e.version for e in entries], selected.version if selected else None
        )

        return {
            "active_tab": "change_logs",
            "release_tabs": releases_tabs(
                request, CHANGES, selected.version if found and selected else None
            ),
            "content_url": str(request.app.url_path_for("releases.changes.content")),
            "empty_label": "No change logs yet.",
            "entries": entries,
            "version_options": [
                {"value": e.version, "label": e.version} for e in entries
            ],
            "selected": selected,
            "older": older,
            "newer": newer,
            "selected_not_found": bool(version) and not found and selected is not None,
            "requested_version": version,
            "push_url": version_url(request, CHANGES, selected.version)
            if selected
            else None,
        }
