"""`make dev-sync`'s two halves (app/scripts/dev_sync.py over app/crud/telemetry_crud.py): the
export writes a window of a hypertable as a binary COPY stream, read where the server refuses any
write; the import stores the stream, skipping what the store already holds (compressed chunks
included), and refuses any environment but dev."""

import io
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.crud import telemetry_crud
from app.crud.telemetry_crud import SyncTable
from app.schemas.telemetry_schema import EventRecord, MetricPointRecord
from app.scripts import dev_sync

NOW = datetime(2026, 12, 8, 18, 0, tzinfo=UTC)
START = NOW - timedelta(days=7)
# A month before the database's clock: in a chunk the compression policy compresses (one that
# ends more than 7 days ago).
OLD = datetime.now(UTC) - timedelta(days=30)


def _metric(at: datetime, key: str, value: float) -> MetricPointRecord:
    return MetricPointRecord(
        time=at,
        start_time=at - timedelta(minutes=1),
        name="claude_code.cost.usage",
        unit="USD",
        value=value,
        session_id="s1",
        host_name="host10",
        repository="luxtokens",
        model="claude-opus-5-5",
        type=None,
        attributes={"session.id": "s1", "nested": {"a": [1, "b"]}},
        series_key=key,
    )


def _event(at: datetime, key: str) -> EventRecord:
    return EventRecord(
        time=at,
        name="api_request",
        session_id="s1",
        host_name="host10",
        repository="luxtokens",
        model="claude-opus-5-5",
        body=None,
        attributes={"input_tokens": "12", "cache_read_tokens": 40_000},
        series_key=key,
    )


async def _rows(db: AsyncSession, table: SyncTable) -> list[tuple[object, ...]]:
    cols = ", ".join(c.name for c in telemetry_crud.sync_columns(table))
    result = await db.execute(
        text(f"SELECT {cols} FROM {table} ORDER BY time, series_key")
    )
    return [tuple(r) for r in result]


def _in_window(rows: list[tuple[object, ...]]) -> list[tuple[object, ...]]:
    return [r for r in rows if isinstance(r[0], datetime) and START <= r[0] < NOW]


async def _export(db: AsyncSession, table: SyncTable) -> bytes:
    out = io.BytesIO()
    await telemetry_crud.export_rows(db, table, START, NOW, out)
    return out.getvalue()


async def _seed(db: AsyncSession) -> None:
    await telemetry_crud.insert_metric_points(
        db,
        [
            _metric(NOW - timedelta(hours=1), "m1", 0.25),
            _metric(NOW - timedelta(days=2), "m2", 1.5),
            _metric(START - timedelta(seconds=1), "before", 9.0),
            _metric(NOW, "at-stop", 9.0),
        ],
    )
    await telemetry_crud.insert_events(
        db,
        [_event(NOW - timedelta(hours=2), "e1"), _event(NOW - timedelta(days=3), "e2")],
    )


async def test_a_copy_round_trips_the_window_and_a_rerun_stores_nothing(
    db: AsyncSession,
) -> None:
    await _seed(db)
    for table in telemetry_crud.SYNC_TABLES:
        before = _in_window(await _rows(db, table))
        stream = await _export(db, table)
        await db.execute(text(f"DELETE FROM {table}"))
        assert await telemetry_crud.import_rows(db, table, io.BytesIO(stream)) == (2, 2)
        assert await _rows(db, table) == before, table
        assert await telemetry_crud.import_rows(db, table, io.BytesIO(stream)) == (2, 0)
        assert await _rows(db, table) == before, table


async def test_the_window_leaves_out_its_stop_and_what_came_before_its_start(
    db: AsyncSession,
) -> None:
    await _seed(db)
    stream = await _export(db, "claude_metric")
    await db.execute(text("DELETE FROM claude_metric"))
    await telemetry_crud.import_rows(db, "claude_metric", io.BytesIO(stream))
    assert {r[-1] for r in await _rows(db, "claude_metric")} == {"m1", "m2"}


async def test_the_export_reads_where_a_write_fails_and_leaves_the_session_writable(
    db: AsyncSession,
) -> None:
    async with telemetry_crud.read_only(db):
        with pytest.raises(DBAPIError, match="read-only transaction"):
            async with db.begin_nested():
                await db.execute(text("DELETE FROM claude_metric"))
    await telemetry_crud.insert_events(db, [_event(NOW, "after")])


async def test_a_row_already_in_a_compressed_chunk_is_skipped(db: AsyncSession) -> None:
    await telemetry_crud.insert_metric_points(db, [_metric(OLD, "old", 2.0)])
    out = io.BytesIO()
    await telemetry_crud.export_rows(
        db, "claude_metric", OLD - timedelta(hours=1), OLD + timedelta(hours=1), out
    )
    compressed = (
        await db.execute(
            text(
                "SELECT compress_chunk(c, if_not_compressed => true)"
                " FROM show_chunks('claude_metric', older_than => now() - interval '7 days') c"
            )
        )
    ).all()
    assert compressed, "the old row's chunk was not compressed"
    stream = io.BytesIO(out.getvalue())
    assert await telemetry_crud.import_rows(db, "claude_metric", stream) == (1, 0)


def test_days_are_1_to_29() -> None:
    args = dev_sync.parse_args(
        ["export-sql", "--table", "claude_event", "--days", "29"]
    )
    assert args.days == 29
    for bad in ("0", "30", "seven"):
        with pytest.raises(SystemExit):
            dev_sync.parse_args(["import", "--table", "claude_event", "--days", bad])


def test_the_window_starts_no_earlier_than_the_data_floor() -> None:
    now = datetime(2026, 11, 25, tzinfo=UTC)
    assert dev_sync.window(29, now) == (dev_sync.DATA_FLOOR, now)


def test_the_rollup_refresh_starts_at_the_rollups_days_start() -> None:
    # 2026-12-02 05:30Z is 23:30 on Dec 1 in Chicago: the refresh starts at Dec 1 00:00 there.
    at = datetime(2026, 12, 2, 5, 30, tzinfo=UTC)
    assert dev_sync.rollup_start(at, "America/Chicago") == datetime(
        2026, 12, 1, 6, 0, tzinfo=UTC
    )


async def test_the_import_refreshes_from_the_rollups_own_midnight(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rollup is Chicago's whatever DEFAULT_TIMEZONE says now."""
    starts: list[datetime] = []

    async def refreshed(_: object, start: datetime, _stop: datetime) -> None:
        starts.append(start)

    stream = await _export(db, "claude_event")
    # The refresh runs on a connection of its own, which the test's transaction cannot give.
    conn = AsyncMock()
    engine = MagicMock()
    engine.connect.return_value.__aenter__ = AsyncMock(return_value=conn)
    monkeypatch.setattr(dev_sync, "get_engine", lambda: engine)
    monkeypatch.setattr(telemetry_crud, "refresh_event_rollup", refreshed)
    monkeypatch.setattr(settings, "environment", "dev")
    monkeypatch.setattr(settings, "default_timezone", "Asia/Tokyo")
    args = dev_sync.parse_args(["import", "--table", "claude_event", "--days", "7"])
    assert await dev_sync.run(args, NOW, io.BytesIO(stream), io.StringIO()) == 0
    # The window starts 2026-12-01 18:00Z, on Dec 1 in Chicago.
    assert starts == [datetime(2026, 12, 1, 6, 0, tzinfo=UTC)]


async def test_the_import_refuses_any_environment_but_dev(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _seed(db)
    stream = await _export(db, "claude_metric")
    await db.execute(text("DELETE FROM claude_metric"))
    args = dev_sync.parse_args(["import", "--table", "claude_metric", "--days", "7"])
    for environment in ("production", "test", "staging"):
        monkeypatch.setattr(settings, "environment", environment)
        assert await dev_sync.run(args, NOW, io.BytesIO(stream), io.StringIO()) == 2
        assert "REFUSING" in capsys.readouterr().err
    assert await _rows(db, "claude_metric") == []
    monkeypatch.setattr(settings, "environment", "dev")
    assert await dev_sync.run(args, NOW, io.BytesIO(stream), io.StringIO()) == 0
    assert len(await _rows(db, "claude_metric")) == 2


async def test_export_sql_prints_the_copy_of_the_window_export_rows_reads(
    db: AsyncSession,
) -> None:
    args = dev_sync.parse_args(["export-sql", "--table", "claude_event", "--days", "7"])
    out = io.StringIO()
    assert await dev_sync.run(args, NOW, io.BytesIO(), out) == 0
    query = telemetry_crud.export_query(
        "claude_event", START, NOW, db.get_bind().dialect
    )
    assert out.getvalue() == f"COPY ({query}) TO STDOUT (FORMAT binary);\n"
    assert "'2026-12-01 18:00:00+00:00'" in query
    assert "'2026-12-08 18:00:00+00:00'" in query
    assert " id" not in query.split("FROM")[0]


async def test_the_rollup_refresh_call_is_one_the_server_accepts(
    db: AsyncSession,
) -> None:
    # The suite runs every test in one transaction, where a refresh is refused; the server says so
    # only once it has parsed the call and typed its window, so reaching that refusal shows the
    # call itself is sound (an untyped window is refused earlier, as a parameter it cannot type).
    with pytest.raises(DBAPIError, match="cannot run inside a transaction block"):
        async with db.begin_nested():
            await telemetry_crud.refresh_event_rollup(
                await db.connection(),
                dev_sync.rollup_start(START, "America/Chicago"),
                START + timedelta(days=3),
            )
