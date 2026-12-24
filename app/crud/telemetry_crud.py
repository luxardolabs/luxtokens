"""Writes to the telemetry hypertables (each row inserted once, a retried export's rows skipped),
and the copy of a window from one store to another (`make dev-sync`)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import BinaryIO, Literal

from asyncpg import Connection
from sqlalchemy import Column, MetaData, Table, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.models.base_model import Base
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric
from app.schemas.telemetry_schema import EventRecord, MetricPointRecord

# Rows per INSERT: 13 parameters a metric row, well under asyncpg's 32767 per statement.
BATCH = 1000
# A row inserted into a compressed chunk (a late export, a dev-sync import) has the stored rows
# near it decompressed to check the series index. TimescaleDB caps that per transaction
# (100 000 by default), which one imported day over a busy week passes, aborting the insert.
# Every insert lifts the cap for its own transaction: at one user's volume the work is bounded
# by the rows inserted.
UNCAPPED_DECOMPRESSION = text(
    "SET LOCAL timescaledb.max_tuples_decompressed_per_dml_transaction = 0"
)


async def insert_metric_points(
    db: AsyncSession, records: list[MetricPointRecord]
) -> int:
    """Insert the points; one already stored (same series, window and time) is skipped. Returns
    how many were new."""
    await db.execute(UNCAPPED_DECOMPRESSION)
    inserted = 0
    for start in range(0, len(records), BATCH):
        rows = [r.model_dump() for r in records[start : start + BATCH]]
        result = await db.execute(
            insert(ClaudeMetric)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["series_key", "start_time", "time"])
            .returning(ClaudeMetric.id)
        )
        inserted += len(result.all())
    return inserted


async def insert_events(db: AsyncSession, records: list[EventRecord]) -> int:
    """Insert the events; one already stored (same series and time) is skipped. Returns how many
    were new."""
    await db.execute(UNCAPPED_DECOMPRESSION)
    inserted = 0
    for start in range(0, len(records), BATCH):
        rows = [r.model_dump() for r in records[start : start + BATCH]]
        result = await db.execute(
            insert(ClaudeEvent)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["series_key", "time"])
            .returning(ClaudeEvent.id)
        )
        inserted += len(result.all())
    return inserted


# ── Copying a window from one store to another (`make dev-sync`) ─────────────────────────────────
# The rows travel as PostgreSQL's binary COPY stream of every column but `id` (each store numbers
# its own rows): the export writes the rows of `[start, stop)`, read where the server refuses any
# write, and the import copies the stream into a temporary table, then inserts it with the
# intake's conflict rule (a point or event the store already holds is skipped, compressed chunks
# included), so a run stores nothing twice and a re-run finishes what an earlier one left.
SyncTable = Literal["claude_metric", "claude_event"]
SYNC_TABLES: tuple[SyncTable, ...] = ("claude_metric", "claude_event")

_SYNC_TABLE_MAP: dict[SyncTable, Table] = {
    name: Base.metadata.tables[name] for name in SYNC_TABLES
}

# The rollup the events feed; refreshed over the copied days so they show at once.
EVENT_ROLLUP = "claude_event_daily"


def sync_columns(name: SyncTable) -> list[Column[object]]:
    """Every column of a telemetry table but `id`, in the table's order: the stream's columns."""
    return [c for c in _SYNC_TABLE_MAP[name].c if c.name != "id"]


async def _driver(db: AsyncSession) -> Connection:
    """The session's own asyncpg connection, inside its transaction."""
    raw = await (await db.connection()).get_raw_connection()
    driver = raw.driver_connection
    if not isinstance(driver, Connection):
        raise TypeError(f"the store's driver is {type(driver).__name__}, not asyncpg")
    return driver


@asynccontextmanager
async def read_only(db: AsyncSession) -> AsyncIterator[None]:
    """A savepoint the server holds READ ONLY: any write inside it fails. It is rolled back on
    the way out, which also ends the read-only mode, so the session is as it was."""
    nested = await db.begin_nested()
    try:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        yield
    finally:
        await nested.rollback()


def export_query(
    name: SyncTable, start: datetime, stop: datetime, dialect: Dialect
) -> str:
    """The SELECT of the table's rows of `[start, stop)`, its instants written in (in the store's
    `dialect`): what prod's psql runs inside `COPY (…) TO STDOUT (FORMAT binary)`."""
    table = _SYNC_TABLE_MAP[name]
    query = select(*sync_columns(name)).where(
        table.c.time >= start, table.c.time < stop
    )
    return str(query.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))


def export_statement(
    name: SyncTable, start: datetime, stop: datetime, dialect: Dialect
) -> str:
    """The COPY statement that writes `export_query`'s rows as a binary COPY stream."""
    return (
        f"COPY ({export_query(name, start, stop, dialect)}) TO STDOUT (FORMAT binary);"
    )


async def export_rows(
    db: AsyncSession, name: SyncTable, start: datetime, stop: datetime, out: BinaryIO
) -> None:
    """Write `export_query`'s rows to `out` as the stream `export_statement` writes (asyncpg
    wraps the query in the same COPY), read where the server refuses any write."""
    async with read_only(db):
        await (await _driver(db)).copy_from_query(
            export_query(name, start, stop, db.get_bind().dialect),
            output=out,
            format="binary",
        )


async def import_rows(
    db: AsyncSession, name: SyncTable, source: BinaryIO
) -> tuple[int, int]:
    """Store the rows of a binary COPY stream `export_rows` wrote; one the table already holds is
    skipped. Returns (rows read, rows stored)."""
    names = [c.name for c in sync_columns(name)]
    stage = Table(
        f"dev_sync_{name}",
        MetaData(),
        *(Column(c.name, c.type) for c in sync_columns(name)),
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )
    await (await db.connection()).run_sync(stage.create)
    await (await _driver(db)).copy_to_table(
        stage.name, source=source, columns=names, format="binary"
    )
    read = (await db.execute(select(func.count()).select_from(stage))).scalar_one()
    await db.execute(UNCAPPED_DECOMPRESSION)
    result = await (await db.connection()).execute(
        insert(_SYNC_TABLE_MAP[name])
        .from_select(names, select(*(stage.c[n] for n in names)))
        .on_conflict_do_nothing()
    )
    # Gone now, so a second import in the same transaction stages afresh.
    await (await db.connection()).run_sync(stage.drop)
    return int(read), int(result.rowcount)


async def refresh_event_rollup(
    conn: AsyncConnection, start: datetime, stop: datetime
) -> None:
    """Refresh the events' daily rollup over `[start, stop)`, on a connection in autocommit (a
    refresh cannot run in a transaction). `start` must be inside the raw events' 30 days: a
    refresh over dropped raw rows erases the rollup's rows for them."""
    await conn.execute(
        # Typed: the procedure takes "any" for its window, so the server cannot type it itself.
        text(
            "CALL refresh_continuous_aggregate(CAST(:view AS regclass),"
            " CAST(:start AS timestamptz), CAST(:stop AS timestamptz))"
        ),
        {"view": EVENT_ROLLUP, "start": start, "stop": stop},
    )
