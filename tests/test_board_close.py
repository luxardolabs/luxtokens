"""close() across Chicago midnight stops every read: the loop is the only reader and runs one
cycle at a time, so close() stopping it leaves nothing querying InfluxDB. Each case has a
control."""

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime

import pytest

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, board_windows, serve_reads


class Gated(FakeReader):
    def __init__(self) -> None:
        super().__init__()
        self.hold = False
        self.gate = asyncio.Event()
        self.closed = False
        self.after_close: list[str] = []

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if self.hold:
            await self.gate.wait()
            if self.closed:
                self.after_close.append(flux)
        return await super().query(flux, params)


async def _close_with_two_cycles(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, second_at: datetime
) -> tuple[list[str], int]:
    fake = Gated()
    serve_reads(monkeypatch, fake)
    clock = [datetime(2026, 11, 26, 5, 59, 30, tzinfo=UTC)]  # 23:59:30 CST
    monkeypatch.setattr(core, "utc_now", lambda: clock[0])
    board_windows(monkeypatch, 0.0, 120.0)
    svc = core.usage_core_service
    await svc.snapshot(BreakdownDimension.REPO)  # the board, at 23:59:30
    fake.hold = True  # InfluxDB slows down
    clock[0] = datetime(2026, 11, 26, 5, 59, 55, tzinfo=UTC)  # 23:59:55
    await svc.snapshot(BreakdownDimension.REPO)  # served; a cycle starts behind it
    for _ in range(10):
        await asyncio.sleep(0)
    clock[0] = second_at
    page = asyncio.ensure_future(svc.snapshot(BreakdownDimension.REPO))
    for _ in range(10):
        await asyncio.sleep(0)
    await svc.close()
    fake.closed = True
    left = sum(
        1
        for t in asyncio.all_tasks()
        if not t.done()
        and any(
            n in repr(t.get_coro())
            for n in ("_cycle_read", "_breakdown_part", "_hosts_part")
        )
    )
    fake.gate.set()
    for _ in range(50):
        await asyncio.sleep(0)
    await asyncio.gather(page, return_exceptions=True)
    return fake.after_close, left


async def test_close_after_midnight_stops_yesterday_s_cycle_too(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    after, left = await _close_with_two_cycles(
        reader,
        monkeypatch,
        datetime(2026, 11, 26, 6, 0, 5, tzinfo=UTC),  # 00:00:05
    )
    assert not left and not after, (
        f"{left} cycle/part tasks still running after close(); {len(after)} queries sent "
        f"after close() returned: {sorted(set(after))[:2]}"
    )


async def test_control_close_same_day_stops_the_cycle(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    after, left = await _close_with_two_cycles(
        reader,
        monkeypatch,
        datetime(2026, 11, 26, 5, 59, 58, tzinfo=UTC),  # 23:59:58
    )
    assert not left and not after
