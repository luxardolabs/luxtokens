"""A period before that holds the data's first day, a read's failure and a caller that needs other
days, the snooze mark of the hooks alert, and the context chart's dots past its 100 lines. Each
case has its control."""

import asyncio
import re
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import InsightRange
from app.schemas.history_schema import Period
from app.schemas.insights_schema import (
    AgentSeries,
    Alert,
    CompactionRow,
    ContextPoint,
    HookLine,
)
from app.services.core import breakdowns_core_service as bd
from app.services.core import history_core_service as history
from app.services.core import thresholds_core_service as thresholds
from app.services.views import breakdowns_view_service as bd_view
from app.services.views.context_chart_view_service import ContextChartViewService
from tests.conftest import signed_in_client, store_down
from tests.store_rows import cost, insert
from tests.test_alert_snooze import still_snoozed
from tests.test_thresholds import _hook

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)


# ── 1. The data's first day, which starts at 14:38 ──


@pytest_asyncio.fixture
async def client(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr(bd_view, "utc_now", lambda: NOW)
    monkeypatch.setattr(bd, "utc_now", lambda: NOW)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(bd, "breakdowns_core_service", bd.BreakdownsCoreService())
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


@pytest.mark.parametrize(
    ("first", "last"),
    [
        (date(2026, 11, 22), date(2026, 11, 22)),
        (date(2026, 11, 21), date(2026, 11, 21)),
        (date(2026, 11, 22), date(2026, 11, 23)),
    ],
    ids=["control-second-day", "day-after-the-first", "two-days"],
)
async def test_a_steady_spend_is_no_rise_against_the_datas_first_day(
    client: httpx.AsyncClient, db: AsyncSession, first: date, last: date
) -> None:
    """$1 every hour from the first hour after DATA_FLOOR (Nov 20, 14:38 in Chicago)."""
    start = datetime(2026, 11, 20, 21, tzinfo=UTC)
    await insert(
        db, *(cost(start + timedelta(hours=n), 1.0, repo="luxpm") for n in range(120))
    )
    params = {"range": "custom", "from": first.isoformat(), "to": last.isoformat()}
    html = (await client.get("/breakdowns", params=params)).text
    main = re.sub(r"<[^>]+>", " ", html.split('class="history page"')[1])
    assert f"${24 * ((last - first).days + 1)}.00" in main
    rises = re.findall(r"▲ \d+%", main)
    assert not rises, f"{rises} of a steady spend"


# ── 2. A failure shared with a caller that needs other days ──


class OldDaysHang:
    """A store whose reads of days before Dec 1 fail, once let go; every other read answers."""

    def __init__(self) -> None:
        self.reading_old = asyncio.Event()
        self.let_go = asyncio.Event()

    async def query(
        self, _query: object, params: Mapping[str, object]
    ) -> list[dict[str, object]]:
        start = params["start"]
        assert isinstance(start, datetime)
        if start < datetime(2026, 12, 1, tzinfo=UTC):
            self.reading_old.set()
            await self.let_go.wait()
            raise store_down()
        return []


@pytest.mark.parametrize("waits", [False, True], ids=["control-after", "while-waiting"])
async def test_an_old_months_failure_does_not_take_today_down(
    monkeypatch: pytest.MonkeyPatch, waits: bool
) -> None:
    """One page asks for Nov 21 on, whose oldest days cannot be read; another asks for the last
    two days, which can."""
    store = OldDaysHang()
    monkeypatch.setattr(history, "store", store)
    held = history.HistoryCoreService()
    today = history.today(NOW)
    recent = Period(first=today - timedelta(days=1), last=today)

    old = asyncio.create_task(
        held.facts(Period(first=date(2026, 11, 21), last=today), NOW)
    )
    await store.reading_old.wait()
    if waits:
        asked = asyncio.create_task(held.facts(recent, NOW))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        store.let_go.set()
    else:
        store.let_go.set()
        await asyncio.wait([old])
        asked = asyncio.create_task(held.facts(recent, NOW))
    [failed, answer] = await asyncio.gather(old, asked, return_exceptions=True)
    assert isinstance(failed, history.HistoryUnavailableError)
    assert not isinstance(answer, BaseException), repr(answer)
    assert not answer.stale


@pytest.mark.parametrize("waits", [False, True], ids=["control-after", "while-waiting"])
async def test_an_old_spans_failure_does_not_drop_the_recent_requests(
    monkeypatch: pytest.MonkeyPatch, waits: bool
) -> None:
    store = OldDaysHang()
    monkeypatch.setattr(bd, "store", store)
    held = bd.BreakdownsCoreService()
    today = history.today(NOW)
    recent = Period(first=today - timedelta(days=1), last=today)
    old = asyncio.create_task(
        held.requests(Period(first=date(2026, 11, 21), last=today), NOW)
    )
    await store.reading_old.wait()
    if waits:
        asked = asyncio.create_task(held.requests(recent, NOW))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        store.let_go.set()
    else:
        store.let_go.set()
        await asyncio.wait([old])
        asked = asyncio.create_task(held.requests(recent, NOW))
    assert await old is None
    answer = await asked
    assert answer is not None and (answer.facts, answer.stale) == ([], False)


# ── 3. The hooks alert's mark ──


def _alert(hooks: list[HookLine], span: InsightRange = InsightRange.TODAY) -> Alert:
    [found] = thresholds.findings(hooks, [], [], [], span=span)
    return found


def _stalled(n: int, at: datetime, total_ms: float) -> HookLine:
    return _hook(
        f"PreToolUse:T{n:02}",
        10.0,
        slow_runs=1,
        last_run=at,
        last_slow=at,
        total_ms=total_ms,
    )


@pytest.mark.parametrize("hooks", [10, 11], ids=["control-10", "11"])
def test_a_new_stall_of_the_least_hook_brings_the_alert_back(hooks: int) -> None:
    """Every hook stalled once, snoozed; a minute later the one with the least time stalls
    again."""
    before = [_stalled(n, NOW, 90_000.0 - n) for n in range(hooks)]
    later = NOW + timedelta(minutes=1)
    after = [*before[:-1], _stalled(hooks - 1, later, 90_000.0 - hooks)]
    first, second = _alert(before), _alert(after)
    assert second.last == later  # the row says "last" at the new stall
    assert not still_snoozed(first.mark, second.mark)


@pytest.mark.parametrize("hooks", [10, 11], ids=["control-10", "11"])
def test_a_hook_that_only_ran_more_does_not_bring_the_alert_back(hooks: int) -> None:
    """The least hook ran more, with no new stall, and now has the most time."""
    before = [_stalled(n, NOW, 90_000.0 - n) for n in range(hooks)]
    after = [*before[:-1], _stalled(hooks - 1, NOW, 95_000.0)]
    assert still_snoozed(_alert(before).mark, _alert(after).mark)


@pytest.mark.parametrize("days", [0, 1], ids=["control-same-day", "next-day"])
def test_a_hook_that_got_faster_does_not_bring_the_alert_back(days: int) -> None:
    """A slow run of 6 s, snoozed; then one of 4 s."""
    before = _alert([_hook("Stop", 6000.0, last_run=NOW)])
    after = _alert([_hook("Stop", 4000.0, last_run=NOW + timedelta(days=days))])
    assert still_snoozed(before.mark, after.mark)


@pytest.mark.parametrize("month_p90", [4000.0, 9000.0], ids=["control", "slower-month"])
def test_a_hook_slower_today_comes_back_after_a_snooze_on_the_month(
    month_p90: float,
) -> None:
    """Snoozed over 30 days; then today's slow run goes from 4 s to 8 s."""
    month = _alert([_hook("Stop", month_p90, last_run=NOW)], InsightRange.MONTH)
    today = _alert([_hook("Stop", 8000.0, last_run=NOW + timedelta(hours=1))])
    assert not still_snoozed(month.mark, today.mark)


# ── 4. The dots of the agents the chart leaves out ──


@pytest.mark.parametrize("others", [99, 100], ids=["control-100-agents", "101"])
def test_a_dot_is_at_the_context_its_compaction_left(others: int) -> None:
    """An old session compacted to 300k tokens; `others` later sessions of 1k."""
    start = NOW - timedelta(days=30)

    def agent(session: str, at: datetime, tokens: int) -> AgentSeries:
        return AgentSeries(
            session_id=session,
            main=True,
            label="main",
            model="claude-opus-5-5",
            host="host10",
            repo="luxpm",
            points=[ContextPoint(at=at, tokens=tokens)],
        )

    compacted = start + timedelta(days=1)
    chart = ContextChartViewService.chart(
        [
            agent("old", compacted, 900_000),
            *(agent(f"s{n}", NOW - timedelta(hours=1), 1_000) for n in range(others)),
        ],
        [
            CompactionRow(
                at=compacted,
                session_id="old",
                host="host10",
                repo="luxpm",
                trigger="auto",
                succeeded=True,
                before=900_000,
                after=300_000,
            )
        ],
        start,
        NOW,
        1000.0,
        200.0,
        timedelta(hours=16),
    )
    assert len(chart.lines) == 100
    top = chart.grid[-1].value
    assert all((m.after or 0) <= top for m in chart.marks), (
        f"a dot of 300,000 tokens on a scale that ends at {top:,.0f}"
    )
