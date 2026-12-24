"""An InfluxDB outage that spans Chicago midnight: the first request to find yesterday's board
wakes the loop once, and the rest (viewers or probes) start no cycle, so reads keep the loop's
pace, not the request rate. Control: the same outage inside one day starts no cycle per request."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from influxdb_client.client.exceptions import InfluxDBError

from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader

svc = core.usage_core_service
REQUESTS = 20


async def _hammer(viewer: bool) -> None:
    for _ in range(REQUESTS):
        await svc.snapshot(BreakdownDimension.REPO, viewer=viewer)
        await asyncio.sleep(0.01)  # one request every 10 ms (a few tabs, a tight probe)


@pytest.mark.parametrize("viewer", [True, False])
async def test_an_outage_past_midnight_wakes_the_loop_once_not_per_request(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, viewer: bool
) -> None:
    clock = [datetime(2026, 11, 23, 5, 59, 58, tzinfo=UTC)]  # 23:59:58 CST, the 22nd
    monkeypatch.setattr(core, "utc_now", lambda: clock[0], raising=False)
    await svc.snapshot(BreakdownDimension.REPO)  # yesterday's board
    reader.error = InfluxDBError(message="down")  # InfluxDB goes down
    clock[0] += timedelta(seconds=3)  # 00:00:01 on the 23rd
    began, sent = svc._begun, len(reader.sent)
    await _hammer(viewer)
    cycles, queries = svc._begun - began, len(reader.sent) - sent
    await svc.close()
    # The midnight wake-up is one cycle; KEEP_WARM_S paces the rest (none in 0.2 s).
    assert cycles <= 2, (
        f"{REQUESTS} requests in 0.2 s started {cycles} read cycles ({queries} queries)"
    )


@pytest.mark.parametrize("viewer", [True, False])
async def test_control_the_same_outage_inside_one_day_starts_no_cycle_per_request(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, viewer: bool
) -> None:
    clock = [datetime(2026, 11, 23, 5, 0, 0, tzinfo=UTC)]  # 23:00 CST, the 22nd
    monkeypatch.setattr(core, "utc_now", lambda: clock[0], raising=False)
    await svc.snapshot(BreakdownDimension.REPO)
    reader.error = InfluxDBError(message="down")
    await svc.read_now()  # the outage's first cycle: the board is stale
    clock[0] += timedelta(seconds=3)
    began = svc._begun
    await _hammer(viewer)
    cycles = svc._begun - began
    await svc.close()
    assert cycles <= 2
