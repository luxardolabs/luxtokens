"""The Insights page: the agents' context over time and compactions, and the events' figures per
hook, tool, model, agent type, permission decision, MCP transport, skill and slash command."""

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

from app.models.enum_model import InsightRange
from app.services.views.insights_view_service import (
    DEFAULT_RANGE,
    InsightsViewService,
)
from app.web.templates import templates

router = APIRouter()


@router.get("/insights", name="web.insights", response_class=HTMLResponse)
async def insights(
    request: Request,
    range_: Annotated[InsightRange, Query(alias="range")] = DEFAULT_RANGE,
) -> HTMLResponse:
    view = await InsightsViewService.page(request, range_)
    return templates.TemplateResponse(request, "pages/insights.html", {"view": view})
