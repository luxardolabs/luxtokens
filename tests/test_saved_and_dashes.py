"""Unknown amounts stay unknown: a model's merged $ saved past MAX_USD, a cache header with an unknown or out-of-range part, the
chart's rate and legend with a dirty bucket; every optional amount None renders through the real
route, and a clean 0 is never –. Each case has a control."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.usage_schema import CacheRow, SparkPoint
from app.services.core import usage_core_service as core
from app.services.views import dashboard_view_service as views
from app.services.views.dashboard_view_service import cache_panel
from app.web.template_filters import compact
from tests.canned_rows import seed
from tests.conftest import FakeReader, answer_once, signed_in_client, snapshot_with


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


def _cache_aside(html: str) -> str:
    block = html.split("<h2>today</h2>", 1)[1]
    return block.split('<span class="aside">', 1)[1].split("</span>", 1)[0]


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


# --- a model's $ saved is bounded after its rows are merged -------------------
# 4e14 cache-read tokens of opus price to $1.52e9 saved. As one row it is unknown (–); split over
# two rows (two prompt tiers, or two hour slices: each slice's rows reach _cache side by side) each
# half is $7.6e8, inside MAX_USD, and the merged $1.52e9 is shown as a figure.


@pytest.mark.parametrize(
    "rows",
    [
        [_opus("short", 400_000_000_000_000)],
        [_opus("short", 200_000_000_000_000), _opus("long", 200_000_000_000_000)],
    ],
    ids=["control-one-row", "same-total-two-rows"],
)
async def test_a_model_saved_past_max_usd_is_unknown_however_its_rows_split(
    reader: FakeReader, rows: list[dict[str, object]]
) -> None:
    (opus,) = await _cache_rows(reader, rows)
    assert opus.read == 400_000_000_000_000
    assert opus.saved_usd is None, opus.saved_usd


@pytest.mark.parametrize(
    ("model_reads", "header_known"),
    [((1_000_000, 450_000), True), ((1_000_000, 900_000_000_000_000), False)],
    ids=["control-both-clean", "opus-saved-unknown"],
)
async def test_cache_header_saved_is_not_a_figure_when_a_priced_model_is_unknown(
    client: httpx.AsyncClient,
    reader: FakeReader,
    model_reads: tuple[int, int],
    header_known: bool,
) -> None:
    """Opus's saved is – (9e14 reads, $3.4e9); the header still shows haiku's alone as today's
    "saved", where every other total with an unknown part is –."""
    seed(reader)
    haiku_read, opus_read = model_reads
    haiku = {
        "model": "claude-haiku-5-5",
        "tier": "short",
        "input": 10,
        "read": haiku_read,
        "w5": 0,
        "w1": 0,
    }
    reader.answer(core.Q_CACHE, answer_once([haiku, _opus("short", opus_read)]))
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    aside = _cache_aside(r.text)
    assert ("– saved" not in aside) is header_known, aside


async def test_cache_header_total_past_max_usd_is_unknown(
    reader: FakeReader,
) -> None:
    """Two priced models each inside MAX_USD whose sum is past it: the header shows –."""
    sonnet = {**_opus("short", 200_000_000_000_000), "model": "claude-sonnet-5-5"}
    rows = await _cache_rows(reader, [_opus("short", 200_000_000_000_000), sonnet])
    assert all(c.saved_usd is not None for c in rows)  # each one inside MAX_USD
    assert cache_panel(rows).saved_usd is None


# --- older display edges in the same files: a share bar and a four-character count ---------------


@pytest.mark.parametrize(
    ("subagent", "widths"),
    [(-4.0, [100.0, 0.0]), (5.0, [66.66666666666667, 33.333333333333336])],
    ids=["negative-subagent", "control-both-positive"],
)
async def test_a_negative_share_never_draws_a_segment_past_its_track(
    client: httpx.AsyncClient, reader: FakeReader, subagent: float, widths: list[float]
) -> None:
    """Main 10 beside a subagent total of -4: every share segment stays within 0-100%."""
    seed(reader)
    reader.answer(
        core.Q_SHARE,
        [
            {"query_source": "main", "_value": 10.0},
            {"query_source": "subagent", "_value": subagent},
        ],
    )
    r = await client.get("/panel", params={"by": "repo"})
    share = r.text.split('<div class="share">', 1)[1].split("</div>", 1)[0]
    drawn = [float(w.split("%", 1)[0]) for w in share.split("--w: ")[1:]]
    assert drawn == widths


def test_compact_reaches_peta_in_four_characters() -> None:
    assert compact(1e15) == "1.0P"  # MAX_COUNT: still four characters
    assert compact(2.5e12) == "2.5T"
    assert compact(55_534_265) == "55.5M"  # control


# --- the "$/h now" rate is – when the last hour's sum is not sane -----------------------


@pytest.mark.parametrize(
    ("bucket", "rate_known"),
    [(1.25, True), (5e9, False)],
    ids=["control-clean-hour", "dirty-hour"],
)
async def test_rate_now_is_not_a_figure_when_the_last_hour_is_unknown(
    client: httpx.AsyncClient, reader: FakeReader, bucket: float, rate_known: bool
) -> None:
    seed(reader)
    # Q_TOTAL runs for today, the week, the month, then the last hour (the "/h now" rate).
    totals = iter([12.5, 12.5, 12.5, bucket])
    reader.answer(core.Q_TOTAL, lambda _p: [{"_value": next(totals)}])
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    rate = r.text.split("last 6h · ", 1)[1].split("/h now", 1)[0]
    assert (rate != "–") is rate_known, rate


# --- clean: every optional amount None renders; a clean 0 / empty window is never – -------------


async def test_every_optional_amount_none_renders_as_a_dash(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    big = 5e18
    reader.answer(core.Q_TOTAL, [{"_value": big}])
    reader.answer(core.Q_SHARE, [{"query_source": "main", "_value": big}])
    reader.answer(core.Q_BREAKDOWN, [{"vcs.repository.name": "x", "_value": big}])
    reader.answer(core.Q_SESSION_COST, [{"session.id": "s1", "_value": big}])
    reader.answer(
        core.Q_TOKENS,
        [
            {"type": t, "_value": big}
            for t in ("input", "output", "cacheRead", "cacheCreation")
        ],
    )
    reader.answer(
        core.Q_ACTIVITY,
        [
            {"_measurement": m, "_value": big}
            for m in (
                "claude_code.lines_of_code.count",
                "claude_code.commit.count",
                "claude_code.session.count",
            )
        ],
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    assert "– commits · – sessions" in r.text
    assert 'style="--w: 0%"' in r.text  # an unknown share draws no bar
    # today, week, month and tokens today: each unknown, each a dash.
    assert r.text.count('stat-value">–<') == 4


async def test_clean_zero_and_empty_windows_are_figures_not_dashes(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    reader.answer(core.Q_TOTAL, [])
    reader.answer(core.Q_TOKENS, [{"type": "input", "_value": 0.0}])
    reader.answer(core.Q_ACTIVITY, [])
    reader.answer(core.Q_SESSION_COST, [{"session.id": "s1", "_value": 0.0}])
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    assert r.text.count('stat-value">$0.00<') == 3
    assert "0 commits · 0 sessions" in r.text
    assert "– in" not in r.text


def test_a_dirty_bucket_makes_its_familys_legend_unknown_not_the_others() -> None:
    at = datetime(2026, 11, 21, 20, 0, tzinfo=UTC)
    chart = views.spend_chart(
        [
            SparkPoint(
                at=at, model="claude-opus-5-5", usd=None
            ),  # a dirty point summed in
            SparkPoint(at=at + timedelta(minutes=5), model="claude-opus-5-5", usd=2.0),
            SparkPoint(at=at, model="claude-haiku-5-5", usd=0.5),
        ]
    )
    assert {layer.label: layer.usd for layer in chart.layers} == {
        "opus": None,
        "haiku": 0.5,
    }
