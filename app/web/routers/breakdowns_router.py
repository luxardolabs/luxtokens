"""The Breakdowns page: the history's figures per value of one dimension (or pair of values of
two) over any range of days, against the period before; and the monthly report, one calendar
month at /report/YYYY-MM."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BeforeValidator

from app.core.query_params import FromDayFilter, ToDayFilter, empty_to_none
from app.models.enum_model import BreakdownSort, HistoryDimension, RangePreset
from app.services.views.breakdowns_view_service import (
    DEFAULT_BY,
    DEFAULT_SORT,
    BreakdownChoice,
    BreakdownsViewService,
)
from app.services.views.report_view_service import (
    ReportViewService,
    answered_month,
    current_month_url,
)
from app.services.views.trends_view_service import DEFAULT_RANGE, HistoryChoice
from app.web.templates import templates

router = APIRouter()

# A filter dimension's values: the parameter repeated once per value (`?repo=a&repo=b`).
Values = Annotated[list[str] | None, Query()]
# The second dimension: absent or empty is none.
ThenFilter = Annotated[HistoryDimension | None, BeforeValidator(empty_to_none), Query()]


@router.get("/breakdowns", name="web.breakdowns", response_class=HTMLResponse)
async def breakdowns_page(
    request: Request,
    range_: Annotated[RangePreset, Query(alias="range")] = DEFAULT_RANGE,
    first: FromDayFilter = None,
    last: ToDayFilter = None,
    by: HistoryDimension = DEFAULT_BY,
    then: ThenFilter = None,
    sort: BreakdownSort = DEFAULT_SORT,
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
    choice = BreakdownChoice(
        history=HistoryChoice(
            range=range_,
            first=first,
            last=last,
            filters={d: tuple(values) for d, values in given.items() if values},
        ),
        by=by,
        then=then,
        sort=sort,
    )
    view = await BreakdownsViewService.page(request, choice)
    return templates.TemplateResponse(request, "pages/breakdowns.html", {"view": view})


@router.get("/report", name="web.report.current")
async def current_report(request: Request) -> RedirectResponse:
    """This month's report."""
    return RedirectResponse(current_month_url(request), status_code=302)


@router.get("/report/{month}", name="web.report", response_class=HTMLResponse)
async def report_page(
    request: Request,
    month: str,
) -> HTMLResponse:
    """One calendar month's report; 404 for a month not written YYYY-MM, before the year the data
    starts in, or not started yet."""
    first = answered_month(month)
    if first is None:
        raise HTTPException(status_code=404, detail="No such month")
    view = await ReportViewService.page(request, first)
    return templates.TemplateResponse(request, "pages/report.html", {"view": view})
