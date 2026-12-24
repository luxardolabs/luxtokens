"""The page, and the panel partial its htmx refresh swaps in every 30 s."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.models.enum_model import (
    BreakdownDimension,
    DetailView,
    HostSort,
    HostSpan,
)
from app.services.views.dashboard_view_service import DashboardViewService
from app.web.fragments import page_for_document
from app.web.templates import templates

router = APIRouter()


@router.get("/", name="web.dashboard", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    by: BreakdownDimension = BreakdownDimension.REPO,
    detail: DetailView = DetailView.CACHE,
    span: HostSpan = HostSpan.H6,
    sort: HostSort = HostSort.NAME,
) -> HTMLResponse:
    panel = await DashboardViewService.panel(request, by, detail, span, sort)
    return templates.TemplateResponse(request, "pages/dashboard.html", {"panel": panel})


@router.get(
    "/panel",
    name="web.dashboard.panel",
    response_class=HTMLResponse,
    response_model=None,
)
async def dashboard_panel(
    request: Request,
    by: BreakdownDimension = BreakdownDimension.REPO,
    detail: DetailView = DetailView.CACHE,
    span: HostSpan = HostSpan.H6,
    sort: HostSort = HostSort.NAME,
) -> HTMLResponse | RedirectResponse:
    page = page_for_document(request, "web.dashboard")
    if page is not None:
        return page
    panel = await DashboardViewService.panel(request, by, detail, span, sort)
    return templates.TemplateResponse(request, "partials/panel.html", {"panel": panel})
