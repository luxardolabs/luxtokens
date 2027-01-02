"""The usage reads (docs/API.md, "Usage reads"): what the web page shows, as raw values.

Each read takes a claimed device's key (`Authorization: Bearer <api_key>`); a pending, unclaimed
or disabled device is refused (403), and no key at all is 401. Each read is the page's warm board; when there is
none (no read has succeeded since the start), 503 with Retry-After.
"""

from collections.abc import Awaitable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import ClaimedDevice, require_claimed_device
from app.models.enum_model import (
    BreakdownDimension,
    HistoryDimension,
    HostSort,
    HostSpan,
    StackBy,
    TrendGroup,
    TrendMeasure,
)
from app.schemas.device_schema import DeviceIdentity
from app.schemas.envelope_schema import DataResponse
from app.schemas.history_schema import DEFAULT_RANGE, HistoryChoice
from app.schemas.usage_api_schema import (
    TrendPreset,
    UsageBreakdown,
    UsageHosts,
    UsageInsights,
    UsageOverview,
    UsageRead,
    UsageRequests,
    UsageSessions,
    UsageToday,
    UsageTrends,
)
from app.services.core.history_core_service import HistoryUnavailableError
from app.services.core.insights_core_service import InsightsUnavailableError
from app.services.core.trends_core_service import clean_filters
from app.services.core.usage_api_core_service import UsageApiCoreService
from app.services.core.usage_core_service import UsageUnavailableError, utc_now
from app.services.core.usage_trends_core_service import UsageTrendsCoreService

# Every read: a claimed device's key (docs/API.md, "Usage reads").
router = APIRouter(prefix="/usage", dependencies=[Depends(require_claimed_device)])

# How long a client waits before asking again when there is no board yet.
UNAVAILABLE_RETRY_S = 30


def _answer[T: UsageRead](data: T, device: DeviceIdentity) -> DataResponse[T]:
    """A read's figures, with the version of the reading display's settings."""
    return DataResponse(
        data=data.model_copy(update={"config_version": device.config_version or ""})
    )


async def _served[T: UsageRead](
    read: Awaitable[T], device: DeviceIdentity
) -> DataResponse[T]:
    try:
        return _answer(await read, device)
    except UsageUnavailableError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="usage figures are not available yet",
            headers={"Retry-After": str(UNAVAILABLE_RETRY_S)},
        ) from None


@router.get(
    "/overview",
    name="api.usage.overview",
    response_model=DataResponse[UsageOverview],
)
async def overview(device: ClaimedDevice) -> DataResponse[UsageOverview]:
    """Spend today, this week and this month, the last hour's rate, today's tokens and activity,
    the share by query source, and the last 6 h of spend by model family."""
    return await _served(UsageApiCoreService.overview(), device)


@router.get(
    "/sessions",
    name="api.usage.sessions",
    response_model=DataResponse[UsageSessions],
)
async def sessions(device: ClaimedDevice) -> DataResponse[UsageSessions]:
    """The sessions active in the last few minutes, with their cost and context sizes."""
    return await _served(UsageApiCoreService.sessions(), device)


@router.get(
    "/insights",
    name="api.usage.insights",
    response_model=DataResponse[UsageInsights],
)
async def insights(device: ClaimedDevice) -> DataResponse[UsageInsights]:
    """The last day of the agents' work: the hooks with the most time, the tools, subagent types
    and skills used most (each a typical and slow run where timed), the compactions, and what is
    past a threshold."""
    try:
        return _answer(await UsageApiCoreService.insights(utc_now()), device)
    except InsightsUnavailableError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="usage figures are not available yet",
            headers={"Retry-After": str(UNAVAILABLE_RETRY_S)},
        ) from None


@router.get(
    "/requests",
    name="api.usage.requests",
    response_model=DataResponse[UsageRequests],
)
async def requests(
    device: ClaimedDevice,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> DataResponse[UsageRequests]:
    """The latest requests, newest first."""
    return await _served(UsageApiCoreService.requests(limit), device)


@router.get(
    "/breakdown",
    name="api.usage.breakdown",
    response_model=DataResponse[UsageBreakdown],
)
async def breakdown(
    device: ClaimedDevice,
    by: BreakdownDimension = BreakdownDimension.REPO,
) -> DataResponse[UsageBreakdown]:
    """Today's spend by one tag, largest first."""
    return await _served(UsageApiCoreService.breakdown(by), device)


@router.get(
    "/hosts",
    name="api.usage.hosts",
    response_model=DataResponse[UsageHosts],
)
async def hosts(
    device: ClaimedDevice, span: HostSpan = HostSpan.H6, sort: HostSort = HostSort.NAME
) -> DataResponse[UsageHosts]:
    """Each pinned host's CPU and memory over the span, in equal buckets."""
    return await _served(UsageApiCoreService.hosts(span, sort), device)


@router.get(
    "/today",
    name="api.usage.today",
    response_model=DataResponse[UsageToday],
)
async def today(device: ClaimedDevice) -> DataResponse[UsageToday]:
    """Today's cache use, request times, tools, hooks and code output (Chicago day)."""
    return await _served(UsageApiCoreService.today(), device)


# A filter dimension's values: the parameter repeated once per value (`?repo=a&repo=b`).
Values = Annotated[list[str] | None, Query()]


@router.get(
    "/trends",
    name="api.usage.trends",
    response_model=DataResponse[UsageTrends],
)
async def trends(
    device: ClaimedDevice,
    range_: Annotated[TrendPreset, Query(alias="range")] = DEFAULT_RANGE,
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
) -> DataResponse[UsageTrends]:
    """The Trends page's figures for a preset range: totals against the period before, this
    week and month against the same days before, the bars, their 7-day average, spend by hour of
    the week and the calendar. Each filter keeps only its values."""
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
    choice = HistoryChoice(
        range=range_,
        measure=measure,
        group=group,
        stack=stack,
        filters=clean_filters({d: values or [] for d, values in given.items()}),
    )
    try:
        return _answer(await UsageTrendsCoreService.trends(choice), device)
    except HistoryUnavailableError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="usage history is not available now",
            headers={"Retry-After": str(UNAVAILABLE_RETRY_S)},
        ) from None
