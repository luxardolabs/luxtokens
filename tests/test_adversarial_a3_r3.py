"""Waiting callers while the store hangs, two keys of one bar that meet, a dimension with nothing
left to choose, and a sender with a few addresses."""

import asyncio
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import (
    HistoryDimension,
    RangePreset,
    StackBy,
)
from app.schemas.device_waiting_schema import WaitingDisplay
from app.schemas.history_schema import HistoryChoice, Period
from app.services.core import breakdowns_core_service as bd
from app.services.core import device_core_service as device_core
from app.services.core import history_core_service as history
from app.services.core import usage_trends_core_service as trends_api
from tests.conftest import store_down
from tests.store_rows import cost, insert

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)
WAITING = 10


# ── 1. Waiting callers while the store hangs ──


class Hangs:
    """A store that answers until `down`, then lets each read hang and fail. `failed` holds the
    span of each hung read, once per span asked."""

    def __init__(self) -> None:
        self.down = False
        self.failed: list[tuple[object, object]] = []

    async def query(
        self, query: object, params: Mapping[str, object]
    ) -> list[dict[str, object]]:
        if not self.down:
            return []
        if query in (history.Q_DAY_COST, bd.Q_REQUEST_DAYS):
            self.failed.append((params["start"], params["stop"]))
        await asyncio.sleep(0.02)
        raise store_down()


@pytest.mark.parametrize(
    "later",
    [timedelta(minutes=5), timedelta(minutes=20)],
    ids=["control-live-due", "live-and-recent-days-due"],
)
async def test_waiting_pages_never_add_a_hanging_stores_timeouts_up(
    monkeypatch: pytest.MonkeyPatch, later: timedelta
) -> None:
    """Every caller asks for the same 30 days, all held; the store hangs. Past 15 minutes the last
    three settled days are due beside today."""
    store = Hangs()
    monkeypatch.setattr(history, "store", store)
    held = history.HistoryCoreService()
    today = history.today(NOW)
    period = Period(first=today - timedelta(days=29), last=today)
    await held.facts(period, NOW)
    store.down = True
    answers = await asyncio.gather(
        *(held.facts(period, NOW + later) for _ in range(WAITING))
    )
    assert all(a.stale for a in answers)
    # One caller's own reads: today, and the recent days when due.
    assert len(store.failed) <= 2, f"{len(store.failed)} hung reads, one after another"


@pytest.mark.parametrize("spans", [1, 2], ids=["control-one-span", "two-spans"])
async def test_waiting_request_counts_never_add_a_hanging_stores_timeouts_up(
    monkeypatch: pytest.MonkeyPatch, spans: int
) -> None:
    store = Hangs()
    store.down = True
    monkeypatch.setattr(bd, "store", store)
    held = bd.BreakdownsCoreService()
    today = history.today(NOW)
    asked = [
        Period(first=today - timedelta(days=7 * (1 + n % spans)), last=today)
        for n in range(WAITING)
    ]
    await asyncio.gather(*(held.requests(p, NOW) for p in asked))
    assert len(store.failed) <= spans, f"{len(store.failed)} hung reads for {spans}"


# ── 2. The trends answer's keys ──


@pytest.mark.parametrize("short", ["b", "…0", "…1"], ids=["control", "at-0", "at-1"])
async def test_a_bars_parts_add_up_to_its_total(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, short: str
) -> None:
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    at = NOW - timedelta(days=2)
    await insert(
        db,
        cost(at, 3.0, repo="r" * 300),
        cost(at + timedelta(minutes=1), 2.0, repo=short),
    )
    answer = await trends_api.UsageTrendsCoreService.trends(
        HistoryChoice(range=RangePreset.D7, stack=StackBy.REPO), NOW
    )
    assert len(answer.series) == 2
    assert len({s.key for s in answer.series}) == 2, [s.key for s in answer.series]
    for bar in answer.bars:
        assert sum(v or 0 for v in bar.parts.values()) == bar.total


# ── 3. Which waiting display goes ──


def test_a_sender_with_25_addresses_does_not_push_out_a_home() -> None:
    """25 addresses holding 8 displays each, all asking; the owner switches one display on. Then
    each address registers twice more (10 in the hour, its limit)."""
    start = NOW

    def one(address: str, second: int) -> WaitingDisplay:
        at = start + timedelta(seconds=second)
        return WaitingDisplay(uuid.uuid4(), address, at, at)

    waiting: list[WaitingDisplay] = []
    arriving = [one(f"10.0.0.{n % 25}", n) for n in range(200)]
    home = one("10.0.0.200", 200)
    arriving += [home, *(one(f"10.0.0.{n % 25}", 201 + n) for n in range(50))]
    for came in arriving:
        now = came.since
        waiting = [w._replace(asked_at=now) for w in waiting]
        while len(waiting) > device_core.UNCLAIMED_KEPT - 1:
            waiting.remove(device_core.first_to_go(waiting, now))
        waiting.append(came)
    assert home.id in {w.id for w in waiting}, "the home's only display was dropped"


# ── 4. A filter with nothing to choose ──


@pytest.mark.parametrize("length", [10, 100], ids=["control", "long"])
async def test_a_dimension_with_nothing_to_choose_is_absent(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, length: int
) -> None:
    """docs/API.md: a dimension with one value or none and nothing chosen is absent."""
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    at = NOW - timedelta(days=2)
    await insert(
        db,
        *(cost(at + timedelta(minutes=n), 1.0, repo=f"{n}" * length) for n in (1, 2)),
    )
    answer = await trends_api.UsageTrendsCoreService.trends(
        HistoryChoice(range=RangePreset.D7), NOW
    )
    offered = answer.filter_values
    repos = offered.get(HistoryDimension.REPO)
    assert repos is None or len(repos) > 1, repos
