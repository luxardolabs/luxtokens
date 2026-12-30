"""The Database page's size on disk and growth (docs/DESIGN.md §11, §12): size on disk is the
first figure, and each recent day's share of the bytes on disk is drawn as a chart, read from
each chunk's own size (TimescaleDB's chunks_detailed_size) shared among the days it holds by
their rows.

Bite: share a chunk's bytes evenly instead of by rows, count a chunk's days only inside the shown
window (so a chunk straddling its start gives the shown days all of its bytes), or drop the
headline figure, and the matching test goes red.
"""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import database_crud
from app.crud.database_crud import ChunkBytes
from app.services.core.database_core_service import DatabaseCoreService, spread_bytes
from tests.store_rows import cost, insert

NOW = datetime.now(UTC).replace(microsecond=0)
CHI = ZoneInfo("America/Chicago")


def _start(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=CHI)


def test_a_chunk_s_bytes_are_shared_by_its_days_rows() -> None:
    d1, d2, d3 = date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)
    chunk = ChunkBytes(
        start=_start(d1), end=_start(date(2026, 12, 8)), total_bytes=1000
    )
    added = spread_bytes([chunk], {d1: 1, d2: 3, d3: 0}, _start)
    assert added == {d1: 250, d2: 750, d3: 0}


def test_a_day_counts_in_the_chunk_it_starts_in_and_an_empty_chunk_gives_nothing() -> (
    None
):
    d1, d2 = date(2026, 12, 1), date(2026, 12, 2)
    first = ChunkBytes(start=_start(d1), end=_start(d2), total_bytes=600)
    second = ChunkBytes(
        start=_start(d2), end=_start(date(2026, 12, 9)), total_bytes=400
    )
    empty = ChunkBytes(
        start=_start(date(2026, 12, 9)), end=_start(date(2026, 12, 16)), total_bytes=99
    )
    assert spread_bytes([first, second, empty], {d1: 5, d2: 5}, _start) == {
        d1: 600,
        d2: 400,
    }


async def test_every_chunk_is_read_with_its_range_and_bytes(db: AsyncSession) -> None:
    await insert(
        db, cost(NOW - timedelta(hours=1), 1.0), cost(NOW - timedelta(days=20), 1.0)
    )
    chunks = await database_crud.chunk_bytes(db, "claude_metric")
    assert len(chunks) >= 2
    assert all(c.total_bytes > 0 and c.start < c.end for c in chunks)
    assert [c.start for c in chunks] == sorted(c.start for c in chunks)
    assert any(c.start <= NOW - timedelta(hours=1) < c.end for c in chunks)


async def test_the_shown_days_get_only_their_share_of_a_chunk_that_starts_before_them(
    db: AsyncSession,
) -> None:
    """The chunk holding the window's first day also holds days before it: those days' rows are
    counted too, so the shown day gets only its part of the chunk's bytes.

    A chunk of 7 days, as compressed metric chunks merge into, begins on a Thursday (UTC, from the
    Unix epoch); the table is given that length here. With "now" a Saturday noon, the
    window's first day is the Sunday 13 days before, inside a chunk that began on the Thursday
    before it: 60 rows on that Friday and one on the Sunday share one chunk."""
    base = NOW - timedelta(days=1)
    saturday = (base - timedelta(days=(base.weekday() - 5) % 7)).replace(
        hour=12, minute=0, second=0
    )
    sunday = (saturday - timedelta(days=13)).astimezone(CHI).date()
    sunday_noon = datetime(sunday.year, sunday.month, sunday.day, 12, tzinfo=CHI)
    friday = sunday_noon - timedelta(days=2)
    await db.execute(
        text("SELECT set_chunk_time_interval('claude_metric', INTERVAL '7 days')")
    )
    await insert(
        db,
        *(cost(friday + timedelta(minutes=i), 1.0) for i in range(60)),
        cost(sunday_noon, 1.0),
    )
    chunks = await database_crud.chunk_bytes(db, "claude_metric")
    (chunk,) = [c for c in chunks if c.start <= sunday_noon < c.end]
    assert chunk.start <= friday and chunk.start < _start(sunday)
    health = await DatabaseCoreService(db).health(saturday)
    by_day = {d.day: d.metric_bytes for d in health.days}
    assert by_day[sunday] == round(chunk.total_bytes / 61)


async def test_the_page_leads_with_size_on_disk_and_draws_the_growth(
    db: AsyncSession, admin_client: httpx.AsyncClient
) -> None:
    await insert(
        db, *(cost(NOW - timedelta(hours=1, minutes=i), 1.0) for i in range(20))
    )
    html = (await admin_client.get("/admin/database")).text
    figures = html.index("Size on disk")
    assert figures < html.index("Added, 14 days") < html.index("Per day")
    assert figures < html.index("Growth")
    assert 'class="bar-chart"' in html
    # A day's bytes read in a unit, and the stat header is figures, not a sentence.
    assert " on disk · " not in html
