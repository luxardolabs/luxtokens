"""An answer several callers share is held the moment its work is done: a caller that asks before
the first one has picked it up finds it held, and starts no second read or adding up."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, date, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import HistoryDimension, RangePreset
from app.schemas.history_schema import (
    HistoryChoice,
    HistoryFacts,
    HourGrid,
    Period,
)
from app.services.core import history_core_service as history
from app.services.core import usage_trends_core_service as trends
from app.services.core._usage_shared_reads import SharedRead
from tests.store_rows import cost, insert

NOW = datetime(2026, 12, 3, 20, tzinfo=UTC)
AT = datetime(2026, 12, 2, 18, tzinfo=UTC)


class FirstHeldBack[K, V](SharedRead[K, V]):
    """The first caller's work is done, and the caller goes on only when `go` is set."""

    def __init__(self) -> None:
        super().__init__(0)
        self.asked = 0
        self.done = asyncio.Event()
        self.go = asyncio.Event()

    async def get(self, key: K, read: Callable[[], Awaitable[V]]) -> V:
        self.asked += 1
        first = self.asked == 1
        answer = await super().get(key, read)
        if first:
            self.done.set()
            await self.go.wait()
        return answer


async def test_trends_adds_nothing_up_again_once_the_shared_answer_is_done(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await insert(db, cost(AT, 3.0, repo="luxpm"))
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    shared = FirstHeldBack[tuple[object, ...], trends.Worked]()
    monkeypatch.setattr(trends, "_WORKED", shared)
    trends.UsageTrendsCoreService.forget()
    added_up = []
    whole = history.filter_values

    def filter_values(
        facts: HistoryFacts,
        period: Period,
        filters: history.Filters,
        dimensions: Iterable[HistoryDimension],
    ) -> dict[HistoryDimension, list[str]]:
        added_up.append(period)
        return whole(facts, period, filters, dimensions)

    monkeypatch.setattr(history, "filter_values", filter_values)
    choice = HistoryChoice(range=RangePreset.D7)
    ask = trends.UsageTrendsCoreService.trends
    first = asyncio.create_task(ask(choice, NOW))
    await asyncio.wait_for(shared.done.wait(), 30)
    second = await ask(choice, NOW)
    shared.go.set()
    assert (await first).cards.spend.value == second.cards.spend.value == 3.0
    assert len(added_up) == 1


async def test_the_hours_are_not_read_again_once_the_shared_read_is_done(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await insert(db, cost(AT, 3.0))
    service = history.HistoryCoreService()
    shared = FirstHeldBack[history.HourKey, HourGrid]()
    monkeypatch.setattr(service, "_hourly_reads", shared)
    week = Period(first=date(2026, 11, 27), last=date(2026, 12, 3))
    first = asyncio.create_task(service.hourly(week, {}, NOW))
    await asyncio.wait_for(shared.done.wait(), 30)
    second = await service.hourly(week, {}, NOW)
    shared.go.set()
    assert await first == second
    assert [c.usd for c in second.cells] == [3.0]
    assert shared.asked == 1


@pytest.mark.parametrize("longer_first", [False, True])
async def test_each_range_says_itself_whether_its_hours_are_cut_short(
    db: AsyncSession, longer_first: bool
) -> None:
    """The last 90 days and a longer range ending the same day read the same hours."""
    now = datetime(2027, 6, 1, 18, tzinfo=UTC)
    today = date(2027, 6, 1)
    longer = Period(first=date(2027, 1, 1), last=today)
    exact = history.hours_reach(longer, now)
    service = history.HistoryCoreService()
    clipped = {
        period.first: (await service.hourly(period, {}, now)).clipped
        for period in ((longer, exact) if longer_first else (exact, longer))
    }
    assert clipped == {longer.first: True, exact.first: False}
