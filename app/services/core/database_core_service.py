"""The store's health, read for the admin's Database page: its size and connections, the
hypertables' and the rollup's size, rows and compression, the TimescaleDB jobs, and what each of
the last GROWTH_DAYS display-zone days added, in rows and in bytes on disk."""

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.time_zones import same_days
from app.crud import database_crud
from app.crud.database_crud import ChunkBytes
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric
from app.schemas.database_schema import DatabaseHealth, DayRows, JobHealth, TableHealth

logger = logging.getLogger(__name__)

GROWTH_DAYS = 14
# A table's newest point is looked for this far back (every read of a hypertable is bounded).
NEWEST_LOOKBACK = timedelta(days=1)


def _day_start(day: date, zone: ZoneInfo) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=zone)


def spread_bytes(
    chunks: Sequence[ChunkBytes],
    rows: Mapping[date, int],
    day_start: Callable[[date], datetime],
    now: datetime,
) -> dict[date, int]:
    """Each day's share of the bytes on disk: a chunk's bytes are shared among the days it holds by
    their rows in it, a day's rows taken as even over its hours up to `now`, so a day in two chunks
    has a share of each. A chunk that holds no day with rows gives no day any bytes."""
    added: dict[date, float] = dict.fromkeys(rows, 0.0)
    for chunk in chunks:
        held: dict[date, float] = {}
        for d, n in rows.items():
            start, end = day_start(d), min(day_start(d + timedelta(days=1)), now)
            within = min(end, chunk.end) - max(start, chunk.start)
            if n > 0 and end > start and within > timedelta(0):
                held[d] = n * (within / (end - start))
        total = sum(held.values())
        for d, share in held.items():
            added[d] += chunk.total_bytes * share / total
    return {d: round(share) for d, share in added.items()}


class DatabaseCoreService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def check_rollup_zone(self) -> None:
        """Warn when the events' daily rollup counts another zone's days than DEFAULT_TIMEZONE:
        the setting was changed after the rollup was built."""
        zone = await database_crud.rollup_zone(self.db)
        if zone is None or not same_days(zone, settings.default_timezone):
            logger.warning(
                "Request counts and Insights' tables count days in %s, not in DEFAULT_TIMEZONE"
                " (%s): the zone is fixed when the database is first migrated. Set"
                " DEFAULT_TIMEZONE back to it",
                zone,
                settings.default_timezone,
            )

    async def health(self, now: datetime) -> DatabaseHealth:
        zone = ZoneInfo(settings.default_timezone)
        today = now.astimezone(zone).date()
        first = today - timedelta(days=GROWTH_DAYS - 1)
        start = _day_start(first, zone)
        totals = await database_crud.totals(self.db)
        newest = await database_crud.newest(self.db, now - NEWEST_LOOKBACK, now)
        tables = []
        rollup = await database_crud.has_rollup(self.db)
        names = database_crud.HYPERTABLES
        for name in (*names, database_crud.ROLLUP) if rollup else names:
            f = await database_crud.table_figures(self.db, name)
            tables.append(TableHealth(**f._asdict(), newest=newest.get(name)))
        metric_chunks = await database_crud.chunk_bytes(self.db, "claude_metric")
        event_chunks = await database_crud.chunk_bytes(self.db, "claude_event")
        # Rows are counted over every chunk that holds one of the shown days, from its start,
        # so each chunk's bytes are shared over all of its days, not only the shown ones.
        read_from = min(
            [
                start,
                *(c.start for c in (*metric_chunks, *event_chunks) if c.end > start),
            ]
        )
        metrics = await database_crud.raw_rows_per_day(
            self.db, ClaudeMetric, read_from, now, settings.default_timezone
        )
        events = (
            await database_crud.event_rows_per_day(self.db, read_from, now)
            if rollup
            else await database_crud.raw_rows_per_day(
                self.db, ClaudeEvent, read_from, now, settings.default_timezone
            )
        )

        def by_day(rows: dict[datetime, int]) -> dict[date, int]:
            out: dict[date, int] = {}
            for at, n in rows.items():
                d = at.astimezone(zone).date()
                out[d] = out.get(d, 0) + n
            return out

        metric_days, event_days = by_day(metrics), by_day(events)

        def starts(d: date) -> datetime:
            return _day_start(d, zone)

        metric_bytes = spread_bytes(metric_chunks, metric_days, starts, now)
        event_bytes = spread_bytes(event_chunks, event_days, starts, now)
        days = [
            DayRows(
                day=d,
                metrics=metric_days.get(d, 0),
                events=event_days.get(d, 0),
                metric_bytes=metric_bytes.get(d, 0),
                event_bytes=event_bytes.get(d, 0),
            )
            for d in (today - timedelta(days=i) for i in range(GROWTH_DAYS))
        ]
        return DatabaseHealth(
            size_bytes=totals.size_bytes,
            connections=totals.connections,
            max_connections=totals.max_connections,
            revision=totals.revision,
            tables=tables,
            rollup_missing=not rollup,
            jobs=[JobHealth(**j._asdict()) for j in await database_crud.jobs(self.db)],
            days=days,
        )
