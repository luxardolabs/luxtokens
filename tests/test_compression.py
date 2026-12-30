"""TimescaleDB compression on the telemetry hypertables (migrations 009 and 021): both are in chunks
of a day, compressed by a policy once a day old, segmented by `name` (every read filters on it) and
ordered by time; the metrics' merge into chunks of 7 days as they are compressed; a compressed chunk still answers the reads, and a retried export landing in one is still stored
once (the insert's ON CONFLICT DO NOTHING holds on compressed chunks)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import telemetry_crud, usage_crud
from app.schemas.telemetry_schema import EventRecord, MetricPointRecord

TABLES = ("claude_event", "claude_metric")
COST = "claude_code.cost.usage"


async def test_both_hypertables_compress_by_name_ordered_by_time(
    db: AsyncSession,
) -> None:
    rows = (
        await db.execute(
            text(
                "SELECT hypertable_name, compression_enabled"
                " FROM timescaledb_information.hypertables"
                " WHERE hypertable_name = ANY(:t)"
            ),
            {"t": list(TABLES)},
        )
    ).all()
    assert sorted(rows) == [(t, True) for t in TABLES]
    settings = (
        await db.execute(
            text(
                "SELECT hypertable::text, segmentby, orderby"
                " FROM timescaledb_information.hypertable_compression_settings"
                " WHERE hypertable::text = ANY(:t)"
            ),
            {"t": list(TABLES)},
        )
    ).all()
    assert len(settings) == 2
    for _, segmentby, orderby in settings:
        assert segmentby == "name"
        assert orderby == '"time" DESC,id DESC', orderby


async def test_a_policy_compresses_each_chunk_older_than_a_day(
    db: AsyncSession,
) -> None:
    jobs = (
        await db.execute(
            text(
                "SELECT hypertable_name, config->>'compress_after'"
                " FROM timescaledb_information.jobs"
                " WHERE proc_name = 'policy_compression' AND hypertable_name = ANY(:t)"
            ),
            {"t": list(TABLES)},
        )
    ).all()
    assert sorted(jobs) == [(t, "1 day") for t in TABLES]


async def _compress_old_chunks(db: AsyncSession, table: str) -> int:
    chunks = (
        await db.execute(
            text(
                "SELECT compress_chunk(c, if_not_compressed => true)"
                f" FROM show_chunks('{table}', older_than => now() - interval '7 days') c"
            )
        )
    ).all()
    return len(chunks)


def _point(at: datetime, usd: float, series: str) -> MetricPointRecord:
    return MetricPointRecord(
        time=at,
        start_time=None,
        name=COST,
        unit="USD",
        value=usd,
        session_id="s1",
        host_name="host10",
        repository="luxtokens",
        model="claude-opus-5-5",
        type=None,
        attributes={},
        series_key=series,
    )


def _event(at: datetime, series: str) -> EventRecord:
    return EventRecord(
        time=at,
        name="api_request",
        session_id="s1",
        host_name="host10",
        repository="luxtokens",
        model="claude-opus-5-5",
        body=None,
        attributes={"cost_usd": 0.5},
        series_key=series,
    )


async def test_a_compressed_chunk_answers_reads_and_stores_a_retry_once(
    db: AsyncSession,
) -> None:
    old = datetime.now(UTC) - timedelta(days=30)
    span = (old - timedelta(hours=1), old + timedelta(hours=1))
    assert (
        await telemetry_crud.insert_metric_points(
            db, [_point(old, 2.0, "a"), _point(old + timedelta(minutes=1), 3.0, "b")]
        )
        == 2
    )
    assert await telemetry_crud.insert_events(db, [_event(old, "e1")]) == 1

    assert await _compress_old_chunks(db, "claude_metric") >= 1
    assert await _compress_old_chunks(db, "claude_event") >= 1

    assert await usage_crud.metric_total(db, COST, *span) == [{"_value": 5.0}]
    # A retried export (same series, same time) is skipped; a new point is stored.
    assert await telemetry_crud.insert_metric_points(db, [_point(old, 2.0, "a")]) == 0
    assert await telemetry_crud.insert_events(db, [_event(old, "e1")]) == 0
    assert (
        await telemetry_crud.insert_metric_points(
            db, [_point(old + timedelta(minutes=2), 4.0, "c")]
        )
        == 1
    )
    assert await usage_crud.metric_total(db, COST, *span) == [{"_value": 9.0}]
    events = await db.scalar(
        text("SELECT count(*) FROM claude_event WHERE time >= :start AND time < :stop"),
        {"start": span[0], "stop": span[1]},
    )
    assert events == 1


async def _bulk(db: AsyncSession, table: str, at: datetime, n: int) -> None:
    """n stored rows, one a second from `at`, each its own series: a busy week's chunk."""
    columns = (
        "time, start_time, name, unit, value, session_id, host_name, repository, model,"
        " type, attributes, series_key"
        if table == "claude_metric"
        else "time, name, session_id, host_name, repository, model, body, attributes,"
        " series_key"
    )
    values = (
        "CAST(:at AS timestamptz) + g * interval '1 second', NULL, :name, 'USD', 0.001,"
        " 's', 'h', 'r', 'm', NULL, '{}'::jsonb, 'bulk' || g"
        if table == "claude_metric"
        else "CAST(:at AS timestamptz) + g * interval '1 second', 'api_request', 's', 'h',"
        " 'r', 'm', NULL, '{}'::jsonb, 'bulk' || g"
    )
    await db.execute(
        text(
            f"INSERT INTO {table} ({columns}) SELECT {values}"
            " FROM generate_series(0, :n - 1) g"
        ),
        {"at": at, "n": n, "name": COST},
    )


async def _backfilled_day(db: AsyncSession, table: str, compress: bool) -> int:
    """A backfill's day of 1000 new rows written over a stored, busy chunk a month old."""
    at = datetime.now(UTC) - timedelta(days=30)
    await _bulk(db, table, at, 150_000)
    if compress:
        assert await _compress_old_chunks(db, table) >= 1
    times = [at + timedelta(seconds=150 * i + 7) for i in range(1000)]
    if table == "claude_metric":
        return await telemetry_crud.insert_metric_points(
            db, [_point(t, 0.5, f"new{i}") for i, t in enumerate(times)]
        )
    return await telemetry_crud.insert_events(
        db, [_event(t, f"new{i}") for i, t in enumerate(times)]
    )


async def test_a_backfilled_day_is_written_into_a_busy_uncompressed_chunk(
    db: AsyncSession,
) -> None:
    assert await _backfilled_day(db, "claude_metric", compress=False) == 1000


async def test_a_backfilled_day_of_metrics_is_written_into_a_busy_compressed_chunk(
    db: AsyncSession,
) -> None:
    # Each new row's unique-index check decompresses the stored rows near it; TimescaleDB caps
    # that per transaction (100 000 by default), past which the day's insert aborted.
    assert await _backfilled_day(db, "claude_metric", compress=True) == 1000


async def test_a_backfilled_day_of_events_is_written_into_a_busy_compressed_chunk(
    db: AsyncSession,
) -> None:
    assert await _backfilled_day(db, "claude_event", compress=True) == 1000


async def test_a_column_type_change_needs_the_chunks_decompressed_first(
    db: AsyncSession,
) -> None:
    """What a later migration can do on a compressed hypertable, as migration 009 and CLAUDE.md
    say: add or drop a column, add an index, drop chunks; not change a column's type."""
    await telemetry_crud.insert_metric_points(
        db, [_point(datetime.now(UTC) - timedelta(days=30), 2.0, "a")]
    )
    await _compress_old_chunks(db, "claude_metric")
    works = (
        "ALTER TABLE claude_metric ADD COLUMN probe text NOT NULL DEFAULT 'x'",
        "CREATE INDEX probe_ix ON claude_metric (model, time)",
        "SELECT drop_chunks('claude_metric', older_than => now() - interval '20 days')",
    )
    for sql in works:
        async with db.begin_nested():
            await db.execute(text(sql))
    await telemetry_crud.insert_metric_points(
        db, [_point(datetime.now(UTC) - timedelta(days=30), 2.0, "b")]
    )
    await _compress_old_chunks(db, "claude_metric")
    with pytest.raises(DBAPIError, match="compressed chunks"):
        async with db.begin_nested():
            await db.execute(
                text("ALTER TABLE claude_metric ALTER COLUMN value TYPE numeric")
            )


async def _chunks(db: AsyncSession, table: str) -> list[tuple[timedelta, bool]]:
    rows = await db.execute(
        text(
            "SELECT range_end - range_start, is_compressed"
            " FROM timescaledb_information.chunks WHERE hypertable_name = :t"
            " ORDER BY range_start"
        ),
        {"t": table},
    )
    return [(length, compressed) for length, compressed in rows.all()]


async def test_ten_days_are_ten_chunks_and_the_metrics_merge_into_weeks(
    db: AsyncSession,
) -> None:
    """Metric points are kept for good, so a chunk per day would be 365 a year for each read of the
    whole history to open."""
    first = datetime(
        2026, 12, 3, 12, tzinfo=UTC
    )  # a Thursday, where a 7-day chunk begins
    days = [first + timedelta(days=n) for n in range(10)]
    await telemetry_crud.insert_metric_points(
        db, [_point(at, 1.0, f"m{n}") for n, at in enumerate(days)]
    )
    await telemetry_crud.insert_events(
        db, [_event(at, f"e{n}") for n, at in enumerate(days)]
    )
    day = timedelta(days=1)
    for table in TABLES:
        assert await _chunks(db, table) == [(day, False)] * 10, table
        chunks = await db.scalars(
            text(f"SELECT c::text FROM show_chunks('{table}') c ORDER BY c::oid")
        )
        for chunk in chunks.all():
            await db.execute(
                text("SELECT compress_chunk(CAST(:c AS regclass))"), {"c": chunk}
            )
    assert await _chunks(db, "claude_event") == [(day, True)] * 10
    assert await _chunks(db, "claude_metric") == [(7 * day, True), (3 * day, True)]
    total = await usage_crud.metric_total(db, COST, days[0], days[-1] + day)
    assert total == [{"_value": 10.0}]
    # A retried export into a merged chunk is still stored once.
    again = [_point(days[3], 1.0, "m3")]
    assert await telemetry_crud.insert_metric_points(db, again) == 0
