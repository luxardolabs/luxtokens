"""The loop across close()/open() with a cycle in flight: a waiting viewer is released, a reopened
service serves a fresh board, and a request waits for the new loop's first cycle."""

import asyncio
from collections.abc import Mapping

import pytest

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, serve_reads

svc = core.usage_core_service


class Slow(FakeReader):
    def __init__(self) -> None:
        super().__init__()
        self.delay = 0.0
        self.usd = 1.0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if self.delay:
            await asyncio.sleep(self.delay)
        if flux == core.Q_TOTAL:
            return [{"_value": self.usd}]
        return await super().query(flux, params)


@pytest.fixture
def slow(reader: FakeReader, monkeypatch: pytest.MonkeyPatch) -> Slow:
    fake = Slow()
    serve_reads(monkeypatch, fake)
    return fake


async def test_close_during_the_first_cycle_releases_a_waiting_viewer(
    slow: Slow,
) -> None:
    slow.delay = 5.0
    waiting = asyncio.ensure_future(svc.snapshot(BreakdownDimension.REPO))
    await asyncio.sleep(0.05)
    loop = asyncio.get_running_loop()
    began = loop.time()
    await svc.close()
    with pytest.raises(core.UsageUnavailableError):
        await asyncio.wait_for(waiting, 1.0)
    assert loop.time() - began < 0.5


async def test_reopen_after_close_mid_cycle_serves_a_fresh_board_and_read_now_sees_it(
    slow: Slow,
) -> None:
    await svc.snapshot(BreakdownDimension.REPO)
    slow.delay = 5.0
    svc._wake_loop()
    await asyncio.sleep(0.05)  # a cycle mid-read
    await svc.close()  # cancels it: _begun ahead of _done
    slow.delay = 0.0
    svc.open()
    svc.start_keeping_warm()
    snap, stale = await asyncio.wait_for(svc.snapshot(BreakdownDimension.REPO), 1.0)
    assert snap.spend.today == 1.0 and not stale
    slow.usd = 7.0
    await asyncio.wait_for(svc.read_now(), 1.0)
    after, stale = await svc.snapshot(BreakdownDimension.REPO)
    await svc.close()
    assert after.spend.today == 7.0 and not stale


async def test_reopen_waits_for_the_new_first_cycle_not_the_old_set_event(
    slow: Slow,
) -> None:
    await svc.snapshot(BreakdownDimension.REPO)
    await svc.close()
    svc.open()
    slow.delay = 0.2  # the new loop's first cycle is slow
    snap, stale = await asyncio.wait_for(svc.snapshot(BreakdownDimension.REPO), 2.0)
    await svc.close()
    assert snap is not None and not stale
