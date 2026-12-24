"""The admin's Database page (luxswirl's database-health page, for this store): the store's size
and connections, each hypertable's and the rollup's size, rows and compression, the TimescaleDB
jobs, and the rows each recent day added; read only, every hypertable read bounded by time."""

import re
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import database_crud
from app.models.enum_model import StoreJob
from app.services.core.database_core_service import GROWTH_DAYS, DatabaseCoreService
from app.services.views.database_view_service import every, size
from tests.store_rows import cost, event, insert, job_ran

NOW = datetime.now(UTC).replace(microsecond=0)


async def test_the_totals_name_the_store_s_size_connections_and_schema(
    db: AsyncSession,
) -> None:
    head = (
        await db.execute(text("SELECT version_num FROM alembic_version"))
    ).scalar_one()
    totals = await database_crud.totals(db)
    assert totals.size_bytes > 0
    assert 1 <= totals.connections <= totals.max_connections
    assert totals.revision == head


async def test_a_compressed_chunk_counts_with_its_bytes_before_and_after(
    db: AsyncSession,
) -> None:
    await insert(
        db, *(cost(NOW - timedelta(days=30, minutes=i), 1.0) for i in range(50))
    )
    before = await database_crud.table_figures(db, "claude_metric")
    assert before.compressed_chunks == 0 and before.before_bytes is None
    await db.execute(
        text(
            "SELECT compress_chunk(c, if_not_compressed => true) FROM show_chunks("
            "'claude_metric', older_than => now() - interval '7 days') c"
        )
    )
    after = await database_crud.table_figures(db, "claude_metric")
    assert after.chunks >= 1 and after.compressed_chunks >= 1
    assert after.before_bytes and after.after_bytes
    assert after.first_chunk is not None and after.first_chunk <= NOW - timedelta(
        days=30
    )


async def test_the_rollup_is_read_through_its_materialized_hypertable(
    db: AsyncSession,
) -> None:
    rollup = await database_crud.table_figures(db, "claude_event_daily")
    assert rollup.name == "claude_event_daily" and rollup.size_bytes >= 0


async def test_the_jobs_are_the_store_s_policies(db: AsyncSession) -> None:
    found = {(j.kind, j.table) for j in await database_crud.jobs(db)}
    assert {
        (StoreJob.COMPRESSION, "claude_metric"),
        (StoreJob.COMPRESSION, "claude_event"),
        (StoreJob.RETENTION, "claude_event"),
        (StoreJob.REFRESH, "claude_event_daily"),
    } <= found


async def test_the_health_counts_each_day_s_rows_and_each_table_s_newest(
    db: AsyncSession,
) -> None:
    await insert(
        db,
        cost(NOW - timedelta(hours=1), 1.0),
        cost(NOW - timedelta(hours=2), 1.0),
        event("api_request", NOW - timedelta(hours=1), {"model": "x"}),
        # Older than the newest's lookback (a day): not anyone's newest, but its day counts
        # when it falls inside the growth days.
        cost(NOW - timedelta(days=3), 1.0),
    )
    health = await DatabaseCoreService(db).health(NOW)
    assert len(health.days) == GROWTH_DAYS
    assert sum(d.metrics for d in health.days) == 3
    assert sum(d.events for d in health.days) == 1
    by_name = {t.name: t for t in health.tables}
    assert by_name["claude_metric"].newest == NOW - timedelta(hours=1)
    assert by_name["claude_event"].newest == NOW - timedelta(hours=1)
    assert by_name["claude_event_daily"].newest is None


def test_sizes_and_schedules_read_in_their_largest_unit() -> None:
    assert [size(0), size(1536), size(3_650_722_201), size(None)] == [
        "0 B",
        "1.5 KB",
        "3.4 GB",
        "–",
    ]
    assert [
        every(timedelta(days=1)),
        every(timedelta(hours=12)),
        every(timedelta(minutes=30)),
        every(timedelta(seconds=90)),
        every(None),
    ] == ["1 d", "12 h", "30 min", "90 s", "–"]


async def test_the_page_shows_the_tables_jobs_and_growth(
    db: AsyncSession, admin_client: httpx.AsyncClient
) -> None:
    await insert(db, cost(NOW - timedelta(hours=1), 1.0))
    await job_ran(
        db, next_start="2026-12-23 06:00+00", last_success="2026-12-22 06:00+00"
    )
    r = await admin_client.get("/admin/database")
    assert r.status_code == 200
    html = r.text
    for name in ("claude_metric", "claude_event", "claude_event_daily"):
        assert name in html
    assert "compression" in html and "retention" in html and "rollup refresh" in html
    assert "Bytes on disk each day added, last 14 days" in html
    # A job's next run is its local day and time, never "in the future".
    assert "in the future" not in html
    assert re.search(r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun) [0-9]{1,2}:[0-9]{2} (AM|PM)", html)
    # The admin's tab is marked.
    assert 'href="/admin/database"' in html and ">Database<" in html


async def test_a_job_whose_first_run_has_not_finished_shows_no_date(
    db: AsyncSession, admin_client: httpx.AsyncClient
) -> None:
    """TimescaleDB stores -infinity for both times until then, which is no date to draw."""
    await job_ran(db, next_start="-infinity", last_success="-infinity")
    [job] = [
        j
        for j in await database_crud.jobs(db)
        if (j.kind, j.table) == (StoreJob.COMPRESSION, "claude_metric")
    ]
    assert job.next_start is None and job.last_success is None
    assert (await admin_client.get("/admin/database")).status_code == 200


async def test_the_page_needs_a_sign_in(db: AsyncSession) -> None:
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", follow_redirects=False
    ) as client:
        r = await client.get("/admin/database")
    assert r.status_code in (302, 303, 307) and "/login" in r.headers["location"]
