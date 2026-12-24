"""The `hosts` fixture keeps the usage service off the test's one connection when it is not asked:
on a loaded machine Today's day read can take longer than the app waits for it."""

import asyncio
from collections.abc import Mapping

import pytest

from app.crud.usage_crud import Row
from app.schemas.usage_schema import BreakdownDimension
from app.services.core import usage_core_service as core
from app.services.core.usage_store_core_service import StoreRead
from tests.conftest import FakeReader, stop_usage_reads

APP_WAIT_S = core.DAY_WAIT_S


async def test_a_slow_day_read_has_ended_when_the_board_answers(
    hosts: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    query = core.store.query

    async def slow(
        read: StoreRead, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if read is core.Q_TOOLS:
            await asyncio.sleep(APP_WAIT_S + 0.2)
        return await query(read, params)

    monkeypatch.setattr(core.store, "query", slow)
    await core.usage_core_service.snapshot(BreakdownDimension.REPO)
    day_read = core.usage_core_service._day_read
    assert day_read is not None and day_read[1].done()


async def test_a_day_read_still_running_is_stopped_with_the_loop(
    hosts: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(_read: StoreRead, _params: object = None) -> list[Row]:
        await asyncio.Event().wait()
        return []

    monkeypatch.setattr(core.store, "query", never)
    svc = core.usage_core_service
    svc.start_keeping_warm()
    async with asyncio.timeout(30):
        while svc._day_read is None:
            await asyncio.sleep(0)
    loop, day_read = svc._loop, svc._day_read[1]
    await stop_usage_reads()
    assert loop is not None and loop.done() and day_read.done()
