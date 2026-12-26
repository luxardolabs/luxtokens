"""The store reads under attack, round 3: the device API holds no session of its own while the
store reads, and a held hour grid is served when the store cannot be read."""

from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import usage_crud
from app.crud.usage_crud import Row, TagIs
from app.models.device_model import Device
from app.schemas.history_schema import Period
from app.services.core import history_core_service as history
from app.services.core import usage_store_core_service as store_mod
from app.services.core.device_core_service import DeviceCoreService
from tests.conftest import claimed_device_key, signed_in_client

NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)


# ── 1. A device request holds its connection (and its device row's lock) across store reads ──


async def _no_days(
    s: AsyncSession,
    names: Sequence[str],
    tags: Sequence[str],
    start: datetime,
    stop: datetime,
    zone: str,
    *,
    kind: str | None = None,
    other_than: Sequence[str] = (),
    types: Sequence[str] = (),
    keep: Sequence[TagIs] = (),
) -> list[Row]:
    return []


def _watch_request_session(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[AsyncSession], list[tuple[bool, bool]]]:
    """The device request's own session (captured where it authenticates the key, FOR UPDATE),
    and, at every hourly store read, (is that read on another session, is the request's session
    still in its transaction)."""
    request_sessions: list[AsyncSession] = []
    seen: list[tuple[bool, bool]] = []
    # Every key check (authenticate, authenticate_reader) looks the key up here.
    real_keyed = DeviceCoreService._keyed

    async def keyed(self: DeviceCoreService, api_key: str) -> tuple[Device, bool]:
        request_sessions.append(self.db)
        return await real_keyed(self, api_key)

    async def hours(
        s: AsyncSession,
        name: str,
        start: datetime,
        stop: datetime,
        filters: Iterable[TagIs],
    ) -> list[Row]:
        if request_sessions:
            req = request_sessions[-1]
            seen.append((s is not req, req.in_transaction()))
        return []

    monkeypatch.setattr(DeviceCoreService, "_keyed", keyed)
    monkeypatch.setattr(usage_crud, "hour_sums", hours)
    monkeypatch.setattr(usage_crud, "day_sums", _no_days)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(store_mod.store, "_gates", {})
    return request_sessions, seen


async def test_control_device_trends_request_reaches_the_store_read(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: the device route answers 200 and its hour-grid read runs on a session of the
    store's own (get_db_context), not on the request's."""
    request_sessions, seen = _watch_request_session(monkeypatch)
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        key = await claimed_device_key(client, db)
        r = await client.get(
            "/api/v1/usage/trends",
            params=[("range", "7d"), ("skill", "probe-control")],
            headers={"Authorization": f"Bearer {key}"},
        )
    assert r.status_code == 200, r.text
    assert request_sessions, "the key was authenticated on the request's session"
    assert seen and all(other for other, _ in seen), seen


async def test_device_request_does_not_hold_its_connection_while_the_store_reads(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/api/v1/usage/trends authenticates the key in a session of its own, closed before the
    route runs: while the store's reads take their connections, the request holds none and no
    device-row lock. (Held, one key's ten requests at once would hold the pool's ten
    connections while each waited for another: pool_timeout, 503s, and Today and the intake
    starved.)"""
    request_sessions, seen = _watch_request_session(monkeypatch)
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        key = await claimed_device_key(client, db)
        r = await client.get(
            "/api/v1/usage/trends",
            params=[("range", "7d"), ("skill", "probe")],
            headers={"Authorization": f"Bearer {key}"},
        )
    assert r.status_code == 200, r.text
    assert seen, "the hour-grid store read ran during the request"
    other_session, request_still_open = seen[0]
    assert other_session
    assert not request_still_open, (
        "the device request's session is still in its transaction (its connection checked out, "
        "its device row locked FOR UPDATE) while the store read takes a second pool connection"
    )


# ── 2. The hour grid: a held grid past HOURLY_TTL is dropped when the next read fails ─────────


async def test_hour_grid_held_but_expired_is_served_when_the_store_is_down(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A grid is held for these filters, read 6 min ago (past HOURLY_TTL); the store goes
    down: the held grid is served (its read_at says how old), as the day facts' live days are,
    so Trends and the device API keep the hour map."""
    svc = history.HistoryCoreService()
    calls = {"n": 0}

    async def hours(
        s: AsyncSession,
        name: str,
        start: datetime,
        stop: datetime,
        filters: Iterable[TagIs],
    ) -> list[Row]:
        calls["n"] += 1
        if calls["n"] > 1:
            raise OperationalError("SELECT", None, ConnectionRefusedError("down"))
        return [{"_time": NOW - timedelta(hours=3), "_value": 2.5}]

    monkeypatch.setattr(usage_crud, "hour_sums", hours)
    monkeypatch.setattr(store_mod.store, "_gates", {})
    period = Period(first=date(2026, 11, 27), last=date(2026, 12, 3))
    first = await svc.hourly(period, {}, NOW)
    assert first.cells and first.cells[0].usd == 2.5
    later = NOW + history.HOURLY_TTL + timedelta(minutes=1)
    try:
        again = await svc.hourly(period, {}, later)
    except history.HistoryUnavailableError:
        pytest.fail(
            "a held hour grid was dropped (HistoryUnavailableError) instead of served"
        )
    assert again.cells == first.cells


async def test_control_hour_grid_within_ttl_is_served_while_the_store_is_down(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: within HOURLY_TTL the held grid is served without a read."""
    svc = history.HistoryCoreService()
    calls = {"n": 0}

    async def hours(
        s: AsyncSession,
        name: str,
        start: datetime,
        stop: datetime,
        filters: Iterable[TagIs],
    ) -> list[Row]:
        calls["n"] += 1
        if calls["n"] > 1:
            raise OperationalError("SELECT", None, ConnectionRefusedError("down"))
        return [{"_time": NOW - timedelta(hours=3), "_value": 2.5}]

    monkeypatch.setattr(usage_crud, "hour_sums", hours)
    monkeypatch.setattr(store_mod.store, "_gates", {})
    period = Period(first=date(2026, 11, 27), last=date(2026, 12, 3))
    first = await svc.hourly(period, {}, NOW)
    again = await svc.hourly(period, {}, NOW + timedelta(minutes=1))
    assert again == first and calls["n"] == 1
