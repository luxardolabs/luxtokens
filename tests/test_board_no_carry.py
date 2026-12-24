"""A part that keeps failing, with the production timing: its views are this cycle's figures with
that part empty, marked stale, so their spend is never an older cycle's. Each case has a
control."""

from collections.abc import Mapping
from datetime import timedelta

import pytest
from influxdb_client.client.exceptions import InfluxDBError

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension, HostSpan
from app.services.core import usage_core_service as core
from tests.conftest import NOW, FakeReader, board_windows, serve_reads


class Spend(FakeReader):
    def __init__(self, h24_fails: bool) -> None:
        super().__init__()
        self.usd = 1.0
        self.h24_fails = h24_fails

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        p = params or {}
        if (
            self.h24_fails
            and flux == core.Q_HOST_CPU
            and p.get("every") == HostSpan.H24.every
        ):
            raise InfluxDBError(message="query exceeded memory limit")
        if flux == core.Q_TOTAL:
            return [{"_value": self.usd}]
        return await super().query(flux, params)


async def _run(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, h24_fails: bool
) -> tuple[float | None, float | None, float, bool]:
    fake = Spend(h24_fails)
    serve_reads(monkeypatch, fake)
    clock = [NOW]
    monkeypatch.setattr(core, "utc_now", lambda: clock[0])
    board_windows(monkeypatch, 3600.0, 120.0)
    svc = core.usage_core_service
    await svc.snapshot(
        BreakdownDimension.REPO, span=HostSpan.H24
    )  # cycle 1, waited for
    for i in range(1, 5):  # four more cycles, 15 s apart, each reading a new spend
        clock[0] = NOW + timedelta(seconds=15 * i)
        fake.usd = 1.0 + 10 * i
        await svc.read_now()  # the loop's next cycle becomes the board
    h24, stale = await svc.snapshot(BreakdownDimension.REPO, span=HostSpan.H24)
    h6, _ = await svc.snapshot(BreakdownDimension.REPO, span=HostSpan.H6)
    await svc.close()
    return h24.spend.today, h6.spend.today, fake.usd, stale


async def test_a_degraded_view_is_not_carried_over_fresher_spend(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    h24, h6, read, stale = await _run(reader, monkeypatch, h24_fails=True)
    assert stale
    assert h24 == read, (
        f"the 24h view (its host part failing every cycle, so it is empty either way) shows "
        f"today ${h24} while the same board's 6h view and the base read ${read}: a view that "
        "was already degraded is carried whole, freezing its spend for BOARD_MAX_S"
    )


async def test_control_no_failing_part_every_view_is_current(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    h24, h6, read, stale = await _run(reader, monkeypatch, h24_fails=False)
    assert not stale
    assert h24 == h6 == read
