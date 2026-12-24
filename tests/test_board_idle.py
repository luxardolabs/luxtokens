"""Nobody viewing, the loop reads nothing: it waits for a viewer. A viewer back after a quiet spell
wakes it and, the board being old, waits (at most VIEWER_WAIT_S) for that cycle, so it sees
fresh figures. Readiness follows the last cycle's result, not the board's age, and a probe never
wakes the loop. Each case has a control."""

import asyncio
from collections.abc import Mapping
from datetime import timedelta

import pytest
from influxdb_client.client.exceptions import InfluxDBError

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.conftest import NOW, FakeReader, serve_reads

svc = core.usage_core_service
DAY_QUERIES = (core.Q_CACHE, core.Q_TOOLS, core.Q_HOOKS)


class Spend(FakeReader):
    """Today's spend is `usd`; each fixed query is counted, and slowed by `delay`."""

    def __init__(self) -> None:
        super().__init__()
        self.usd = 1.0
        self.delay = 0.0
        self.fixed = 0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux not in DAY_QUERIES:
            self.fixed += 1
            if self.delay:
                await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        if flux == core.Q_TOTAL:
            return [{"_value": self.usd}]
        return await super().query(flux, params)


@pytest.fixture
def spend(reader: FakeReader, monkeypatch: pytest.MonkeyPatch) -> Spend:
    fake = Spend()
    serve_reads(monkeypatch, fake)
    return fake


def _timing(
    monkeypatch: pytest.MonkeyPatch,
    keep_warm: float,
    max_age: float,
    idle_timer: float = 3600.0,
) -> None:
    """The loop's timing. `idle_timer` is what a loop that read on an idle timer would wait (the
    service has none: set so each case tells such a loop apart)."""
    monkeypatch.setattr(core, "KEEP_WARM_S", keep_warm, raising=False)
    monkeypatch.setattr(core, "IDLE_S", idle_timer, raising=False)
    monkeypatch.setattr(core, "BOARD_MAX_S", max_age, raising=False)


async def _startup_board() -> None:
    """The board the loop reads at startup, with no viewer (as the app's lifespan does)."""
    svc.start_keeping_warm()
    await svc.snapshot(BreakdownDimension.REPO, viewer=False)


async def test_nobody_viewing_the_loop_reads_nothing(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    _timing(monkeypatch, keep_warm=0.02, max_age=3600.0, idle_timer=0.02)
    await _startup_board()
    spend.fixed = 0
    await asyncio.sleep(0.2)
    assert spend.fixed == 0
    await svc.close()


async def test_control_while_viewed_the_loop_reads_every_keep_warm_s(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    _timing(monkeypatch, keep_warm=0.02, max_age=3600.0)
    await svc.snapshot(BreakdownDimension.REPO)  # a viewer
    spend.fixed = 0
    await asyncio.sleep(0.2)
    assert spend.fixed > 0
    await svc.close()


async def test_a_viewer_after_a_quiet_spell_sees_fresh_figures(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    _timing(monkeypatch, keep_warm=0.02, max_age=3600.0)
    await _startup_board()
    spend.usd = 2.0
    await asyncio.sleep(0.05)  # the board is older than KEEP_WARM_S
    snap, stale = await svc.snapshot(BreakdownDimension.REPO)
    assert snap.spend.today == 2.0 and not stale
    await svc.close()


async def test_control_a_viewer_on_a_fresh_board_never_waits(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    _timing(monkeypatch, keep_warm=3600.0, max_age=3600.0)
    await _startup_board()
    spend.delay = 0.5  # the cycle the viewer wakes is slow
    loop = asyncio.get_running_loop()
    began = loop.time()
    snap, _ = await svc.snapshot(BreakdownDimension.REPO)
    assert loop.time() - began < 0.1 and snap.spend.today == 1.0
    await svc.close()


async def test_a_viewer_waits_at_most_viewer_wait_s_for_a_slow_cycle(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    _timing(monkeypatch, keep_warm=0.02, max_age=3600.0)
    monkeypatch.setattr(core, "VIEWER_WAIT_S", 0.1, raising=False)
    await _startup_board()
    await asyncio.sleep(0.05)
    spend.delay = 1.0
    loop = asyncio.get_running_loop()
    began = loop.time()
    snap, _ = await svc.snapshot(BreakdownDimension.REPO)
    took = loop.time() - began
    assert 0.08 < took < 0.4 and snap.spend.today == 1.0  # the board held, at the bound
    await svc.close()


async def test_an_idle_page_stays_ready_however_old_its_board(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    _timing(monkeypatch, keep_warm=0.02, max_age=0.05)
    monkeypatch.setattr(svc, "_readiness", core.SharedRead(0.0))
    await _startup_board()
    await asyncio.sleep(0.1)  # past BOARD_MAX_S, nobody viewing
    assert await svc.reachable()
    await svc.close()


async def test_control_a_failed_last_cycle_is_not_ready(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    _timing(monkeypatch, keep_warm=3600.0, max_age=3600.0)
    monkeypatch.setattr(svc, "_readiness", core.SharedRead(0.0))
    await _startup_board()
    spend.error = InfluxDBError(message="unauthorized")
    await svc.read_now()
    assert not await svc.reachable()
    await svc.close()


async def test_a_probe_on_a_new_day_never_wakes_the_loop(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    _timing(monkeypatch, keep_warm=3600.0, max_age=3600.0)
    clock = [NOW]
    monkeypatch.setattr(core, "utc_now", lambda: clock[0], raising=False)
    monkeypatch.setattr(svc, "_readiness", core.SharedRead(0.0))
    await _startup_board()
    clock[0] = NOW + timedelta(days=1)
    spend.fixed = 0
    await svc.reachable()
    await asyncio.sleep(0.05)
    assert spend.fixed == 0
    await svc.close()


async def test_control_a_viewer_on_a_new_day_wakes_the_loop(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    _timing(monkeypatch, keep_warm=3600.0, max_age=3600.0)
    clock = [NOW]
    monkeypatch.setattr(core, "utc_now", lambda: clock[0], raising=False)
    await svc.snapshot(BreakdownDimension.REPO)  # a viewer, then a fresh board
    clock[0] = NOW + timedelta(days=1)
    spend.fixed = 0
    await svc.snapshot(BreakdownDimension.REPO)
    await asyncio.sleep(0.05)
    assert spend.fixed > 0
    await svc.close()
