"""`make dev-sync`'s copy at its edges: a rerun into a compressed chunk stores nothing twice (a
NULL window start included, which the series index treats as equal), the window holds its start
and leaves out its stop to the microsecond, and the session's time zone does not move it."""

import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import telemetry_crud
from app.crud.telemetry_crud import SyncTable
from app.schemas.telemetry_schema import EventRecord, MetricPointRecord

OLD = datetime.now(UTC) - timedelta(days=30)


def _metric(at: datetime, key: str, start: datetime | None) -> MetricPointRecord:
    return MetricPointRecord(
        time=at,
        start_time=start,
        name="claude_code.cost.usage",
        unit="USD",
        value=1.0,
        session_id="s1",
        host_name=None,
        repository=None,
        model=None,
        type=None,
        attributes={"big": 10**30, "s": "é "},
        series_key=key,
    )


def _event(at: datetime, key: str) -> EventRecord:
    return EventRecord(
        time=at,
        name="api_request",
        session_id=None,
        host_name=None,
        repository=None,
        model=None,
        body=None,
        attributes={"cost_usd": "0.1"},
        series_key=key,
    )


async def _count(db: AsyncSession, table: SyncTable, key: str) -> int:
    result = await db.execute(
        text(f"SELECT count(*) FROM {table} WHERE series_key = :k"), {"k": key}
    )
    return int(result.scalar_one())


async def _compress(db: AsyncSession, table: SyncTable) -> None:
    done = (
        await db.execute(
            text(
                "SELECT compress_chunk(c, if_not_compressed => true)"
                f" FROM show_chunks('{table}', older_than => now() - interval '7 days') c"
            )
        )
    ).all()
    assert done


async def _export(db: AsyncSession, table: SyncTable, at: datetime) -> bytes:
    out = io.BytesIO()
    await telemetry_crud.export_rows(
        db, table, at - timedelta(hours=1), at + timedelta(hours=1), out
    )
    return out.getvalue()


async def test_a_null_window_start_in_a_compressed_chunk_is_stored_once(
    db: AsyncSession,
) -> None:
    await telemetry_crud.insert_metric_points(db, [_metric(OLD, "nullstart", None)])
    stream = await _export(db, "claude_metric", OLD)
    await _compress(db, "claude_metric")
    got = await telemetry_crud.import_rows(db, "claude_metric", io.BytesIO(stream))
    assert await _count(db, "claude_metric", "nullstart") == 1
    assert got == (1, 0)


async def test_a_set_window_start_in_a_compressed_chunk_is_stored_once(
    db: AsyncSession,
) -> None:
    at = OLD + timedelta(minutes=5)
    await telemetry_crud.insert_metric_points(
        db, [_metric(at, "setstart", at - timedelta(minutes=1))]
    )
    stream = await _export(db, "claude_metric", at)
    await _compress(db, "claude_metric")
    got = await telemetry_crud.import_rows(db, "claude_metric", io.BytesIO(stream))
    assert await _count(db, "claude_metric", "setstart") == 1
    assert got == (1, 0)


async def test_a_null_window_start_uncompressed_is_stored_once(
    db: AsyncSession,
) -> None:
    at = datetime.now(UTC) - timedelta(hours=2)
    await telemetry_crud.insert_metric_points(db, [_metric(at, "nullhot", None)])
    stream = await _export(db, "claude_metric", at)
    got = await telemetry_crud.import_rows(db, "claude_metric", io.BytesIO(stream))
    assert await _count(db, "claude_metric", "nullhot") == 1
    assert got == (1, 0)


async def test_an_event_in_a_compressed_chunk_is_stored_once(db: AsyncSession) -> None:
    await telemetry_crud.insert_events(db, [_event(OLD, "ev-old")])
    stream = await _export(db, "claude_event", OLD)
    await _compress(db, "claude_event")
    got = await telemetry_crud.import_rows(db, "claude_event", io.BytesIO(stream))
    assert await _count(db, "claude_event", "ev-old") == 1
    assert got == (1, 0)


async def test_window_edges_to_the_microsecond(db: AsyncSession) -> None:
    edge = datetime.now(UTC).replace(microsecond=123456) - timedelta(hours=3)
    await telemetry_crud.insert_metric_points(
        db,
        [
            _metric(edge, "at-start", edge),
            _metric(edge - timedelta(microseconds=1), "just-before", edge),
            _metric(edge + timedelta(hours=1), "at-stop", edge),
        ],
    )
    out = io.BytesIO()
    await telemetry_crud.export_rows(
        db, "claude_metric", edge, edge + timedelta(hours=1), out
    )
    await db.execute(text("DELETE FROM claude_metric"))
    await telemetry_crud.import_rows(db, "claude_metric", io.BytesIO(out.getvalue()))
    keys = (await db.execute(text("SELECT series_key FROM claude_metric"))).scalars()
    assert set(keys) == {"at-start"}


async def test_session_timezone_does_not_shift_the_window(db: AsyncSession) -> None:
    # prod's psql runs the statement in the server's own TimeZone; the literals carry offsets.
    at = datetime.now(UTC) - timedelta(hours=3)
    await telemetry_crud.insert_metric_points(db, [_metric(at, "tz", at)])
    query = telemetry_crud.export_query(
        "claude_metric",
        at - timedelta(minutes=1),
        at + timedelta(minutes=1),
        db.get_bind().dialect,
    )
    await db.execute(text("SET LOCAL TimeZone = 'America/Chicago'"))
    rows = (await db.execute(text(query))).all()
    assert [r[-1] for r in rows] == ["tz"]


def test_the_import_step_runs_with_a_timeout_a_month_of_events_fits() -> None:
    """A month of events, inserted across compressed chunks, takes minutes: the import (and its
    rollup refresh) runs with its own long statement timeout, not the app's 60 s."""
    makefile = (Path(__file__).resolve().parent.parent / "Makefile").read_text()
    recipe = makefile[makefile.index("\ndev-sync:") :].split("\n\n", 1)[0]
    [import_step] = [
        part for part in recipe.split("|") if "app.scripts.dev_sync import" in part
    ]
    assert "-e DATABASE__COMMAND_TIMEOUT=$(DEV_SYNC_TIMEOUT)" in import_step
    timeout = int(makefile.split("\nDEV_SYNC_TIMEOUT := ", 1)[1].split()[0])
    assert timeout >= 1800
