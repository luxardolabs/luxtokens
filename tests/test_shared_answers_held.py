"""An answer several callers share is held the moment its work is done: a caller that asks before
the first one has picked it up finds it held, and starts no second read or adding up."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, date, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import usage_crud
from app.models.enum_model import HistoryDimension, RangePreset
from app.schemas.history_schema import HistoryChoice, HistoryFacts, Period
from app.services.core import history_core_service as history
from app.services.core import usage_trends_core_service as trends
from tests.store_rows import cost, insert

NOW = datetime(2026, 12, 3, 20, tzinfo=UTC)
AT = datetime(2026, 12, 2, 18, tzinfo=UTC)


async def _one_every_turn[T](ask: Callable[[], Awaitable[T]]) -> list[T]:
    """The answers of callers that start one per turn of the event loop until the first has its
    own: some caller asks in every turn between the shared work's end and that answer."""
    first = asyncio.ensure_future(ask())
    callers = [first]
    while not first.done():
        await asyncio.sleep(0)
        callers.append(asyncio.ensure_future(ask()))
    return await asyncio.gather(*callers)


async def test_trends_adds_nothing_up_again_once_the_shared_answer_is_done(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await insert(db, cost(AT, 3.0, repo="luxpm"))
    service = history.HistoryCoreService()
    monkeypatch.setattr(history, "history_core_service", service)

    async def no_hours(*_: object) -> tuple[None, str]:
        return None, history.HOURS_UNREAD

    # With the days held and no hours to wait for, a caller reaches the shared work in the turn
    # it starts.
    monkeypatch.setattr(service, "hours_beside", no_hours)
    trends.UsageTrendsCoreService.forget()
    choice = HistoryChoice(range=RangePreset.D7)
    await trends.UsageTrendsCoreService.trends(choice, NOW)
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
    answers = await _one_every_turn(
        lambda: trends.UsageTrendsCoreService.trends(choice, NOW)
    )
    assert len(answers) > 2
    assert {a.cards.spend.value for a in answers} == {3.0}
    assert len(added_up) == 1


async def test_the_hours_are_not_read_again_once_the_shared_read_is_done(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await insert(db, cost(AT, 3.0))
    reads = []
    whole = usage_crud.hour_sums

    async def hour_sums(
        s: AsyncSession,
        name: str,
        start: datetime,
        stop: datetime,
        filters: Iterable[usage_crud.TagIs],
    ) -> list[usage_crud.Row]:
        reads.append(start)
        return await whole(s, name, start, stop, filters)

    monkeypatch.setattr(usage_crud, "hour_sums", hour_sums)
    service = history.HistoryCoreService()
    week = Period(first=date(2026, 11, 27), last=date(2026, 12, 3))
    grids = await _one_every_turn(lambda: service.hourly(week, {}, NOW))
    assert len(grids) > 2
    assert all([c.usd for c in g.cells] == [3.0] for g in grids)
    assert len(reads) == 1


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
