"""The Trends page: spend, tokens and code output over any range of days, against the period
before."""

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

from app.core.query_params import FromDayFilter, ToDayFilter
from app.models.enum_model import (
    HistoryDimension,
    RangePreset,
    StackBy,
    TrendGroup,
    TrendMeasure,
)
from app.services.views.trends_view_service import (
    DEFAULT_RANGE,
    HistoryChoice,
    TrendsViewService,
)
from app.web.templates import templates

router = APIRouter()

# A filter dimension's values: the parameter repeated once per value (`?repo=a&repo=b`).
Values = Annotated[list[str] | None, Query()]


@router.get("/trends", name="web.trends", response_class=HTMLResponse)
async def trends(
    request: Request,
    range_: Annotated[RangePreset, Query(alias="range")] = DEFAULT_RANGE,
    first: FromDayFilter = None,
    last: ToDayFilter = None,
    measure: TrendMeasure = TrendMeasure.USD,
    group: TrendGroup = TrendGroup.DAY,
    stack: StackBy = StackBy.PARTS,
    repo: Values = None,
    host: Values = None,
    model: Values = None,
    skill: Values = None,
    mcp: Values = None,
    effort: Values = None,
    source: Values = None,
    user: Values = None,
) -> HTMLResponse:
    given = {
        HistoryDimension.REPO: repo,
        HistoryDimension.HOST: host,
        HistoryDimension.MODEL: model,
        HistoryDimension.SKILL: skill,
        HistoryDimension.MCP: mcp,
        HistoryDimension.EFFORT: effort,
        HistoryDimension.SOURCE: source,
        HistoryDimension.USER: user,
    }
    filters = {d: tuple(values) for d, values in given.items() if values}
    choice = HistoryChoice(
        range=range_,
        first=first,
        last=last,
        measure=measure,
        filters=filters,
        group=group,
        stack=stack,
    )
    view = await TrendsViewService.page(request, choice)
    return templates.TemplateResponse(request, "pages/trends.html", {"view": view})
