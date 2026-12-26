"""The figures at their edges: the errors table when masking makes rows alike, a report's link past the
month's end, a snoozed hook whose range cuts its first day, a hook slow by exactly 1 run in 10, a
slow day on a DST day, and what a hook with many repos on each of 30 days costs the event loop."""

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from html import unescape

import httpx
import pytest
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import InsightRange
from app.services.core import insights_core_service as insights
from app.services.core import thresholds_core_service as thresholds
from app.services.core.history_core_service import day_start, today
from app.services.views import insights_view_service as page_view
from tests import test_adversarial_a4_r2_history as history_tests
from tests.conftest import signed_in_client
from tests.store_rows import cost, insert
from tests.test_adversarial_a4_r2_history import Clock, chicago
from tests.test_adversarial_a4_r2_insights import _hook_and_mark, _runs
from tests.test_adversarial_web_routers_admin_router_panel import _export, _kv, _nanos
from tests.test_alert_snooze import still_snoozed

DAY = today(datetime.now(UTC)) - timedelta(days=3)

clock = history_tests.clock  # the fixture


@pytest.fixture
async def client(db: AsyncSession, clock: Clock) -> AsyncIterator[httpx.AsyncClient]:
    insights.InsightsCoreService.forget()
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c
    insights.InsightsCoreService.forget()


# ── 1. Errors that read alike once their addresses are masked ──


@pytest.mark.parametrize(
    "said",
    ["req_{i:05} failed", "user{i:05}@example.com failed"],
    ids=["control-own-text", "own-address"],
)
async def test_errors_alike_once_masked_do_not_fill_the_page(
    client: httpx.AsyncClient, said: str
) -> None:
    """3,000 errors of one instant in one export, through the intake."""
    request = ExportLogsServiceRequest()
    records = request.resource_logs.add().scope_logs.add().log_records
    at = _nanos(60)
    for i in range(3_000):
        record = records.add()
        record.time_unix_nano = at
        record.attributes.extend(
            (
                _kv("event.name", "api_error"),
                _kv("status_code", 500),
                _kv("error", said.format(i=i)),
            )
        )
    await _export(client, "logs", request.SerializeToString())
    html = (await client.get("/insights?range=24h")).text
    table = html.split('id="errors"')[1].split("</section>")[0]
    rows = table.count('<li class="row">')
    assert rows <= page_view.SHOWN + 2, (rows, len(html))


# ── 2. The report's link, followed after midnight ──


@pytest.mark.parametrize("late", [False, True], ids=["control-same-day", "next-day"])
@pytest.mark.parametrize("page", ["trends", "breakdowns"])
async def test_a_months_report_links_that_month(
    client: httpx.AsyncClient, db: AsyncSession, clock: Clock, page: str, late: bool
) -> None:
    """December's report opened at 23:59 on Dec 31; its link clicked then, or at 00:05."""
    await insert(db, cost(chicago(2026, 12, 15), 7.0, repo="luxpm"))
    clock.now = chicago(2026, 12, 31, 23) + timedelta(minutes=59)
    report = unescape((await client.get("/report/2026-12")).text)
    link = re.search(rf'href="(/{page}\?range=[^"]*)"', report)
    assert link is not None
    if late:
        clock.now += timedelta(minutes=6)
    html = unescape((await client.get(link.group(1))).text)
    assert "Dec 1 – Dec 31" in html, link.group(1)


# ── 3. A snooze and the range's cut first day ──


@pytest.mark.parametrize("fast", [800, 1_000], ids=["control-slow-day", "fast-day"])
async def test_no_snooze_comes_back_when_a_days_fast_morning_leaves_the_range(
    db: AsyncSession, fast: int
) -> None:
    """Slow late on the first day; on the second a fast morning, then 100 slow runs. Snoozed at
    23:00 on the last day page. At noon next day, with no run since, the range has lost only the
    fast morning."""
    first, second = day_start(DAY), day_start(DAY + timedelta(days=1))
    await insert(
        db,
        *_runs(first + timedelta(hours=23, minutes=30), 100, 5_000),
        *_runs(second + timedelta(hours=9), fast, 10),
        *_runs(second + timedelta(hours=14), 100, 5_000),
    )
    _, kept = await _hook_and_mark(InsightRange.DAY, second + timedelta(hours=23))
    _, mark = await _hook_and_mark(InsightRange.DAY, second + timedelta(hours=36))
    assert kept is not None and mark is not None
    assert still_snoozed(kept, mark), (kept, mark)


# ── 4. Exactly 1 run in 10 ──


@pytest.mark.parametrize("slow", [11, 10], ids=["control-11", "10-of-100"])
async def test_a_slow_hook_has_a_slow_day(db: AsyncSession, slow: int) -> None:
    """The alert calls the hook slow (its p90 is past the threshold): its one day was slow."""
    noon = day_start(DAY) + timedelta(hours=12)
    await insert(
        db,
        *_runs(noon - timedelta(hours=3), 100 - slow, 1_000),
        *_runs(noon - timedelta(hours=2), slow, 25_000),
    )
    hook, mark = await _hook_and_mark(InsightRange.TODAY, noon)
    assert hook is not None and thresholds.hook_slow(hook) and mark is not None
    assert "Stop slow day" in json.loads(mark), (hook.p90_ms, mark)


@pytest.mark.parametrize("slow", [11, 10], ids=["control-11", "10-of-100"])
async def test_a_hook_slow_again_on_a_later_day_comes_back(
    db: AsyncSession, slow: int
) -> None:
    """today.md: a snoozed alert comes back for "a hook that is slow again on a later day"."""
    noon = day_start(DAY) + timedelta(hours=12)
    earlier = noon - timedelta(days=1)
    await insert(
        db,
        *_runs(earlier - timedelta(hours=2), 100, 25_000),
        *_runs(noon - timedelta(hours=3), 100 - slow, 1_000),
        *_runs(noon - timedelta(hours=2), slow, 25_000),
    )
    _, kept = await _hook_and_mark(InsightRange.TODAY, earlier)
    _, mark = await _hook_and_mark(InsightRange.TODAY, noon)
    assert kept is not None and mark is not None
    assert not still_snoozed(kept, mark), (kept, mark)


# ── 5. A slow day on the day the clocks change ──


@pytest.mark.parametrize("day", [date(2027, 3, 13), date(2027, 3, 14)])
async def test_the_slow_day_is_the_zones_midnight(db: AsyncSession, day: date) -> None:
    end = day_start(day + timedelta(days=1))
    await insert(db, *_runs(end - timedelta(minutes=20), 100, 5_000))
    for now in (end - timedelta(minutes=1), end + timedelta(hours=12)):
        hook, _ = await _hook_and_mark(InsightRange.DAY, now)
        assert hook is not None and hook.slow_day == day_start(day)


# ── 6. One hook, 5,000 repos on each of 30 days ──


@pytest.mark.parametrize("days", [1, 30], ids=["control-1-day", "30-days"])
async def test_what_many_repos_on_each_day_cost(db: AsyncSession, days: int) -> None:
    """How long one read of the 30-day figures, and one served from what is held, keep the event
    loop from everything else."""
    now = day_start(DAY) + timedelta(hours=12)
    await db.execute(
        text(
            "INSERT INTO claude_event (time, name, session_id, host_name, repository, model,"
            " body, attributes, series_key)"
            " SELECT CAST(:at AS timestamptz) - make_interval(days => d),"
            " 'hook_execution_complete', 's', 'h', 'repo' || g, NULL, NULL,"
            " jsonb_build_object('hook_name', 'Stop', 'total_duration_ms', 5000),"
            " md5(g::text || '-' || d::text)"
            " FROM generate_series(1, 5000) g,"
            " generate_series(0, CAST(:days AS int) - 1) d"
        ),
        {"at": now - timedelta(hours=1), "days": days},
    )
    insights.InsightsCoreService.forget()
    stalls: list[float] = []

    async def beat() -> None:
        while True:
            began = time.monotonic()
            await asyncio.sleep(0.005)
            stalls.append(time.monotonic() - began)

    beating = asyncio.create_task(beat())
    told = []
    for _ in range(2):
        stalls.clear()
        await asyncio.sleep(0.02)
        began = time.monotonic()
        found = await insights.InsightsCoreService.figures(InsightRange.MONTH, now)
        took = time.monotonic() - began
        await asyncio.sleep(0.02)
        told.append((round(took, 2), round(max(stalls), 2)))
        assert found.hooks[0].runs == 5_000 * days
    beating.cancel()
    insights.InsightsCoreService.forget()
    # The second answer reads no hook: what is held is only added up again.
    assert told[1][1] < 0.25, f"(took, longest stall) fresh then held: {told}"
