"""The store's health, for the admin's Database page."""

from datetime import date, datetime, timedelta

from pydantic import BaseModel

from app.models.enum_model import JobRunStatus, StoreJob


class TableHealth(BaseModel):
    """One hypertable (or the rollup): its size, rows, chunks and compression, its first chunk's
    start and its newest point (None for the rollup, or when it has none in the last day)."""

    name: str
    size_bytes: int
    rows: int
    chunks: int
    compressed_chunks: int
    before_bytes: int | None
    after_bytes: int | None
    first_chunk: datetime | None
    newest: datetime | None


class JobHealth(BaseModel):
    """One TimescaleDB job: its kind (compression, retention, refresh), its table, how often it
    runs, and its runs."""

    kind: StoreJob
    table: str
    every: timedelta | None
    last_status: JobRunStatus | None
    last_success: datetime | None
    next_start: datetime | None
    failures: int


class DayRows(BaseModel):
    """What one display-zone day added: metric points and events, and their share of each
    hypertable's bytes on disk (its chunks' sizes shared by rows)."""

    day: date
    metrics: int
    events: int
    metric_bytes: int
    event_bytes: int


class DatabaseHealth(BaseModel):
    """The whole page. `rollup_missing`: the events' daily rollup is not in the database, so it is
    in neither `tables` nor any figure read from it."""

    rollup_missing: bool
    size_bytes: int
    connections: int
    max_connections: int
    revision: str | None
    tables: list[TableHealth]
    jobs: list[JobHealth]
    days: list[DayRows]
