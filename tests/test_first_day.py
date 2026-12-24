"""Where the history's ranges begin: the store's oldest metric row, on the real database."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app import main
from app.core.config import settings
from app.services.core import first_day_core_service as core
from app.services.core import history_core_service as history
from app.services.core.database_core_service import DatabaseCoreService
from app.services.core.first_day_core_service import FirstDayCoreService
from app.services.core.usage_core_service import DATA_FLOOR
from tests.store_rows import cost

FIRST = datetime(2026, 12, 5, 3, 30, tzinfo=UTC)  # Dec 4, 21:30 in Chicago


async def _store(db: AsyncSession, *times: datetime) -> None:
    db.add_all([cost(at, 1.0) for at in times])
    await db.flush()


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> FirstDayCoreService:
    fresh = FirstDayCoreService()
    monkeypatch.setattr(history, "first_day_core_service", fresh)
    return fresh


async def test_until_it_is_read_no_day_is_left_out(
    service: FirstDayCoreService,
) -> None:
    assert service.first() == DATA_FLOOR


async def test_an_empty_store_begins_today(
    db: AsyncSession, service: FirstDayCoreService
) -> None:
    await service.read()
    zone = ZoneInfo(settings.default_timezone)
    before = datetime.now(zone).date()
    first = history.first_day()
    assert before <= first <= datetime.now(zone).date()


async def test_the_history_begins_at_the_oldest_row_on_its_local_day(
    db: AsyncSession, service: FirstDayCoreService
) -> None:
    await _store(db, FIRST, FIRST + timedelta(days=2), DATA_FLOOR - timedelta(days=1))
    await service.read()
    assert service.first() == FIRST
    assert history.first_day().isoformat() == "2026-12-04"


async def test_an_older_row_that_arrives_later_moves_it_back(
    db: AsyncSession, service: FirstDayCoreService
) -> None:
    await service.read()
    await _store(db, FIRST)
    await service.read()
    assert service.first() == FIRST
    await _store(db, FIRST - timedelta(days=3))
    await service.read()
    assert service.first() == FIRST - timedelta(days=3)
    await service.read()
    assert service.first() == FIRST - timedelta(days=3)


async def test_a_machine_whose_clock_is_ahead_does_not_begin_it_tomorrow(
    db: AsyncSession, service: FirstDayCoreService
) -> None:
    await _store(db, datetime.now(UTC) + timedelta(hours=23))
    await service.read()
    assert service.first() <= datetime.now(UTC)


async def test_a_read_that_fails_is_tried_again(
    service: FirstDayCoreService, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers: list[Exception | None] = [ConnectionError(), ValueError(), None]
    done = asyncio.Event()

    async def read() -> None:
        answer = answers.pop(0)
        if answer is not None:
            raise answer
        done.set()

    monkeypatch.setattr(core, "READ_EVERY", timedelta(0))
    monkeypatch.setattr(service, "read", read)
    service.start()
    async with asyncio.timeout(30):
        await done.wait()
    await service.close()
    assert answers == []


async def test_the_app_reads_it_and_checks_the_rollups_zone_while_it_runs(
    db: AsyncSession, service: FirstDayCoreService, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    read = asyncio.Event()

    async def note_read() -> None:
        read.set()

    async def note_check(_: DatabaseCoreService) -> None:
        calls.append("zone")

    # Everything else the start does is left out: it has its own tests.
    clients = Mock(open=Mock(side_effect=_nothing), close=Mock(side_effect=_nothing))
    for name in ("wait_for_database", "bootstrap_on_startup", "dispose_engine"):
        monkeypatch.setattr(main, name, _nothing)
    monkeypatch.setattr(main, "influx", clients)
    monkeypatch.setattr(
        main,
        "usage_core_service",
        Mock(open=Mock(), close=Mock(side_effect=_nothing), start_keeping_warm=Mock()),
    )
    monkeypatch.setattr(main, "first_day_core_service", service)
    monkeypatch.setattr(service, "read", note_read)
    monkeypatch.setattr(DatabaseCoreService, "check_rollup_zone", note_check)
    before = asyncio.all_tasks()
    async with main.lifespan(main.app), asyncio.timeout(30):
        await read.wait()
    assert calls == ["zone"]
    assert asyncio.all_tasks() <= before, "the reads stop with the app"


async def _nothing(*_: object) -> None:
    return None
