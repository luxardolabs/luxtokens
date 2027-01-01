"""Usage compressed a day after its chunk ends, events by the day (migration 021), attacked: the upgrade
over an open week, the jobs run as TimescaleDB runs them, a downgrade and up again, the growth figures
of an evening, and a read the store cuts to end a deadlock."""

import json
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.database_crud import ChunkBytes
from app.services.core.database_core_service import DatabaseCoreService, spread_bytes
from app.services.core.usage_store_core_service import (
    Params,
    StoreRead,
    StoreUnavailableError,
    UsageStoreCoreService,
)
from tests.store_rows import event, insert
from tests.test_adversarial_bump_393 import Chain

CHI = ZoneInfo("America/Chicago")
BEFORE = "020_event_daily_zone"

# Each statement committed on its own; the last one's rows, as text.
SQL_CHILD = r"""
import asyncio, json, os, sys
import asyncpg

async def main(statements):
    c = await asyncpg.connect(os.environ["DATABASE__URL"].replace("+asyncpg", ""))
    await c.execute("SET timezone = 'UTC'")
    rows = []
    for s in statements:
        rows = await c.fetch(s)
    await c.close()
    return [[None if v is None else str(v) for v in r] for r in rows]

print(json.dumps(asyncio.run(main(json.loads(sys.argv[1])))))
"""

EVENTS = (
    "INSERT INTO claude_event (time, name, attributes, series_key)"
    " SELECT t, 'api_request', '{{}}', 'k' || t FROM generate_series({0}, {1},"
    " interval '1 hour') t ON CONFLICT DO NOTHING"
)
METRICS = (
    "INSERT INTO claude_metric (time, name, value, attributes, series_key)"
    " SELECT t, 'claude_code.cost.usage', 1, '{{}}', 'k' || t FROM generate_series({0}, {1},"
    " interval '1 hour') t ON CONFLICT DO NOTHING"
)
NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)


def _at(days: float) -> str:
    return f"'{(NOW - timedelta(days=days)).isoformat()}'::timestamptz"


class Store:
    def __init__(self, chain: Chain) -> None:
        self.chain = chain

    def sql(self, *statements: str) -> list[list[str]]:
        rows: list[list[str]] = self.chain.store(json.dumps(statements))
        return rows

    def fill(self, first: float, last: float) -> None:
        """Hourly points and events, sent twice: the second is a retried export."""
        for template in (EVENTS, METRICS):
            one = template.format(_at(first), _at(last))
            self.sql(one, one)

    def job(self, proc: str, table: str) -> None:
        ((job,),) = self.sql(
            "SELECT job_id FROM timescaledb_information.jobs"
            f" WHERE proc_name = '{proc}' AND hypertable_name IN ('{table}',"
            " (SELECT materialization_hypertable_name FROM"
            f" timescaledb_information.continuous_aggregates WHERE view_name = '{table}'))"
        )
        self.sql(f"CALL run_job({job})")

    def pause_jobs(self) -> None:
        """TimescaleDB's scheduler runs no policy by itself: each runs only where `job` calls it."""
        self.sql(
            "SELECT alter_job(job_id, scheduled => false) FROM timescaledb_information.jobs"
            " WHERE proc_name LIKE 'policy_%' AND hypertable_name IS NOT NULL"
        )

    def held(self, table: str) -> tuple[int, int]:
        ((n, keys),) = self.sql(
            f"SELECT count(*), count(DISTINCT (series_key, time)) FROM {table}"
        )
        return int(n), int(keys)

    def overlaps(self, table: str) -> int:
        ((n,),) = self.sql(
            "SELECT count(*) FROM timescaledb_information.chunks a"
            " JOIN timescaledb_information.chunks b ON a.hypertable_name = b.hypertable_name"
            " AND a.chunk_name < b.chunk_name AND a.range_start < b.range_end"
            f" AND b.range_start < a.range_end WHERE a.hypertable_name = '{table}'"
        )
        return int(n)


@pytest.fixture
def store(real_commits: None, tmp_path: Path) -> Iterator[Store]:
    child = tmp_path / "sql_child.py"
    child.write_text(SQL_CHILD)
    chain = Chain(child)
    held = Store(chain)
    yield held
    try:
        # Empty first: the way down refuses to lose a rolled-up day whose raw events are gone.
        held.sql(
            "TRUNCATE claude_event, claude_metric",
            "CALL refresh_continuous_aggregate('claude_event_daily', NULL, NULL)",
        )
        chain.down("base")
    finally:
        chain.must("upgrade", "head")


def test_an_open_week_upgraded_downgraded_and_up_again_keeps_each_row_once(
    store: Store,
) -> None:
    tables = ("claude_event", "claude_metric")
    store.chain.down(BEFORE)
    store.fill(20, 0)
    for table in tables:
        store.job("policy_compression", table)
    hours = 20 * 24 + 1
    assert [store.held(t) for t in tables] == [(hours, hours)] * 2
    steps = (("upgrade", "head"), ("downgrade", BEFORE), ("upgrade", "head"))
    for n, step in enumerate(steps, 1):
        if step[0] == "downgrade":
            store.chain.down(step[1])
        else:
            store.chain.must(*step)
        # Before every stored chunk, over all of them again, and up to a day ahead.
        store.fill(20 + 2 * n, -0.9)
        for table in tables:
            store.job("policy_compression", table)
        store.fill(20 + 2 * n, -0.9)
        hours = (20 + 2 * n) * 24 + 1 + 21
        for table in tables:
            assert store.held(table) == (hours, hours), (step, table)
            assert store.overlaps(table) == 0, (step, table)
            store.job("policy_compression", table)
            assert store.held(table) == (hours, hours), (step, table)


def test_the_jobs_keep_thirty_days_raw_and_every_rolled_up_day(store: Store) -> None:
    # The scheduler's own retention run between the fill and the refresh would drop days not rolled up yet.
    store.pause_jobs()
    store.fill(36, 0)
    store.sql("CALL refresh_continuous_aggregate('claude_event_daily', NULL, NULL)")
    rolled = "SELECT day, sum(n) FROM claude_event_daily WHERE day < now() - interval '1 day' GROUP BY 1 ORDER BY 1"
    before = store.sql(rolled)
    assert len(before) >= 35
    store.job("policy_compression", "claude_event")
    store.job("policy_retention", "claude_event")
    # A retried export of every hour still held, so the refresh has each day to do again.
    store.fill(29, 0)
    store.job("policy_refresh_continuous_aggregate", "claude_event_daily")
    assert store.sql(rolled) == before
    ((oldest,),) = store.sql("SELECT min(time) FROM claude_event")
    age = datetime.now(UTC) - datetime.fromisoformat(oldest)
    assert timedelta(days=30) - timedelta(hours=1) <= age <= timedelta(days=31)


# ── the growth figures ───────────────────────────────────────────────────────────────────────────


def _start(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=CHI)


@pytest.mark.parametrize("hour", [12, 21])
async def test_todays_growth_has_the_bytes_of_every_chunk_of_today(
    db: AsyncSession, hour: int
) -> None:
    """At 18:00 in Chicago the next UTC day's chunk begins: what it holds was added today."""
    day = (datetime.now(CHI) - timedelta(days=3)).date()
    now = datetime(day.year, day.month, day.day, hour, 30, tzinfo=CHI)
    await insert(
        db,
        *(event("api_request", now - timedelta(minutes=10 * i)) for i in range(1, 49)),
    )
    health = await DatabaseCoreService(db).health(now)
    total = await db.scalar(
        text("SELECT sum(total_bytes) FROM chunks_detailed_size('claude_event')")
    )
    today = next(d for d in health.days if d.day == day)
    assert today.events == 48
    assert today.event_bytes == int(total or 0)


@pytest.mark.parametrize(
    ("zone", "until"),
    [
        (
            "Europe/London",
            datetime(2026, 10, 28, 12, tzinfo=UTC),
        ),  # its 25-hour day, the 25th
        (
            "Europe/London",
            datetime(2026, 3, 31, 12, tzinfo=UTC),
        ),  # its 23-hour day, the 29th
        ("Asia/Tokyo", datetime(2026, 12, 9, 14, tzinfo=UTC)),
        ("America/Chicago", datetime(2026, 12, 10, 5, tzinfo=UTC)),
        ("UTC", datetime(2026, 12, 9, 23, tzinfo=UTC)),
    ],
)
def test_each_day_has_the_bytes_of_its_own_rows_in_every_zone(
    zone: str, until: datetime
) -> None:
    """A row an hour, a byte a row, a chunk per UTC day: a day's bytes are its rows."""
    tz = ZoneInfo(zone)

    def start(d: date) -> datetime:
        return datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(UTC)

    first = start(until.astimezone(tz).date() - timedelta(days=5))
    hours = [
        first + timedelta(hours=n)
        for n in range(int((until - first) / timedelta(hours=1)))
    ]
    rows, held = (
        Counter(h.astimezone(tz).date() for h in hours),
        Counter(h.date() for h in hours),
    )
    chunks = [
        ChunkBytes(at, at + timedelta(days=1), n * 1000)
        for d, n in sorted(held.items())
        for at in [datetime(d.year, d.month, d.day, tzinfo=UTC)]
    ]

    added = spread_bytes(chunks, rows, start, until)
    for day in rows:
        assert abs(added[day] - rows[day] * 1000) <= 1000, (day, added[day], rows[day])
    assert abs(sum(added.values()) - len(hours) * 1000) <= len(rows)


def test_no_chunk_with_rows_in_it_is_left_out_of_the_growth() -> None:
    d1, d2 = date(2026, 12, 1), date(2026, 12, 2)
    utc = [datetime(2026, 12, n, tzinfo=UTC) for n in (1, 2, 3, 4)]
    chunks = [ChunkBytes(a, b, 100) for a, b in zip(utc, utc[1:], strict=False)]
    assert sum(spread_bytes(chunks, {d1: 5, d2: 5}, _start, utc[3]).values()) == 300


# ── a read the store cuts ─────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("code", ["57014", "40P01"])
async def test_a_read_the_store_cut_is_an_outage_not_a_defect(
    real_commits: None, code: str
) -> None:
    async def cut(db: AsyncSession, _: Params) -> list[Any]:
        await db.execute(text(f"DO $$ BEGIN RAISE SQLSTATE '{code}'; END $$"))
        return []

    with pytest.raises(StoreUnavailableError):
        await UsageStoreCoreService().query(StoreRead("cut", cut))
