"""Migration 013's refusal on the real TimescaleDB test stack:
the guard's own SQL (no fake bind), with the rollup's rows materialized the way a refresh writes
them (copied from the real-time view into its materialized hypertable, on the test's rolled-back
transaction, since a refresh cannot run inside one)."""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.crud import telemetry_crud
from app.schemas.telemetry_schema import EventRecord

MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "013_event_daily_request_tags.py"
)


# The release step's check, as release-actions/LUXTOKENS-132.md writes it: "0 while it is safe".
def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_013_adv_r2", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _event(at: datetime, key: str) -> EventRecord:
    return EventRecord(
        time=at,
        name="api_request",
        session_id="s1",
        host_name="host10",
        repository="luxtokens",
        model="claude-opus-5-5",
        body=None,
        attributes={"query_source": "repl_main_thread", "user.email": "a@x.io"},
        series_key=key,
    )


def _guard(session: Session, module: ModuleType, direction: str = "") -> None:
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    module.op = Operations(MigrationContext.configure(session.connection()))
    if direction:
        getattr(module, direction)()
    else:
        module._refuse_if_raw_events_are_gone()


async def _refused(db: AsyncSession, direction: str = "") -> str | None:
    module = _migration()
    try:
        await db.run_sync(lambda s: _guard(s, module, direction))
    except RuntimeError as e:
        return str(e)
    return None


async def _materialize(db: AsyncSession) -> int:
    """Write the view's current rows into its materialized hypertable, as a refresh would."""
    table = (
        await db.execute(
            text(
                "SELECT format('%I.%I', materialization_hypertable_schema,"
                " materialization_hypertable_name)"
                " FROM timescaledb_information.continuous_aggregates"
                " WHERE view_name = 'claude_event_daily'"
            )
        )
    ).scalar_one()
    cols = ", ".join(
        r[0]
        for r in (
            await db.execute(
                text(
                    "SELECT attname FROM pg_attribute WHERE attrelid = CAST(:t AS regclass)"
                    " AND attnum > 0 AND NOT attisdropped ORDER BY attnum"
                ),
                {"t": table},
            )
        ).all()
    )
    result = await db.execute(
        text(f"INSERT INTO {table} ({cols}) SELECT {cols} FROM claude_event_daily")
    )
    return int(result.rowcount)


async def _chunks(db: AsyncSession) -> int:
    return int(
        (
            await db.execute(
                text(
                    "SELECT count(*) FROM timescaledb_information.chunks"
                    " WHERE hypertable_name = 'claude_event'"
                )
            )
        ).scalar_one()
    )


async def test_the_real_guard_passes_an_intact_store_and_reads_day_both_ways(
    db: AsyncSession,
) -> None:
    # Friday 2026-11-20 21:00Z (prod's first day): inside the chunk that starts Thu 19 00:00Z.
    await telemetry_crud.insert_events(
        db, [_event(datetime(2026, 11, 20, 21, tzinfo=UTC), "c1")]
    )
    assert await _materialize(db) == 1
    assert await _refused(db) is None
    # Upgrade, materialize the new view, then downgrade: the guard reads `day` from each
    # materialized hypertable inside the transaction.
    assert await _refused(db, "upgrade") is None
    assert await _materialize(db) == 1
    assert await _refused(db, "downgrade") is None


async def test_an_intact_store_whose_first_event_is_a_wednesday_evening_is_not_refused(
    db: AsyncSession,
) -> None:
    """Chunks start Thursday 00:00Z; Chicago's Wednesday runs to Thursday 05:00/06:00Z. A store
    whose first event falls in those hours (dev after `make dev-sync DAYS=N` run on such an hour:
    its window starts at now - N days and its refresh materializes that whole Chicago day) has
    lost nothing, yet its first materialized day starts before its oldest chunk."""
    await telemetry_crud.insert_events(
        db, [_event(datetime(2026, 11, 26, 1, tzinfo=UTC), "w1")]
    )
    assert await _materialize(db) == 1
    # Every raw event is still there; no drop ran.
    assert (
        await db.execute(text("SELECT count(*) FROM claude_event"))
    ).scalar_one() == 1
    # Nothing was dropped and every raw event is still there: the rebuild must not refuse.
    assert await _refused(db, "upgrade") is None


async def test_the_guard_sees_a_dropped_chunk(
    db: AsyncSession,
) -> None:
    """Once the retention job drops a chunk whose days the rollup holds, the guard refuses."""
    await telemetry_crud.insert_events(
        db,
        [
            _event(datetime(2026, 10, 2, 18, tzinfo=UTC), "old"),
            _event(datetime(2026, 11, 20, 21, tzinfo=UTC), "new"),
        ],
    )
    assert await _materialize(db) == 2
    chunks_before = await _chunks(db)
    # Nothing dropped: the guard passes.
    assert await _refused(db) is None
    await db.execute(
        text(
            "SELECT drop_chunks('claude_event',"
            " older_than => CAST('2026-11-01T00:00Z' AS timestamptz))"
        )
    )
    # The October chunk was dropped, as the retention job drops it.
    assert await _chunks(db) == chunks_before - 1
    assert await _refused(db) is not None
