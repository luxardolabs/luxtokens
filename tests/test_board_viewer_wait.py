"""The first viewer's wait after a quiet spell is bounded with a defect and ends at close(); the
loop never runs two cycles at once under viewers and probes; probes on a good idle page start no
read."""

import asyncio
from collections.abc import Mapping

import pytest
from influxdb_client.client.exceptions import InfluxDBError

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, serve_reads

svc = core.usage_core_service


class Slow(FakeReader):
    """Each fixed query takes `delay`; Q_TOTAL raises `base_error`; in-flight Q_SPARK counted."""

    def __init__(self) -> None:
        super().__init__()
        self.delay = 0.0
        self.base_error: Exception | None = None
        self.spark_now = 0
        self.spark_max = 0
        self.sparks = 0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux == core.Q_SPARK:
            self.sparks += 1
            self.spark_now += 1
            self.spark_max = max(self.spark_max, self.spark_now)
        try:
            if self.delay and flux not in (core.Q_CACHE, core.Q_TOOLS, core.Q_HOOKS):
                await asyncio.sleep(self.delay)
            if self.base_error is not None and flux == core.Q_TOTAL:
                raise self.base_error
            return await super().query(flux, params)
        finally:
            if flux == core.Q_SPARK:
                self.spark_now -= 1


@pytest.fixture
def fake(reader: FakeReader, monkeypatch: pytest.MonkeyPatch) -> Slow:
    f = Slow()
    serve_reads(monkeypatch, f)
    monkeypatch.setattr(core, "KEEP_WARM_S", 0.02, raising=False)
    monkeypatch.setattr(core, "BOARD_MAX_S", 3600.0, raising=False)
    monkeypatch.setattr(core, "VIEWER_WAIT_S", 0.1, raising=False)
    return f


async def _first_cycle_ended() -> None:
    svc.start_keeping_warm()
    first = svc._first_done
    assert first is not None
    await first.wait()


async def test_first_viewer_wait_with_a_slow_defect_is_bounded(fake: Slow) -> None:
    fake.base_error = RuntimeError("defect")
    await _first_cycle_ended()
    fake.delay = 0.5
    loop = asyncio.get_running_loop()
    began = loop.time()
    with pytest.raises(core.ReadCycleError):
        await svc.snapshot(BreakdownDimension.REPO)
    assert loop.time() - began < 0.4
    await svc.close()


async def test_close_during_the_first_viewer_wait_ends_it(
    fake: Slow, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "VIEWER_WAIT_S", 5.0, raising=False)
    fake.base_error = InfluxDBError(message="down")
    await _first_cycle_ended()
    fake.delay = 3.0
    loop = asyncio.get_running_loop()
    viewer = asyncio.create_task(svc.snapshot(BreakdownDimension.REPO))
    await asyncio.sleep(0.05)
    began = loop.time()
    await svc.close()
    with pytest.raises(core.UsageUnavailableError):
        await viewer
    assert loop.time() - began < 1.0


async def test_viewers_and_probes_never_run_two_cycles_at_once(
    fake: Slow, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "VIEWED_WITHIN_S", 0.03, raising=False)
    fake.delay = 0.01
    await _first_cycle_ended()
    for i in range(40):
        if i % 3 == 0:
            fake.base_error = InfluxDBError(message="flap") if i % 2 else None
        await asyncio.gather(
            svc.snapshot(BreakdownDimension.REPO),
            svc.reachable(),
            return_exceptions=True,
        )
        await asyncio.sleep(0.035)  # each viewer after a quiet spell
    await svc.close()
    assert fake.spark_max == 1


async def test_idle_good_page_with_probes_reads_nothing(fake: Slow) -> None:
    await _first_cycle_ended()
    fake.sparks = 0
    for _ in range(20):
        await svc.reachable()
        await svc.snapshot(BreakdownDimension.REPO, viewer=False)
        await asyncio.sleep(0.02)
    await svc.close()
    assert fake.sparks == 0
