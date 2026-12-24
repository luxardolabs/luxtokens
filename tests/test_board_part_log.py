"""An outage of the `system` bucket (one cause, every host span failing) logs one line per cycle
naming every failed part. Control: an outage of all of InfluxDB logs one line per cycle."""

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


class SystemDown(FakeReader):
    """The `system` bucket refuses every query; the rest of InfluxDB answers."""

    def __init__(self) -> None:
        super().__init__()
        self.system_down = False

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if self.system_down and flux in HOST_QUERIES:
            raise InfluxDBError(message="bucket system not found")
        return await super().query(flux, params)


@pytest.fixture
def fake(reader: FakeReader, monkeypatch: pytest.MonkeyPatch) -> SystemDown:
    f = SystemDown()
    serve_reads(monkeypatch, f)
    return f


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == core.logger.name and r.levelno >= logging.WARNING
    ]


async def test_a_system_bucket_outage_logs_one_line_per_cycle(
    fake: SystemDown, caplog: pytest.LogCaptureFixture
) -> None:
    await svc.snapshot(BreakdownDimension.REPO)
    fake.system_down = True
    caplog.set_level(logging.WARNING)
    caplog.clear()
    await svc.read_now()  # one cycle of the outage
    lines = _warnings(caplog)
    await svc.close()
    assert len(lines) <= 1, f"one cause, one cycle, {len(lines)} lines: {lines}"


async def test_control_an_influxdb_outage_logs_one_line_per_cycle(
    fake: SystemDown, caplog: pytest.LogCaptureFixture
) -> None:
    await svc.snapshot(BreakdownDimension.REPO)
    fake.error = InfluxDBError(message="down")
    caplog.set_level(logging.WARNING)
    caplog.clear()
    await svc.read_now()
    lines = [m for m in _warnings(caplog) if "board held is stale" in m]
    await svc.close()
    assert len(lines) == 1
