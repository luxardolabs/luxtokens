"""Insights over today (`/insights?range=today`): the display zone's day so far, the span Today's
alerts count, so an alert's "Insights →" opens a page that counts what the alert counted. The
last 24 hours' by-day tables reach back to yesterday's midnight; today's start at today's."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import InsightRange
from app.services.core import insights_core_service as insights
from app.services.core import thresholds_core_service as thresholds
from app.services.core.history_core_service import day_start, today
from tests.conftest import signed_in_client
from tests.store_rows import event, insert

# A fixed hour of a past day, so "today" and "yesterday" never move under the test.
MIDNIGHT = day_start(today(datetime.now(UTC)) - timedelta(days=2))
NOW = MIDNIGHT + timedelta(hours=3)


def _mcp(at: datetime, status: str) -> object:
    return event(
        "mcp_server_connection",
        at,
        {"transport_type": "stdio", "status": status},
        session="s1",
        host="host10.example.net",
        repo="luxtokens",
    )


async def _seed(db: AsyncSession) -> None:
    """Yesterday evening 70 good connections; today 3 of 10 failed (30%, past 5%)."""
    yesterday = MIDNIGHT - timedelta(hours=2)
    morning = MIDNIGHT + timedelta(hours=1)
    await insert(
        db,
        *(_mcp(yesterday + timedelta(seconds=i), "connected") for i in range(70)),
        *(_mcp(morning + timedelta(seconds=i), "failed") for i in range(3)),
        *(_mcp(morning + timedelta(seconds=10 + i), "connected") for i in range(7)),
    )


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


async def test_today_counts_from_today_s_midnight(db: AsyncSession) -> None:
    await _seed(db)
    found = await insights.InsightsCoreService.read(InsightRange.TODAY, NOW)
    assert found.start == MIDNIGHT and found.days_from == MIDNIGHT
    [mcp] = found.mcp
    assert (mcp.count, mcp.failures) == (10, 3)
    assert thresholds.mcp_hot(found.mcp)


async def test_the_last_24_hours_by_day_reach_back_to_yesterday(
    db: AsyncSession,
) -> None:
    """Why Today's alert needs today's page: yesterday's tries dilute the share under 5%."""
    await _seed(db)
    found = await insights.InsightsCoreService.read(InsightRange.DAY, NOW)
    [mcp] = found.mcp
    assert (mcp.count, mcp.failures) == (80, 3)
    assert not thresholds.mcp_hot(found.mcp)


async def test_the_page_offers_today_and_marks_it_chosen(
    client: httpx.AsyncClient,
) -> None:
    page = await client.get("/insights?range=today")
    assert page.status_code == 200
    nav = page.text.split('aria-label="Range">')[1].split("</nav>")[0]
    assert (
        '<a class="on" href="/insights?range=today" aria-current="true">today</a>'
        in nav
    )
    # Today first, then the spans that end now.
    assert nav.index(">today<") < nav.index(">24 hours<")


async def test_figures_for_today_read_from_today_s_midnight(db: AsyncSession) -> None:
    await _seed(db)
    found = await insights.InsightsCoreService.figures(InsightRange.TODAY, NOW)
    [mcp] = found.mcp
    assert (mcp.count, mcp.failures) == (10, 3)
