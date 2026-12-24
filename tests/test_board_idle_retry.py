"""An idle page's outage retry: it follows readiness (a failed REPO / 6 h view is retried, as a
failed base is), backs off from KEEP_WARM_S up to RETRY_MAX_S while nobody views, and logs one
defect's traceback once. Each case has a control."""

import asyncio
import contextlib
import logging
from collections.abc import Mapping

import pytest
from influxdb_client.client.exceptions import InfluxDBError

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, serve_reads

svc = core.usage_core_service
HOST_QUERIES = (core.Q_HOST_CPU, core.Q_HOST_MEM, core.Q_HOST_NOW)


class Partly(FakeReader):
    """`system_down`: the system bucket refuses (host parts fail, the base reads). `base_error`:
    every Q_TOTAL raises it. Each fixed query is counted."""

    def __init__(self) -> None:
        super().__init__()
        self.system_down = False
        self.base_error: Exception | None = None
        self.queries = 0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        self.queries += 1
        if self.system_down and flux in HOST_QUERIES:
            raise InfluxDBError(message="bucket system: timeout")
        if self.base_error is not None and flux == core.Q_TOTAL:
            raise self.base_error
        return await super().query(flux, params)


@pytest.fixture
def fake(reader: FakeReader, monkeypatch: pytest.MonkeyPatch) -> Partly:
    f = Partly()
    serve_reads(monkeypatch, f)
    monkeypatch.setattr(core, "KEEP_WARM_S", 0.02, raising=False)
    monkeypatch.setattr(core, "RETRY_MAX_S", 0.04, raising=False)
    monkeypatch.setattr(core, "BOARD_MAX_S", 3600.0, raising=False)
    return f


async def _first_cycle_ended() -> None:
    svc.start_keeping_warm()
    first = svc._first_done
    assert first is not None
    await first.wait()


# --- 1: a part-only failure of the readiness view, idle, never recovers --------------------------


async def test_part_only_outage_then_recovery_an_idle_page_becomes_ready(
    fake: Partly,
) -> None:
    fake.system_down = True  # the 6 h host charts time out at startup; the base reads
    await _first_cycle_ended()
    assert svc._board is not None and not svc._board_stale
    assert not await svc.reachable()  # not ready: correct while it fails
    fake.system_down = False  # the system bucket answers again
    await asyncio.sleep(0.3)  # nobody views: 15 retry periods
    ready = await svc.reachable()
    await svc.close()
    assert ready


async def test_control_base_outage_then_recovery_an_idle_page_becomes_ready(
    fake: Partly,
) -> None:
    fake.base_error = InfluxDBError(message="connection refused")
    await _first_cycle_ended()
    fake.base_error = None
    await asyncio.sleep(0.3)
    assert await svc.reachable()
    await svc.close()


async def test_control_part_only_outage_recovers_once_a_viewer_comes(
    fake: Partly,
) -> None:
    fake.system_down = True
    await _first_cycle_ended()
    fake.system_down = False
    await asyncio.sleep(0.05)
    await svc.snapshot(BreakdownDimension.REPO)  # a viewer wakes the loop
    assert await svc.reachable()
    await svc.close()


# --- 2: a defect, idle, logs its traceback once; the retry backs off ----------------------------


def _tracebacks(caplog: pytest.LogCaptureFixture) -> int:
    return sum(
        1
        for r in caplog.records
        if r.name == core.logger.name and r.exc_info is not None
    )


async def test_an_idle_page_does_not_log_a_traceback_every_cycle_for_one_defect(
    fake: Partly, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    fake.base_error = RuntimeError("a parse defect")  # the same defect, every cycle
    await _first_cycle_ended()
    began = svc._begun
    await asyncio.sleep(0.3)  # nobody views: 0.3 s is 15 KEEP_WARM_S periods
    cycles, tracebacks = svc._begun - began, _tracebacks(caplog)
    await svc.close()
    assert tracebacks <= 2, f"{cycles} idle cycles, {tracebacks} tracebacks"


async def test_control_an_idle_influx_outage_logs_no_traceback(
    fake: Partly, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    fake.base_error = InfluxDBError(message="connection refused")
    await _first_cycle_ended()
    await asyncio.sleep(0.3)
    tracebacks = _tracebacks(caplog)
    await svc.close()
    assert tracebacks == 0


async def test_an_idle_failing_page_backs_off_its_retry(
    fake: Partly, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "RETRY_MAX_S", 1.0, raising=False)
    fake.base_error = InfluxDBError(message="connection refused")
    await _first_cycle_ended()
    began = svc._begun
    await asyncio.sleep(0.3)  # 15 KEEP_WARM_S periods; backing off: 20, 40, 80, 160 ms
    cycles = svc._begun - began
    await svc.close()
    assert cycles <= 5, f"{cycles} retries in 0.3 s"


async def test_control_a_viewer_resets_the_backoff(
    fake: Partly, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "RETRY_MAX_S", 1.0, raising=False)
    fake.base_error = InfluxDBError(message="connection refused")
    await _first_cycle_ended()
    await asyncio.sleep(0.2)  # backed off
    with contextlib.suppress(core.UsageUnavailableError):
        await svc.snapshot(BreakdownDimension.REPO)  # a viewer: every KEEP_WARM_S again
    began = svc._begun
    # Viewed, a cycle starts every KEEP_WARM_S (0.02 s); backed off, every RETRY_MAX_S (1 s), so
    # five cycles would take 4 s. Waiting up to 2 s for five tells the two apart on a loaded machine.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 2.0
    while svc._begun - began < 5 and loop.time() < deadline:
        await asyncio.sleep(0.01)
    cycles = svc._begun - began
    await svc.close()
    assert cycles >= 5, f"{cycles} cycles in 2 s while viewed"
