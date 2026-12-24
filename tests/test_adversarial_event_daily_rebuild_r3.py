"""Migration 013's refusal on the real TimescaleDB test stack, day by day: prod's shape passes, a
Chicago Wednesday cut by a chunk drop at Thursday 00:00Z is refused, and an event stamped weeks
earlier cannot hide a dropped chunk. Rows are materialized by copying the real-time view's rows into
the materialized hypertable inside the test's rolled-back transaction (round 2's helpers)."""

from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import telemetry_crud
from tests.test_adversarial_event_daily_rebuild_r2 import (
    _event,
    _materialize,
    _refused,
)


async def test_prods_shape_intact_passes(db: AsyncSession) -> None:
    """Prod's shape (first day Friday 2026-11-20, chunk from Thursday 19 00:00Z), intact."""
    await telemetry_crud.insert_events(
        db, [_event(datetime(2026, 11, 20, 21, tzinfo=UTC), "p1")]
    )
    assert await _materialize(db) == 1
    assert await _refused(db) is None


async def test_a_wednesday_cut_by_a_chunk_drop_is_refused(
    db: AsyncSession,
) -> None:
    """Chicago Wednesday 2026-11-25 runs 06:00Z Wed to 06:00Z Thu; the chunk [Nov 19, Nov 26)
    holds its first 18 hours. Once that chunk is dropped, Wednesday has lost an event."""
    await telemetry_crud.insert_events(
        db,
        [
            _event(datetime(2026, 11, 25, 20, tzinfo=UTC), "wed-early"),
            _event(datetime(2026, 11, 26, 2, tzinfo=UTC), "wed-late"),
        ],
    )
    assert await _materialize(db) == 1
    await db.execute(
        text(
            "SELECT drop_chunks('claude_event',"
            " older_than => CAST('2026-11-26T00:00Z' AS timestamptz))"
        )
    )
    assert (
        await db.execute(text("SELECT count(*) FROM claude_event"))
    ).scalar_one() == 1
    assert await _refused(db) is not None


async def test_a_stray_old_event_cannot_hide_a_dropped_chunk(
    db: AsyncSession,
) -> None:
    """A materialized day whose raw chunk is gone, plus one event stamped weeks earlier (a skewed
    client clock, stored before the intake bounded times) in a chunk of its own: each day is compared with its
    own raw events, so the stray hides nothing."""
    await telemetry_crud.insert_events(
        db, [_event(datetime(2026, 11, 20, 21, tzinfo=UTC), "lost")]
    )
    assert await _materialize(db) == 1
    await db.execute(
        text(
            "SELECT drop_chunks('claude_event',"
            " older_than => CAST('2026-11-26T00:00Z' AS timestamptz))"
        )
    )
    # With the chunk gone and nothing else, the guard refuses.
    assert await _refused(db) is not None
    await telemetry_crud.insert_events(
        db, [_event(datetime(2026, 11, 2, 12, tzinfo=UTC), "stray")]
    )
    # The rollup's Friday 20 still has no raw event of its own.
    assert (
        await db.execute(
            text(
                "SELECT count(*) FROM claude_event WHERE time >= '2026-11-20T06:00Z'"
                " AND time < '2026-11-21T06:00Z'"
            )
        )
    ).scalar_one() == 0
    assert await _refused(db) is not None, "the stray chunk let the guard pass"
