"""A stale page is one moment's figures: when a read cycle fails, the board held stands in whole,
so its breakdown and host charts were read at the instant its read_at (the panel's "stale HH:MM",
and the host chart's right edge) names. Each part shown is stamped here with the wall-clock minute
it was read at, so the test sees which read it came from. Each case has a control: the same
sequence with no time passing between the reads."""

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta

import pytest
from influxdb_client.client.exceptions import InfluxDBError

from app.clients.influx_client import Row
from app.core.config import settings
from app.models.enum_model import BreakdownDimension, HostSpan
from app.schemas.usage_schema import UsageSnapshot
from app.services.core import usage_core_service as core
from tests.conftest import NOW, FakeReader, board_windows, serve_reads

FRESH, MAX_AGE = 0.01, 0.05
T0 = NOW  # 16:00 Chicago, 2026-11-20


def _minutes(at: datetime) -> float:
    return (at - T0).total_seconds() / 60.0


def _setup(monkeypatch: pytest.MonkeyPatch, fake: FakeReader) -> list[datetime]:
    clock = [T0]
    monkeypatch.setattr(core, "utc_now", lambda: clock[0])
    serve_reads(monkeypatch, fake)
    board_windows(monkeypatch, FRESH, MAX_AGE)
    host = settings.metric_hosts[0]

    def by_tag(params: Mapping[str, object]) -> list[Row]:
        tag = params["tag"]
        assert isinstance(tag, str)
        # 1 + the minute it was read at: which read this breakdown came from.
        return [{tag: "seen", "_value": 1.0 + _minutes(clock[0])}]

    def host_now(_params: Mapping[str, object]) -> list[Row]:
        return [
            {
                "host": host,
                "_measurement": "mem",
                "_field": "used",
                "_time": clock[0],
                "_value": 1.0 + _minutes(clock[0]),
            }
        ]

    fake.answer(core.Q_BREAKDOWN, by_tag)
    fake.answer(core.Q_HOST_NOW, host_now)
    return clock


def _shown_minute_of_breakdown(snap: UsageSnapshot) -> float | None:
    if not snap.breakdown:
        return None
    usd = snap.breakdown[0].usd
    return None if usd is None else usd - 1.0


def _shown_minute_of_hosts(snap: UsageSnapshot) -> float | None:
    used = snap.hosts[0].mem_used_bytes if snap.hosts else None
    return None if used is None else used - 1.0


async def _breakdown_case(
    monkeypatch: pytest.MonkeyPatch, later: timedelta
) -> tuple[UsageSnapshot, bool]:
    """A viewer reads SKILL at T0 and goes; the page is read by REPO (a probe, another viewer)
    `later`; InfluxDB fails; SKILL is asked again."""
    fake = FakeReader()
    clock = _setup(monkeypatch, fake)
    svc = core.usage_core_service
    await svc.snapshot(BreakdownDimension.SKILL, viewer=False)
    await asyncio.sleep(MAX_AGE + 0.02)
    clock[0] = T0 + later
    await svc.snapshot(BreakdownDimension.REPO, viewer=False)  # base re-read now
    fake.error = InfluxDBError(message="down")
    await asyncio.sleep(
        MAX_AGE + 0.02
    )  # SKILL's breakdown past max_age: waited for, fails
    snap, stale = await svc.snapshot(BreakdownDimension.SKILL, viewer=False)
    await svc.close()
    return snap, stale


async def test_fallback_breakdown_is_from_the_moment_the_page_is_labelled(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    snap, stale = await _breakdown_case(monkeypatch, later=timedelta(hours=1))
    assert stale
    shown = _shown_minute_of_breakdown(snap)
    labelled = _minutes(snap.read_at)
    assert shown is None or shown == labelled, (
        f"page labelled as read at minute {labelled:.0f} (stale {snap.read_at:%H:%M} UTC) "
        f"shows the SKILL breakdown read at minute {shown:.0f}: today's totals and its "
        "breakdown are from different reads an hour apart"
    )


async def test_control_fallback_breakdown_no_time_between_reads(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    snap, stale = await _breakdown_case(monkeypatch, later=timedelta(0))
    assert stale
    assert _shown_minute_of_breakdown(snap) == _minutes(snap.read_at)


async def _hosts_case(
    monkeypatch: pytest.MonkeyPatch, later: timedelta
) -> tuple[UsageSnapshot, bool]:
    """A viewer looks at the 24h host charts at T0 and goes; the 6h page is read (the probe)
    `later`; InfluxDB fails; 24h is asked again."""
    fake = FakeReader()
    clock = _setup(monkeypatch, fake)
    svc = core.usage_core_service
    await svc.snapshot(BreakdownDimension.REPO, span=HostSpan.H24, viewer=False)
    await asyncio.sleep(MAX_AGE + 0.02)
    clock[0] = T0 + later
    await svc.snapshot(BreakdownDimension.REPO, span=HostSpan.H6, viewer=False)
    fake.error = InfluxDBError(message="down")
    await asyncio.sleep(MAX_AGE + 0.02)  # the board expires under the outage
    snap, stale = await svc.snapshot(
        BreakdownDimension.REPO, span=HostSpan.H24, viewer=False
    )
    await svc.close()
    return snap, stale


async def test_fallback_hosts_are_from_the_moment_the_page_is_labelled(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    snap, stale = await _hosts_case(monkeypatch, later=timedelta(hours=1))
    assert stale
    shown = _shown_minute_of_hosts(snap)
    labelled = _minutes(snap.read_at)
    assert shown is None or shown == labelled, (
        f"page labelled as read at minute {labelled:.0f} shows host figures read at minute "
        f"{shown:.0f} (and draws them against the later right edge)"
    )


async def test_control_fallback_hosts_no_time_between_reads(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    snap, stale = await _hosts_case(monkeypatch, later=timedelta(0))
    assert stale
    assert _shown_minute_of_hosts(snap) == _minutes(snap.read_at)
