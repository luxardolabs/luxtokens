"""Every total the app adds up itself is bounded, and a dirty count stays unknown: a
session's merged cost, the chart's legend, a model's merged cache counts and its hit rate and
$ saved, a request's context. Each case has a control."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.usage_schema import CacheRow, SparkPoint
from app.services.core import usage_core_service as core
from app.services.views import dashboard_view_service as views
from app.services.views.dashboard_view_service import cache_panel
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader, answer_once, signed_in_client, snapshot_with


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


# --- a session's cost merged across rows is bounded -----------------------------


@pytest.mark.parametrize(
    ("parts", "known"),
    [((600_000_000.0,), True), ((600_000_000.0, 600_000_000.0), False)],
    ids=["control-one-row", "two-rows-past-max-usd"],
)
async def test_a_session_cost_merged_past_max_usd_is_unknown(
    reader: FakeReader, parts: tuple[float, ...], known: bool
) -> None:
    cost = [
        {"session.id": "s1", "vcs.repository.name": f"r{i}", "_value": v}
        for i, v in enumerate(parts)
    ]
    snap = await snapshot_with(
        reader,
        {
            core.Q_SESSION_COST: cost,
            core.Q_SESSION_SEEN: [{"session.id": "s1", "_time": NOW}],
        },
    )
    (s1,) = snap.active
    assert (s1.usd is not None) is known, s1.usd


async def test_a_session_cost_past_max_usd_renders_as_a_dash(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    reader.answer(
        core.Q_SESSION_COST,
        [
            {"session.id": "s1", "_value": 600_000_000.0},
            {
                "session.id": "s1",
                "vcs.repository.name": "luxpm",
                "_value": 600_000_000.0,
            },
        ],
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    assert "$1,200,000,000.00" not in r.text


# --- the chart's legend total is bounded --------------


@pytest.mark.parametrize(
    ("bucket", "known"),
    [(400_000_000.0, True), (900_000_000.0, False)],
    ids=["control-sum-inside", "sum-past-max-usd"],
)
def test_a_chart_legend_past_max_usd_is_unknown(bucket: float, known: bool) -> None:
    at = datetime(2026, 11, 21, 20, 0, tzinfo=UTC)
    chart = views.spend_chart(
        [
            SparkPoint(at=at, model="claude-opus-5-5", usd=bucket),
            SparkPoint(
                at=at + timedelta(minutes=5), model="claude-opus-5-5", usd=bucket
            ),
        ]
    )
    (opus,) = chart.layers
    assert (opus.usd is not None) is known, opus.usd


# --- a cache count past MAX_COUNT is unknown, and so is its $ saved ---
# Each request passes Q_CACHE's per-request bound (<= 1e15); the reduce sums them as int.
# the production InfluxDB: two requests of 6e14 cache-read tokens in one (model, tier, hour) -> read
# 1200000000000000 in the answer. _int() then reads it as 0.


async def _cache_rows(
    reader: FakeReader, rows: list[dict[str, object]]
) -> list[CacheRow]:
    """Today's cache rows as the snapshot reads them when Q_CACHE answers `rows`."""
    snap = await snapshot_with(reader, {core.Q_CACHE: answer_once(rows)})
    assert snap.cache is not None
    return snap.cache


def _opus(tier: str, read: int) -> dict[str, object]:
    return {
        "model": "claude-opus-5-5",
        "tier": tier,
        "input": 30,
        "read": read,
        "w5": 0,
        "w1": 0,
    }


@pytest.mark.parametrize(
    ("long_read", "known"),
    [(900_000_000_000_000, True), (1_200_000_000_000_000, False)],
    ids=["control-row-inside-max-count", "row-past-max-count"],
)
async def test_a_cache_row_past_max_count_is_not_read_as_zero(
    reader: FakeReader, long_read: int, known: bool
) -> None:
    rows = await _cache_rows(reader, [_opus("short", 1_000), _opus("long", long_read)])
    (opus,) = rows
    # Known: the long row's reads are counted. Unknown: they must not vanish into a figure.
    if known:
        assert opus.read == 900_000_000_001_000
    else:
        assert opus.read != 1_000, "1.2e15 reads were dropped and 1,000 shown"
        assert opus.saved_usd is None, opus.saved_usd
        assert cache_panel(rows).saved_usd is None


@pytest.mark.parametrize(
    ("reads", "known"),
    [
        ((400_000_000_000_000,), True),
        ((900_000_000_000_000, 900_000_000_000_000), False),
    ],
    ids=["control-one-row", "merged-past-max-count"],
)
async def test_a_models_merged_read_count_past_max_count_is_unknown(
    reader: FakeReader, reads: tuple[int, ...], known: bool
) -> None:
    rows = [_opus("short" if i == 0 else "long", r) for i, r in enumerate(reads)]
    (opus,) = await _cache_rows(reader, rows)
    # A merged count past MAX_COUNT is not a sane count: unknown (–), never "1800T".
    assert (opus.read is not None) is known, opus.read


async def test_the_cache_section_never_shows_a_figure_missing_a_row(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    reader.answer(
        core.Q_CACHE,
        answer_once([_opus("short", 1_000), _opus("long", 1_200_000_000_000_000)]),
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    block = r.text.split("<h2>today</h2>", 1)[1].split("</section>", 1)[0]
    assert ">1.0k<" not in block, block


# --- a request's context with a dirty part is unknown -------------------


@pytest.mark.parametrize(
    ("read", "known"),
    [(900_000, True), (1e16, False)],
    ids=["control-clean", "dirty-cache-read"],
)
async def test_a_request_context_with_a_dirty_count_is_unknown(
    reader: FakeReader, read: float, known: bool
) -> None:
    attrs = (
        '{"model": "claude-opus-5-5", "input_tokens": 5, "cache_read_tokens": '
        + repr(read)
        + ', "cache_creation_tokens": 0, "output_tokens": 1, "duration_ms": 1}'
    )
    snap = await snapshot_with(
        reader, {core.Q_REQUESTS: [{"_time": NOW, "_value": attrs}]}
    )
    (req,) = snap.requests
    if known:
        assert req.context_tokens == 900_005
        assert views.context_hot(req.context_tokens)
    else:
        assert req.context_tokens != 5, (
            "a 1e16 cache read vanished: context 5 tokens, not red"
        )


@pytest.mark.parametrize(
    ("read", "hit"), [(900, 90.0), (None, None)], ids=["control-known", "read-unknown"]
)
def test_a_hit_rate_with_an_unknown_count_is_unknown(
    read: int | None, hit: float | None
) -> None:
    row = CacheRow(
        model="claude-opus-5-5",
        input=100,
        read=read,
        write_5m=0,
        write_1h=0,
        saved_usd=None,
    )
    panel = cache_panel([row])
    assert (panel.models[0].hit_percent, panel.hit_percent) == (hit, hit)
