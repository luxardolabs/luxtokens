"""
Docs - the guides in `docs/`, a page each under its section's tab, behind the sign-in like every
page:
  - /docs           → the overview (docs/README.md)
  - /docs/<slug>    → the guide that slug names (docs_core_service.SECTIONS)

HTTP only - logic lives in the view service.
"""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import HTMLResponse

from app.web.deps import DocsView
from app.web.templates import templates

router = APIRouter(prefix="/docs")

PAGE = "pages/docs/index.html"
# A guide's slug (api, hosting); anything else is not found.
Slug = Annotated[str, Path(max_length=20)]


# route-smoke: covered — the suite requests the full path (/docs).
@router.get("", name="docs.index", response_class=HTMLResponse)
async def docs_index(request: Request, view_service: DocsView) -> HTMLResponse:
    """The overview."""
    context = view_service.get_context(request, "")
    if context is None:
        raise HTTPException(status_code=404, detail="No such guide")
    return templates.TemplateResponse(request, PAGE, context)


# route-smoke: covered — the suite requests the full path (/docs/api).
@router.get("/{slug}", name="docs.guide", response_class=HTMLResponse)
async def docs_guide(
    request: Request, view_service: DocsView, slug: Slug
) -> HTMLResponse:
    """One guide by its slug."""
    context = view_service.get_context(request, slug)
    if context is None:
        raise HTTPException(status_code=404, detail="No such guide")
    return templates.TemplateResponse(request, PAGE, context)
