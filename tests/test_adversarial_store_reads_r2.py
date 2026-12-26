"""The store reads under attack, round 2: the outage classification on the real asyncpg error a
server refusing new connections answers, Today's board reads kept apart from any number of
device-key Trends reads (each lane its own gate), and hostile bytes in a URL filter value.

The suite's sessions share the test's one connection (one statement at a time), and the
test-db-bound block refuses any engine of the test's own: a fresh connection is opened through
the dialect's own connect (what the pool calls), and parallel reads are reads that hold the gate
without a statement."""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.util import greenlet_spawn

from app.crud import usage_crud
from app.crud.usage_crud import Row, TagIs
from app.models.enum_model import HistoryDimension
from app.schemas.history_schema import HistoryChoice, HourGrid, Period
from app.services.core import history_core_service as history
from app.services.core import usage_core_service as core
from app.services.core import usage_store_core_service as store_mod
from app.services.core.usage_store_core_service import (
    Params,
    StoreRead,
    StoreUnavailableError,
    UsageStoreCoreService,
)
from app.services.core.usage_trends_core_service import UsageTrendsCoreService
from app.services.views import trends_view_service as trends
from tests.conftest import TEST_DATABASE, claimed_device_key, signed_in_client

NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)


async def _select_one(db: AsyncSession, _p: Params) -> list[Row]:
    return [{"_value": (await db.execute(text("SELECT 1"))).scalar_one()}]


PROBE = StoreRead("probe", _select_one)


async def test_control_a_plain_read_answers(db: AsyncSession) -> None:
    assert await UsageStoreCoreService().query(PROBE) == [{"_value": 1}]


# ── The outage classification on the real stack ─────────────────────────────────────────────


def _raw_url(url: URL) -> str:
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


@pytest.fixture
async def limited_role() -> AsyncIterator[URL]:
    """A login role the server refuses at connect with 53300 too_many_connections (its
    CONNECTION LIMIT 0): what a full server (max_connections reached) answers every new
    connection. Made and dropped on a driver connection of its own (committed: the new
    connection must see it)."""
    name = f"adv_r2_{uuid.uuid4().hex[:10]}"
    admin = await asyncpg.connect(_raw_url(TEST_DATABASE))
    try:
        await admin.execute(
            f"CREATE ROLE {name} LOGIN PASSWORD 'adv-r2-pw' CONNECTION LIMIT 0"
        )
        yield TEST_DATABASE.set(username=name, password="adv-r2-pw")
    finally:
        await admin.execute(f"DROP ROLE IF EXISTS {name}")
        await admin.close()


async def test_a_server_refusing_new_connections_is_store_unavailable(
    db: AsyncSession, limited_role: URL
) -> None:
    """The pool opens a new connection and the server answers 53300: SQLAlchemy's asyncpg
    dialect translates it at connect, the Connection wraps it as a DBAPIError, and the store
    must call it an outage (StoreUnavailableError), never a defect."""
    dialect = db.get_bind().dialect
    cargs, cparams = dialect.create_connect_args(limited_role)

    async def opens(_db: AsyncSession, _p: Params) -> list[Row]:
        def connect() -> object:
            try:
                return dialect.connect(*cargs, **cparams)
            except dialect.loaded_dbapi.Error as err:
                # What Connection.__init__ does with a driver error raised at connect.
                raise DBAPIError.instance(
                    None, None, err, dialect.loaded_dbapi.Error
                ) from err

        await greenlet_spawn(connect)
        return []

    with pytest.raises(StoreUnavailableError):
        await UsageStoreCoreService().query(StoreRead("opens", opens))


# ── The gate: device-key Trends reads against Today's board ───────────────────────────────────

SLOW_HOURLY_S = 0.5


async def test_device_key_trends_reads_do_not_starve_todays_board_read(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A claimed device's key (the D1001 holds it) sends /api/v1/usage/trends requests side by
    side, each with a filter value of its own: every one misses the hour grid's cache and queues
    one hourly read (up to 90 days) on the history's gate. Today's board reads wait on their own
    gate, so a board read still finishes within the viewer's wait (VIEWER_WAIT_S). Each hourly
    read holds its slot SLOW_HOURLY_S, as a 90-day scan under an attribute filter (`skill.name`,
    no index) does on a full store; the day reads answer nothing at once."""
    monkeypatch.setattr(store_mod, "READ_PARALLEL", 4)  # the app's own values
    monkeypatch.setattr(store_mod, "HISTORY_PARALLEL", 2)
    gate_owner = store_mod.store
    monkeypatch.setattr(gate_owner, "_gates", {})
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(trends, "utc_now", lambda: NOW)

    async def slow_hours(
        s: AsyncSession,
        name: str,
        start: datetime,
        stop: datetime,
        filters: Iterable[TagIs],
    ) -> list[Row]:
        await asyncio.sleep(SLOW_HOURLY_S)
        return []

    async def no_days(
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

    async def board_total(
        s: AsyncSession, name: str, start: datetime, stop: datetime
    ) -> list[Row]:
        return [{"_value": 1.0}]

    monkeypatch.setattr(usage_crud, "hour_sums", slow_hours)
    monkeypatch.setattr(usage_crud, "day_sums", no_days)
    monkeypatch.setattr(usage_crud, "metric_total", board_total)
    hourly_reads: list[tuple[str, ...]] = []
    real_hourly = history.HistoryCoreService.hourly

    async def counted(
        self: history.HistoryCoreService,
        period: Period,
        filters: Mapping[HistoryDimension, tuple[str, ...]],
        now: datetime | None = None,
        *,
        read: bool = True,
    ) -> HourGrid:
        hourly_reads.append(tuple(filters.get(HistoryDimension.SKILL, ())))
        return await real_hourly(self, period, filters, now, read=read)

    monkeypatch.setattr(history.HistoryCoreService, "hourly", counted)
    # The route: a claimed device's key, a skill filter of the caller's choosing, one hourly
    # read of its own (one request at a time: the suite's one connection runs one statement).
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        key = await claimed_device_key(client, db)
        r = await client.get(
            "/api/v1/usage/trends",
            params=[("range", "7d"), ("skill", "probe")],
            headers={"Authorization": f"Bearer {key}"},
        )
    assert r.status_code == 200, r.text
    assert hourly_reads == [("probe",)]
    # The same reads side by side, as 24 such requests make them (the route's own call).
    pages = [
        asyncio.create_task(
            UsageTrendsCoreService.trends(
                HistoryChoice(filters={HistoryDimension.SKILL: (f"s{i}",)}), NOW
            )
        )
        for i in range(24)
    ]
    await asyncio.sleep(0.3)  # the hourly reads are queued on the gate
    began = time.monotonic()
    await gate_owner.query(
        core.Q_TOTAL, {"start": NOW - timedelta(hours=1), "stop": NOW}
    )
    waited = time.monotonic() - began
    await asyncio.gather(*pages)
    assert len(hourly_reads) == 25
    assert waited < core.VIEWER_WAIT_S, (
        f"Today's board read waited {waited:.1f} s behind device-key Trends reads"
    )


async def test_control_one_trends_request_leaves_the_board_read_prompt(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same with one honest Trends request: the board read is not held up."""
    monkeypatch.setattr(store_mod.store, "_gates", {})
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(trends, "utc_now", lambda: NOW)

    async def slow_hours(
        s: AsyncSession,
        name: str,
        start: datetime,
        stop: datetime,
        filters: Iterable[TagIs],
    ) -> list[Row]:
        await asyncio.sleep(SLOW_HOURLY_S)
        return []

    async def no_days(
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

    async def board_total(
        s: AsyncSession, name: str, start: datetime, stop: datetime
    ) -> list[Row]:
        return [{"_value": 1.0}]

    monkeypatch.setattr(store_mod, "READ_PARALLEL", 4)
    monkeypatch.setattr(usage_crud, "hour_sums", slow_hours)
    monkeypatch.setattr(usage_crud, "day_sums", no_days)
    monkeypatch.setattr(usage_crud, "metric_total", board_total)
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        key = await claimed_device_key(client, db)
        page = asyncio.create_task(
            client.get(
                "/api/v1/usage/trends",
                params=[("range", "7d")],
                headers={"Authorization": f"Bearer {key}"},
            )
        )
        await asyncio.sleep(0.1)
        began = time.monotonic()
        await store_mod.store.query(
            core.Q_TOTAL, {"start": NOW - timedelta(hours=1), "stop": NOW}
        )
        waited = time.monotonic() - began
        assert (await page).status_code == 200
    assert waited < core.VIEWER_WAIT_S


# ── Hostile bytes in a URL filter value ──────────────────────────────────────────────────────


async def test_invalid_utf8_and_surrogate_bytes_in_trends_filters_render(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`?repo=%ED%A0%80` (a UTF-8-encoded lone surrogate), `%FF`, an overlong NUL (`%C0%80`),
    a noncharacter: the page renders (each value matches nothing), never a 500 from the
    driver's encoder or PostgreSQL."""
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(trends, "utc_now", lambda: NOW)
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        key = await claimed_device_key(client, db)
        auth = {"Authorization": f"Bearer {key}"}
        for raw in ("%ED%A0%80", "%FF", "%C0%80", "a%EF%BF%BEb", "%F4%90%80%80"):
            r = await client.get(f"/trends?range=7d&repo={raw}&skill={raw}")
            assert r.status_code == 200, ("page", raw, r.status_code)
            r = await client.get(
                f"/api/v1/usage/trends?range=7d&repo={raw}&skill={raw}", headers=auth
            )
            assert r.status_code == 200, ("api", raw, r.status_code)
