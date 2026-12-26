"""
Releases (bb-boutique's releases_router, BOUTIQUE-159) - one tabbed page under /releases,
behind the sign-in like every page:
  - /releases               → Release notes (app/release_notes/)
  - /releases/change-logs   → Change log (app/change_logs/)

The version is a `?v=` query parameter; the picker swaps the `*/content` partial and pushes the
canonical URL. HTTP only - logic lives in the view services.
"""

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.web.deps import ChangeLogsView, ReleaseNotesView
from app.web.fragments import page_for_document
from app.web.templates import templates

router = APIRouter(prefix="/releases")

PAGE = "pages/releases/index.html"
CONTENT = "partials/releases/content.html"
# A release's version as its documents are named (CalVer 2026.12.5); anything else reads as
# unknown, however long, and shows the latest.
VersionQuery = Annotated[str | None, Query()]


# --- Release notes tab ---
# route-smoke: covered — the suite requests the full path (/releases).
@router.get("", name="releases.notes", response_class=HTMLResponse)
async def releases_index(
    request: Request, view_service: ReleaseNotesView, v: VersionQuery = None
) -> HTMLResponse:
    """Release notes tab - latest release + version picker."""
    context = view_service.get_index_context(request, v)
    return templates.TemplateResponse(request, PAGE, context)


# route-smoke: covered — the suite requests the full path (/releases/content).
@router.get(
    "/content",
    name="releases.notes.content",
    response_class=HTMLResponse,
    response_model=None,
)
async def releases_content(
    request: Request, view_service: ReleaseNotesView, v: VersionQuery = None
) -> HTMLResponse | RedirectResponse:
    """HTMX partial for the Release notes picker."""
    page = page_for_document(request, "releases.notes")
    if page is not None:
        return page
    context = view_service.get_index_context(request, v)
    response = templates.TemplateResponse(request, CONTENT, context)
    if context["push_url"]:
        response.headers["HX-Push-Url"] = context["push_url"]
    return response


# --- Change log tab ---
# route-smoke: covered — the suite requests the full path (/releases/change-logs).
@router.get("/change-logs", name="releases.changes", response_class=HTMLResponse)
async def releases_change_logs(
    request: Request, view_service: ChangeLogsView, v: VersionQuery = None
) -> HTMLResponse:
    """Change log tab - latest entry + version picker."""
    context = view_service.get_index_context(request, v)
    return templates.TemplateResponse(request, PAGE, context)


# route-smoke: covered — the suite requests the full path (/releases/change-logs/content).
@router.get(
    "/change-logs/content",
    name="releases.changes.content",
    response_class=HTMLResponse,
    response_model=None,
)
async def releases_change_logs_content(
    request: Request, view_service: ChangeLogsView, v: VersionQuery = None
) -> HTMLResponse | RedirectResponse:
    """HTMX partial for the Change log picker."""
    page = page_for_document(request, "releases.changes")
    if page is not None:
        return page
    context = view_service.get_index_context(request, v)
    response = templates.TemplateResponse(request, CONTENT, context)
    if context["push_url"]:
        response.headers["HX-Push-Url"] = context["push_url"]
    return response
