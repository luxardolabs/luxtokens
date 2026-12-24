"""An idle page after an InfluxDB outage: a failed last cycle is retried with nobody viewing, so
readiness recovers on its own once InfluxDB is back; the first viewer after a board-less startup
waits (at most VIEWER_WAIT_S) for the cycle it woke. Each case has a control."""

import asyncio
from collections.abc import Mapping

import pytest
from influxdb_client.client.exceptions import InfluxDBError

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, serve_reads

svc = core.usage_core_service
DAY_QUERIES = (core.Q_CACHE, core.Q_TOOLS, core.Q_HOOKS)


class Spend(FakeReader):
    """Today's spend is `usd`; each query takes `delay`, and fails with `error`."""

    def __init__(self) -> None:
        super().__init__()
        self.usd = 1.0
        self.delay = 0.0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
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
    monkeypatch.setattr(core, "KEEP_WARM_S", 0.02, raising=False)
    monkeypatch.setattr(core, "RETRY_MAX_S", 0.04, raising=False)
    monkeypatch.setattr(core, "BOARD_MAX_S", 3600.0, raising=False)
    return fake


async def _first_cycle_ended() -> None:
    svc.start_keeping_warm()
    first = svc._first_done
    assert first is not None
    await first.wait()


async def test_startup_outage_then_recovery_an_idle_page_becomes_ready(
    spend: Spend,
) -> None:
    spend.error = InfluxDBError(message="connection refused")  # down at startup
    await _first_cycle_ended()
    spend.error = None  # InfluxDB is back, healthy
    await asyncio.sleep(0.3)  # nobody views
    assert await svc.reachable()  # recovered with nobody viewing
    await svc.close()


async def test_after_a_startup_outage_a_viewer_gets_figures_and_the_page_is_ready(
    spend: Spend,
) -> None:
    spend.error = InfluxDBError(message="connection refused")
    await _first_cycle_ended()
    spend.error = None
    snap, stale = await svc.snapshot(BreakdownDimension.REPO)  # a viewer: fresh figures
    assert snap.spend.today == 1.0 and not stale
    assert await svc.reachable()
    await svc.close()


async def test_outage_while_viewed_then_viewer_leaves_an_idle_page_becomes_ready(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "VIEWED_WITHIN_S", 0.1, raising=False)
    await svc.snapshot(BreakdownDimension.REPO)  # a viewer, a good board
    spend.error = InfluxDBError(message="timeout")  # InfluxDB down while viewed
    await asyncio.sleep(
        0.3
    )  # the viewer left; the loop's last cycle failed; it goes idle
    spend.error = None  # InfluxDB is back, healthy
    await asyncio.sleep(0.3)
    assert await svc.reachable()
    await svc.close()


async def test_control_no_outage_viewer_leaves_idle_page_ready(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "VIEWED_WITHIN_S", 0.1, raising=False)
    await svc.snapshot(BreakdownDimension.REPO)
    await asyncio.sleep(0.6)
    assert await svc.reachable()
    await svc.close()


async def test_first_viewer_after_boardless_startup_waits_for_the_cycle_it_woke(
    spend: Spend,
) -> None:
    spend.error = InfluxDBError(message="connection refused")
    await _first_cycle_ended()
    spend.error = None  # back; the cycle a viewer wakes reads in milliseconds
    await asyncio.sleep(0.05)  # a quiet spell
    snap, stale = await svc.snapshot(BreakdownDimension.REPO)
    assert snap.spend.today == 1.0 and not stale
    await svc.close()


async def test_control_while_influx_stays_down_the_first_viewer_is_told_within_the_bound(
    spend: Spend, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "VIEWER_WAIT_S", 0.1, raising=False)
    spend.error = InfluxDBError(message="connection refused")
    await _first_cycle_ended()
    spend.delay = 0.5  # the cycle the viewer wakes is slow, and fails
    loop = asyncio.get_running_loop()
    began = loop.time()
    with pytest.raises(core.UsageUnavailableError):
        await svc.snapshot(BreakdownDimension.REPO)
    assert loop.time() - began < 0.4
    await svc.close()
