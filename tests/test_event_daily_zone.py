"""Migration 020 on the real test database: the events' daily rollup counts its days in
DEFAULT_TIMEZONE, a rollup already in that zone is left as it is, and a rebuild that would lose a
day refuses, changing nothing. The start warns when the setting and the rollup disagree."""

import importlib.util
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import ModuleType
from zoneinfo import ZoneInfo

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.crud import database_crud, telemetry_crud, usage_crud
from app.schemas.history_schema import Period
from app.schemas.telemetry_schema import EventRecord
from app.services.core import history_core_service as history
from app.services.core.breakdowns_core_service import (
    BreakdownsCoreService,
    total_requests,
)
from app.services.core.database_core_service import DatabaseCoreService
from app.services.core.first_day_core_service import FirstDayCoreService
from tests.store_rows import cost, event, insert

MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "020_event_daily_zone.py"
)
CHICAGO = "America/Chicago"
TOKYO = "Asia/Tokyo"
# A recent day: the migration measures its reach from now.
DAY = datetime.now(UTC).date() - timedelta(days=3)


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_020", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _migrate(db: AsyncSession, direction: str = "upgrade") -> None:
    def run(session: Session) -> None:
        module = _migration()
        module.op = Operations(MigrationContext.configure(session.connection()))
        getattr(module, direction)()

    await db.run_sync(run)


def _request(at: datetime, key: str) -> EventRecord:
    return EventRecord(
        time=at,
        name="api_request",
        session_id="s1",
        host_name="host10",
        repository="luxtokens",
        model="claude-opus-5-5",
        body=None,
        attributes={"effort": "high"},
        series_key=key,
    )


def _at(day: date, hour: int, zone: str) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=ZoneInfo(zone))


async def _materialized(db: AsyncSession) -> tuple[str, str]:
    """The rollup's materialized table and its partial view."""
    row = (
        await db.execute(
            text(
                "SELECT format('%I.%I', h.schema_name, h.table_name),"
                " format('%I.%I', c.partial_view_schema, c.partial_view_name)"
                " FROM _timescaledb_catalog.continuous_agg c"
                " JOIN _timescaledb_catalog.hypertable h ON h.id = c.mat_hypertable_id"
                " WHERE c.user_view_name = 'claude_event_daily'"
            )
        )
    ).one()
    return str(row[0]), str(row[1])


async def _materialize(db: AsyncSession) -> None:
    """What a refresh stores (a refresh itself cannot run in the test's transaction)."""
    table, partial = await _materialized(db)
    await db.execute(text(f"INSERT INTO {table} SELECT * FROM {partial}"))


async def _days(db: AsyncSession, zone: str) -> dict[date, float]:
    rows = await usage_crud.request_day_counts(
        db, _at(DAY - timedelta(days=2), 0, zone), _at(DAY + timedelta(days=3), 0, zone)
    )
    days: dict[date, float] = {}
    for row in rows:
        at, n = row["_time"], row["_value"]
        assert isinstance(at, datetime) and isinstance(n, float)
        local = at.astimezone(ZoneInfo(zone))
        assert local.hour == 0, "a day starts at the zone's midnight"
        days[local.date()] = days.get(local.date(), 0.0) + n
    return days


async def test_a_server_in_another_zone_counts_its_own_days(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "default_timezone", TOKYO)
    await telemetry_crud.insert_events(
        db,
        [
            _request(_at(DAY, 1, TOKYO), "first-hour"),
            _request(_at(DAY, 23, TOKYO), "last-hour"),
            _request(_at(DAY + timedelta(days=1), 1, TOKYO), "next-day"),
        ],
    )
    await _materialize(db)

    await _migrate(db)

    assert await database_crud.rollup_zone(db) == TOKYO
    assert await _days(db, TOKYO) == {DAY: 2.0, DAY + timedelta(days=1): 1.0}
    policies = await db.execute(
        text(
            "SELECT count(*) FROM timescaledb_information.jobs"
            " WHERE proc_name = 'policy_refresh_continuous_aggregate'"
        )
    )
    assert policies.scalar_one() == 1
    # An index on a group column would fail every refresh on one long tag (migration 018).
    table, _ = await _materialized(db)
    indexes = await db.execute(
        text(
            "SELECT indexdef FROM pg_indexes"
            " WHERE format('%I.%I', schemaname, tablename) = :table"
        ),
        {"table": table},
    )
    assert [i for i in indexes.scalars() if not i.endswith("(day DESC)")] == []


@pytest.mark.parametrize("name", [CHICAGO, "US/Central"])
async def test_a_rollup_already_in_the_zone_is_left_as_it_is(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    name: str,
) -> None:
    """By any of the zone's names, and the start then warns of nothing."""
    before = await _materialized(db)
    monkeypatch.setattr(settings, "default_timezone", name)

    await _migrate(db)
    with caplog.at_level(logging.WARNING):
        await DatabaseCoreService(db).check_rollup_zone()

    assert await _materialized(db) == before
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


async def test_the_downgrade_returns_to_the_first_zone(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "default_timezone", TOKYO)
    await _migrate(db)
    await _migrate(db, "downgrade")
    assert await database_crud.rollup_zone(db) == CHICAGO


@pytest.mark.parametrize("age_days", [3, 28, 32])
async def test_a_rebuild_that_would_lose_a_day_changes_nothing(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, age_days: int
) -> None:
    """3 days: the day's raw events are gone. 32 days: they are there, but the refresh policy
    would never materialize the day again. 28 days: nor all of it, since the new zone's day it
    falls in starts before the policy's reach."""
    monkeypatch.setattr(settings, "default_timezone", TOKYO)
    at = datetime.now(UTC) - timedelta(days=age_days)
    await telemetry_crud.insert_events(db, [_request(at, "kept-by-the-rollup")])
    await _materialize(db)
    if age_days == 3:
        await db.execute(text("DELETE FROM claude_event WHERE time = :at"), {"at": at})
    before = await _materialized(db)

    with pytest.raises(RuntimeError, match="nothing was changed"):
        await _migrate(db)

    assert await _materialized(db) == before
    assert await database_crud.rollup_zone(db) == CHICAGO


async def test_the_start_warns_when_the_setting_left_the_rollups_zone(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        await DatabaseCoreService(db).check_rollup_zone()
        assert caplog.records == []
        monkeypatch.setattr(settings, "default_timezone", TOKYO)
        await DatabaseCoreService(db).check_rollup_zone()
    [record] = caplog.records
    assert CHICAGO in record.getMessage() and TOKYO in record.getMessage()


@pytest.mark.parametrize("zone", [CHICAGO, TOKYO, "America/Los_Angeles"])
async def test_the_first_days_requests_count_when_the_rollup_is_another_zones(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, zone: str
) -> None:
    """The rollup is Chicago's, whose day holding the server's first request starts before the
    server's first day does."""
    monkeypatch.setattr(settings, "default_timezone", zone)
    service = FirstDayCoreService()
    monkeypatch.setattr(history, "first_day_core_service", service)
    first = _at(DAY, 10, zone)
    await insert(
        db,
        cost(first, 1.0),
        event("api_request", first),
        event("api_request", first + timedelta(days=1)),
    )
    await service.read()
    period = Period(first=DAY - timedelta(days=30), last=DAY + timedelta(days=2))

    counts = await BreakdownsCoreService().requests(period)

    assert counts is not None
    assert total_requests(counts.facts, Period(first=DAY, last=period.last)) == 2


@pytest.mark.parametrize("name", ["CET", "EET", "MET", "WET"])
def test_a_name_the_database_reads_otherwise_is_refused(name: str) -> None:
    with pytest.raises(ValidationError, match="name a city"):
        Settings.model_validate({**settings.model_dump(), "default_timezone": name})
