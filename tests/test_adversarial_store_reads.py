"""The store reads under attack: a NUL in a URL filter value matches nothing (never a 500), a
statement the server cancels or cuts is an outage ("unavailable"), and a wrong statement stays a
defect."""

from collections.abc import Iterable
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import usage_crud
from app.crud.usage_crud import Row, TagIs
from app.models.enum_model import BreakdownDimension, HistoryDimension
from app.schemas.history_schema import Period
from app.services.core import history_core_service as history
from app.services.core import usage_core_service as core
from app.services.views import trends_view_service as trends
from tests.conftest import NOW as BOARD_NOW
from tests.conftest import FakeReader, signed_in_client
from tests.store_rows import cost, insert

NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)
PERIOD = Period(first=date(2026, 11, 27), last=date(2026, 12, 3))


@pytest.fixture
def fresh_history(monkeypatch: pytest.MonkeyPatch) -> history.HistoryCoreService:
    svc = history.HistoryCoreService()
    monkeypatch.setattr(history, "history_core_service", svc)
    monkeypatch.setattr(trends, "utc_now", lambda: NOW)
    return svc


async def test_control_a_plain_filter_value_renders_trends(
    db: AsyncSession, fresh_history: history.HistoryCoreService
) -> None:
    await insert(db, cost(datetime(2026, 12, 2, 18, tzinfo=UTC), 1.0, repo="luxpm"))
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        r = await client.get("/trends", params=[("range", "7d"), ("repo", "luxpm")])
    assert r.status_code == 200


async def test_a_nul_in_a_trends_filter_value_is_not_a_500(
    db: AsyncSession, fresh_history: history.HistoryCoreService
) -> None:
    """An anonymous visitor's `?repo=a%00b`: PostgreSQL text holds no NUL, so the value matches
    nothing and the page renders."""
    await insert(db, cost(datetime(2026, 12, 2, 18, tzinfo=UTC), 1.0, repo="luxpm"))
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        r = await client.get("/trends", params=[("range", "7d"), ("repo", "a\x00b")])
    assert r.status_code == 200


async def test_control_the_hour_grid_reads(
    db: AsyncSession, fresh_history: history.HistoryCoreService
) -> None:
    await insert(db, cost(datetime(2026, 12, 2, 18, tzinfo=UTC), 1.5))
    grid = await fresh_history.hourly(PERIOD, {}, NOW)
    assert [c.usd for c in grid.cells] == [1.5]


async def test_a_cancelled_statement_marks_the_hour_grid_unavailable(
    db: AsyncSession,
    fresh_history: history.HistoryCoreService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store cancels the statement (a server-side statement_timeout, an operator's
    pg_cancel_backend; SQLSTATE class 57, as a restart's admin_shutdown and cannot_connect_now):
    the hour grid is unavailable, not a defect."""
    real = usage_crud.hour_sums

    async def cancelled(
        s: AsyncSession,
        name: str,
        start: datetime,
        stop: datetime,
        filters: Iterable[TagIs],
    ) -> list[Row]:
        await s.execute(text("SELECT pg_cancel_backend(pg_backend_pid()), pg_sleep(5)"))
        return await real(s, name, start, stop, filters)

    monkeypatch.setattr(usage_crud, "hour_sums", cancelled)
    with pytest.raises(history.HistoryUnavailableError):
        await fresh_history.hourly(PERIOD, {HistoryDimension.REPO: ("luxpm",)}, NOW)


async def test_control_the_snapshot_reads_the_store(
    db: AsyncSession, hosts: FakeReader
) -> None:
    await insert(db, cost(datetime(2026, 11, 20, 21, 0, tzinfo=UTC), 2.5))
    snap, stale = await core.usage_core_service.snapshot(
        BreakdownDimension.REPO, now=BOARD_NOW
    )
    assert stale is False


async def test_a_cancelled_statement_makes_the_snapshot_unavailable_not_a_defect(
    db: AsyncSession, hosts: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same on Today's base read: with nothing held, the snapshot says "unavailable"
    (UsageUnavailableError), never a defect the board logs and a request gets as a 500."""
    real = usage_crud.metric_total

    async def cancelled(
        s: AsyncSession, name: str, start: datetime, stop: datetime
    ) -> list[Row]:
        await s.execute(text("SELECT pg_cancel_backend(pg_backend_pid()), pg_sleep(5)"))
        return await real(s, name, start, stop)

    monkeypatch.setattr(usage_crud, "metric_total", cancelled)
    with pytest.raises(core.UsageUnavailableError):
        await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=BOARD_NOW)


async def test_a_wrong_statement_stays_a_defect_not_an_outage(
    db: AsyncSession,
    fresh_history: history.HistoryCoreService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A read the server refuses because the read is wrong (SQLSTATE class 42, a missing table)
    is a defect: it is never shown as the store being unavailable."""

    async def wrong(
        s: AsyncSession,
        name: str,
        start: datetime,
        stop: datetime,
        filters: Iterable[TagIs],
    ) -> list[Row]:
        await s.execute(text("SELECT * FROM no_such_table"))
        return []

    monkeypatch.setattr(usage_crud, "hour_sums", wrong)
    with pytest.raises(ProgrammingError):
        await fresh_history.hourly(PERIOD, {HistoryDimension.REPO: ("luxpm",)}, NOW)
