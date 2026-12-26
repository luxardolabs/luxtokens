"""The store's own figures, for the admin's Database page: its size and connections, each
hypertable's size, rows, chunks and compression, the events' daily rollup, the TimescaleDB jobs
(compression, retention, the rollup's refresh), and rows per day.

Read only. Every figure but the rows per day comes from the catalogue and TimescaleDB's own
functions (no table is scanned), each chunk's bytes on disk among them; the rows per day, and
each table's newest point, are bounded by a time range like every read of a hypertable.
"""

import re
from datetime import datetime, timedelta
from typing import NamedTuple

from sqlalchemy import (
    DateTime,
    Numeric,
    String,
    bindparam,
    column,
    func,
    literal,
    select,
    table,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import JobRunStatus, StoreJob
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric

HYPERTABLES = ("claude_metric", "claude_event")
ROLLUP = "claude_event_daily"
# The rollup's day and event count (migration 010).
_ROLLUP_DAYS = table(
    ROLLUP, column("day", DateTime(timezone=True)), column("n", Numeric)
)


# The zone in the rollup's definition: time_bucket('1 day'::interval, …, 'America/Chicago'::text).
_BUCKET_ZONE = re.compile(r"time_bucket\([^)]*?'([A-Za-z0-9_+/-]+)'::text")


class Totals(NamedTuple):
    size_bytes: int
    connections: int
    max_connections: int
    revision: str | None


class TableFigures(NamedTuple):
    """One hypertable (or the rollup's materialized one): its size, approximate rows, chunks
    (all and compressed), its bytes before and after compression (None when nothing is
    compressed), and where its first chunk starts."""

    name: str
    size_bytes: int
    rows: int
    chunks: int
    compressed_chunks: int
    before_bytes: int | None
    after_bytes: int | None
    first_chunk: datetime | None


class Job(NamedTuple):
    """One TimescaleDB job: what it does, on which table, how often, and how its runs went."""

    kind: StoreJob
    table: str
    every: timedelta | None
    last_status: JobRunStatus | None
    last_success: datetime | None
    next_start: datetime | None
    failures: int


async def totals(db: AsyncSession) -> Totals:
    row = (
        await db.execute(
            text(
                "SELECT pg_database_size(current_database()),"
                " (SELECT count(*) FROM pg_stat_activity"
                "  WHERE datname = current_database()),"
                " current_setting('max_connections')::int,"
                " (SELECT version_num FROM alembic_version LIMIT 1)"
            )
        )
    ).one()
    size, connections, most, revision = row
    return Totals(
        int(size),
        int(connections),
        int(most),
        revision if isinstance(revision, str) else None,
    )


class ChunkBytes(NamedTuple):
    """One chunk of a hypertable: the time range it holds, `[start, end)`, and its bytes on disk
    (table, indexes and TOAST; its compressed form once compressed)."""

    start: datetime
    end: datetime
    total_bytes: int


async def chunk_bytes(db: AsyncSession, name: str) -> list[ChunkBytes]:
    """Every chunk of hypertable `name`, oldest first, with its bytes on disk (TimescaleDB's
    `chunks_detailed_size`, from the catalogue: no table is scanned)."""
    result = await db.execute(
        text(
            """
            SELECT c.range_start, c.range_end, d.total_bytes
            FROM chunks_detailed_size(CAST(CAST(:rel AS text) AS regclass)) d
            JOIN timescaledb_information.chunks c
              ON c.chunk_schema = d.chunk_schema AND c.chunk_name = d.chunk_name
            WHERE c.hypertable_name = CAST(:name AS text)
            ORDER BY c.range_start
            """
        ),
        {"rel": name, "name": name},
    )
    return [
        ChunkBytes(start=start, end=end, total_bytes=int(n or 0))
        for start, end, n in result.all()
    ]


async def table_figures(db: AsyncSession, name: str) -> TableFigures:
    """`name`'s figures; the rollup's are its materialized hypertable's."""
    row = (
        await db.execute(
            text(
                """
                WITH t AS (
                    SELECT coalesce(
                        (SELECT format('%I.%I', materialization_hypertable_schema,
                                       materialization_hypertable_name)
                         FROM timescaledb_information.continuous_aggregates
                         WHERE view_name = :name),
                        :name)::regclass AS rel
                ), s AS (
                    SELECT * FROM hypertable_compression_stats((SELECT rel FROM t))
                )
                SELECT
                    hypertable_size((SELECT rel FROM t)),
                    approximate_row_count((SELECT rel FROM t)),
                    (SELECT total_chunks FROM s),
                    (SELECT number_compressed_chunks FROM s),
                    (SELECT before_compression_total_bytes FROM s),
                    (SELECT after_compression_total_bytes FROM s),
                    (SELECT min(range_start) FROM timescaledb_information.chunks c, t
                     WHERE format('%I.%I', c.hypertable_schema, c.hypertable_name)::regclass
                           = t.rel)
                """
            ),
            {"name": name},
        )
    ).one()
    size, rows, chunks, compressed, before, after, first = row
    return TableFigures(
        name=name,
        size_bytes=int(size or 0),
        rows=max(int(rows or 0), 0),
        chunks=int(chunks or 0),
        compressed_chunks=int(compressed or 0),
        before_bytes=int(before) if before is not None and compressed else None,
        after_bytes=int(after) if after is not None and compressed else None,
        first_chunk=first,
    )


async def jobs(db: AsyncSession) -> list[Job]:
    """Every TimescaleDB policy job on a table (compression, retention, the rollup's refresh),
    with its schedule and its runs; the server's own housekeeping jobs are left out."""
    result = await db.execute(
        text(
            """
            SELECT j.proc_name,
                   coalesce(ca.view_name, j.hypertable_name),
                   j.schedule_interval,
                   s.last_run_status,
                   nullif(s.last_successful_finish, '-infinity'::timestamptz),
                   nullif(s.next_start, '-infinity'::timestamptz),
                   coalesce(s.total_failures, 0)
            FROM timescaledb_information.jobs j
            LEFT JOIN timescaledb_information.job_stats s ON s.job_id = j.job_id
            LEFT JOIN timescaledb_information.continuous_aggregates ca
                   ON ca.materialization_hypertable_name = j.hypertable_name
            WHERE j.proc_name IN :kinds AND j.hypertable_name IS NOT NULL
            ORDER BY 2, 1
            """
        ).bindparams(bindparam("kinds", expanding=True)),
        {"kinds": [k.value for k in StoreJob]},
    )
    return [
        Job(
            StoreJob(kind),
            table,
            every,
            None if status is None else JobRunStatus(status),
            success,
            nxt,
            int(failures),
        )
        for kind, table, every, status, success, nxt, failures in result.all()
    ]


async def newest(
    db: AsyncSession, since: datetime, until: datetime
) -> dict[str, datetime | None]:
    """Each hypertable's newest point in `[since, until)` (None when it has none there)."""
    metric = (
        await db.execute(
            select(func.max(ClaudeMetric.time)).where(
                ClaudeMetric.time >= since, ClaudeMetric.time < until
            )
        )
    ).scalar_one()
    event = (
        await db.execute(
            select(func.max(ClaudeEvent.time)).where(
                ClaudeEvent.time >= since, ClaudeEvent.time < until
            )
        )
    ).scalar_one()
    return {"claude_metric": metric, "claude_event": event}


async def raw_rows_per_day(
    db: AsyncSession,
    model: type[ClaudeMetric] | type[ClaudeEvent],
    start: datetime,
    stop: datetime,
    zone: str,
) -> dict[datetime, int]:
    """A hypertable's rows per `zone` day in `[start, stop)`, keyed by each day's start."""
    day = func.time_bucket(
        literal(timedelta(days=1)),
        model.time,
        literal(zone, String),
        type_=DateTime(timezone=True),
    )
    result = await db.execute(
        select(day, func.count())
        .where(model.time >= start, model.time < stop)
        .group_by(day)
    )
    return {at: int(n) for at, n in result.all()}


async def has_rollup(db: AsyncSession) -> bool:
    """Whether the events' daily rollup is there."""
    found = await db.execute(
        text("SELECT to_regclass(CAST(:view AS text)) IS NOT NULL"), {"view": ROLLUP}
    )
    return bool(found.scalar_one())


async def rollup_zone(db: AsyncSession) -> str | None:
    """The time zone the events' daily rollup's days are in (migration 020); None when there is
    no rollup, or its definition names none."""
    definition = (
        await db.execute(
            text(
                "SELECT view_definition FROM timescaledb_information.continuous_aggregates"
                " WHERE view_name = :view"
            ),
            {"view": ROLLUP},
        )
    ).scalar_one_or_none()
    zone = _BUCKET_ZONE.search(str(definition))
    return None if zone is None else zone.group(1)


async def event_rows_per_day(
    db: AsyncSession, start: datetime, stop: datetime
) -> dict[datetime, int]:
    """claude_event's rows per day of the rollup's zone in `[start, stop)`, from the daily rollup (its `n`
    counts every event): keyed by each day's start."""
    c = _ROLLUP_DAYS.c
    result = await db.execute(
        select(c.day, func.sum(c.n)).where(c.day >= start, c.day < stop).group_by(c.day)
    )
    return {at: int(n) for at, n in result.all()}
