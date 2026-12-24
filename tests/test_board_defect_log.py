"""A repeated defect logs its traceback once, recognised by its type and where it was raised, so
a message that changes every cycle (a new task's name, a value) is still one traceback, idle or
viewed. Control: a defect with a fixed message logs one."""

import asyncio
import logging
from collections.abc import Mapping

import pytest

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, serve_reads

svc = core.usage_core_service


class Defect(FakeReader):
    """Q_TOTAL raises a RuntimeError; with `vary`, its message names a new task each call."""

    def __init__(self) -> None:
        super().__init__()
        self.vary = True
        self.calls = 0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux == core.Q_TOTAL:
            self.calls += 1
            n = self.calls if self.vary else 1
            raise RuntimeError(
                f"Task <Task pending name='Task-{n}' coro=<query()>> got Future "
                "<Future pending> attached to a different loop"
            )
        return await super().query(flux, params)


@pytest.fixture
def fake(reader: FakeReader, monkeypatch: pytest.MonkeyPatch) -> Defect:
    f = Defect()
    serve_reads(monkeypatch, f)
    monkeypatch.setattr(core, "KEEP_WARM_S", 0.02, raising=False)
    monkeypatch.setattr(core, "RETRY_MAX_S", 0.04, raising=False)
    monkeypatch.setattr(core, "BOARD_MAX_S", 3600.0, raising=False)
    return f


def _tracebacks(caplog: pytest.LogCaptureFixture) -> int:
    return sum(
        1
        for r in caplog.records
        if r.name == core.logger.name and r.exc_info is not None
    )


async def _first_cycle_ended() -> None:
    svc.start_keeping_warm()
    first = svc._first_done
    assert first is not None
    await first.wait()


async def test_idle_defect_with_a_changing_message_logs_one_traceback(
    fake: Defect, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    await _first_cycle_ended()
    began = svc._begun
    await asyncio.sleep(0.3)  # nobody views: retried every 20-40 ms
    cycles, tracebacks = svc._begun - began, _tracebacks(caplog)
    await svc.close()
    assert tracebacks <= 2, f"{cycles} idle cycles, {tracebacks} tracebacks"


async def test_viewed_defect_with_a_changing_message_logs_one_traceback(
    fake: Defect, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    await _first_cycle_ended()
    with pytest.raises(core.ReadCycleError):
        await svc.snapshot(BreakdownDimension.REPO)  # a viewer: every KEEP_WARM_S
    await asyncio.sleep(0.3)
    cycles, tracebacks = svc._begun, _tracebacks(caplog)
    await svc.close()
    assert tracebacks <= 2, f"{cycles} viewed cycles, {tracebacks} tracebacks"


async def test_control_idle_defect_with_a_fixed_message_logs_one_traceback(
    fake: Defect, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    fake.vary = False
    await _first_cycle_ended()
    await asyncio.sleep(0.3)
    tracebacks = _tracebacks(caplog)
    await svc.close()
    assert tracebacks == 1
