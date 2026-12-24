"""Cache hit rate and dollars saved, spend by skill / MCP server / effort, and the context
figure turning red at the fleet's 85% warning."""

import asyncio
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from influxdb_client.client.exceptions import InfluxDBError

from app.clients.influx_client import Row
from app.core import cache_prices as prices
from app.models.enum_model import BreakdownDimension
from app.schemas.usage_schema import NONE_LABEL, CacheRow
from app.services.core import usage_core_service as core
from app.services.views.dashboard_view_service import cache_panel, context_hot
from tests.conftest import NOW, FakeReader, answer_once, use_reader


@pytest.mark.parametrize(
    ("model", "saved"),
    [
        ("claude-fable-5-2", 7.80),
        ("claude-opus-5-6", 3.80),
        ("claude-opus-5", 4.50),
        ("claude-sonnet-5-6", 1.90),
        ("claude-sonnet-5", 1.80),
        ("claude-haiku-5-5", 0.09),
    ],
)
def test_a_million_tokens_from_cache_saves_each_current_models_discount(
    model: str, saved: float
) -> None:
    price = prices.CACHE_PRICES[model][0]
    assert prices.cache_saved_usd(price, 1_000_000, 0, 0) == pytest.approx(saved)


def test_every_models_cache_writes_follow_the_published_multipliers() -> None:
    for model, tiers in prices.CACHE_PRICES.items():
        for price in tiers:
            assert price.write_5m == pytest.approx(1.25 * price.input), model
            assert price.write_1h == pytest.approx(2 * price.input), model
            assert 0 < price.read <= 0.1 * price.input + 1e-9, model


CHICAGO = ZoneInfo("America/Chicago")


def test_saved_is_reads_at_the_read_discount_minus_each_write_premium() -> None:
    opus = prices.CACHE_PRICES["claude-opus-5-5"][0]
    # 1M reads save 4.00 - 0.20; 1M 5m writes cost 1.00 extra; 1M 1h writes cost 4.00 extra.
    assert prices.cache_saved_usd(opus, 1_000_000, 0, 0) == pytest.approx(3.80)
    assert prices.cache_saved_usd(opus, 0, 1_000_000, 0) == pytest.approx(-1.00)
    assert prices.cache_saved_usd(opus, 0, 0, 1_000_000) == pytest.approx(-4.00)
    assert prices.cache_saved_usd(opus, 2_000_000, 1_000_000, 500_000) == pytest.approx(
        7.60 - 1.00 - 2.00
    )


async def test_cache_rows_merge_tiers_per_model_and_price_each_tier(
    reader: FakeReader,
) -> None:
    reader.answer(
        core.Q_CACHE,
        answer_once(
            [
                # Haiku: a short and a long tier, priced differently.
                {
                    "model": "claude-haiku-5-5",
                    "tier": "short",
                    "input": 10,
                    "read": 1_000_000,
                    "w5": 0,
                    "w1": 0,
                },
                {
                    "model": "claude-haiku-5-5",
                    "tier": "long",
                    "input": 5,
                    "read": 1_000_000,
                    "w5": 0,
                    "w1": 0,
                },
                {
                    "model": "claude-opus-5-5",
                    "tier": "short",
                    "input": 1,
                    "read": 5_000_000,
                    "w5": 100,
                    "w1": 200,
                },
                # No model, and a model with no known price: rows kept, savings unknown.
                {"tier": "short", "input": 7, "read": 0, "w5": 0, "w1": 0},
                {
                    "model": "claude-future-9",
                    "tier": "short",
                    "input": 1,
                    "read": 3,
                    "w5": 0,
                    "w1": 0,
                },
            ]
        ),
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    assert snap.cache is not None
    by = {c.model: c for c in snap.cache}
    assert [c.model for c in snap.cache][0] == "claude-opus-5-5"  # most read first
    haiku = by["claude-haiku-5-5"]
    assert (haiku.input, haiku.read) == (15, 2_000_000)
    assert haiku.saved_usd == pytest.approx((0.10 - 0.01) + (0.50 - 0.05))
    assert by[NONE_LABEL].saved_usd is None
    assert by["claude-future-9"].saved_usd is None
    # The read is sent the long-prompt threshold and today's slices, from the day's start.
    sent = reader.params_of(core.Q_CACHE)
    assert sent and all(p["long_prompt"] == 100_000 for p in sent)
    assert sent[0]["start"] == core.DATA_FLOOR


def _at(hh: int, mm: int, day: int = 20) -> datetime:
    return datetime(2026, 11, day, hh, mm, tzinfo=UTC)


ROW: Row = {"model": "claude-opus-5-5", "tier": "short", "input": 0, "read": 1}


def test_the_day_is_cut_into_hours_ending_at_now() -> None:
    start = _at(20, 38)
    assert core.day_slices(start, _at(20, 50)) == [(start, _at(20, 50))]
    assert core.day_slices(start, _at(22, 0)) == [
        (start, _at(21, 38)),
        (_at(21, 38), _at(22, 0)),
    ]
    assert core.day_slices(start, _at(22, 38))[-1] == (_at(21, 38), _at(22, 38))
    # A range whose start is its stop holds nothing: no slice at the day's first instant.
    assert core.day_slices(start, start) == []


@pytest.mark.parametrize(
    "local_day",
    [
        datetime(2026, 11, 1, tzinfo=CHICAGO),  # 25 h: DST ends
        datetime(2027, 3, 14, tzinfo=CHICAGO),  # 23 h: DST starts
        datetime(2026, 11, 21, tzinfo=CHICAGO),
    ],
)
def test_the_slices_tile_today_without_gap_or_overlap_across_dst(
    local_day: datetime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "DATA_FLOOR", datetime(2026, 1, 1, tzinfo=UTC))
    start = local_day.astimezone(UTC)
    end = (local_day + timedelta(days=1)).astimezone(UTC)
    now = start + timedelta(seconds=1)
    while now < end:
        assert core.windows_for(now, CHICAGO).today == start
        slices = core.day_slices(start, now)
        assert slices[0][0] == start and slices[-1][1] == now and len(slices) <= 25
        assert all(a[1] == b[0] for a, b in zip(slices, slices[1:], strict=False))
        now += timedelta(minutes=7)


async def _settled(svc: core.UsageCoreService) -> None:
    """Wait for the shared read running in the background (a refresh past the hold is served
    the held figures while it runs)."""
    if svc._day_read is not None:
        await asyncio.wait([svc._day_read[1]])


def _cache_reads(reader: FakeReader) -> int:
    return len(reader.params_of(core.Q_CACHE))


async def test_one_read_serves_every_refresh_for_five_minutes(
    reader: FakeReader,
) -> None:
    reader.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    first, _ = await svc.snapshot(BreakdownDimension.REPO, now=_at(22, 0))
    assert first.cache is not None and first.cache[0].read == 2  # 2 slices, 1 each
    assert _cache_reads(reader) == 2
    await svc.snapshot(BreakdownDimension.MODEL, now=_at(22, 4))  # another breakdown
    assert _cache_reads(reader) == 2
    later, _ = await svc.snapshot(BreakdownDimension.REPO, now=_at(22, 5))
    await _settled(svc)
    assert _cache_reads(reader) == 4  # the whole day again: nothing kept between reads
    assert later.cache is not None and later.cache[0].read == 2


async def test_a_request_that_reaches_influx_late_is_counted_by_the_next_read(
    reader: FakeReader,
) -> None:
    """InfluxDB stamps a request with its producer's time (`_time` == event.timestamp on
    the production InfluxDB), so a late export lands in an hour already read: the next read counts it."""
    arrived = [False]

    def answer(params: Mapping[str, object]) -> list[Row]:
        late = params["start"] == _at(20, 38) and arrived[0]
        return [dict(ROW), {**ROW, "read": 1_000}] if late else [dict(ROW)]

    reader.answer(core.Q_CACHE, answer)
    svc = core.usage_core_service
    await svc.snapshot(BreakdownDimension.REPO, now=_at(23, 0))
    arrived[0] = True  # stamped 21:00, reaches InfluxDB at 23:01
    held, _ = await svc.snapshot(BreakdownDimension.REPO, now=_at(23, 5))
    assert (
        held.cache is not None and held.cache[0].read == 3
    )  # held, while the re-read runs
    await _settled(svc)
    snap, _ = await svc.snapshot(BreakdownDimension.REPO, now=_at(23, 6))
    assert snap.cache is not None and snap.cache[0].read == 3 + 1_000


class SlowReader(FakeReader):
    """Cache queries take a moment, so concurrent refreshes interleave; records the peak number
    of cache queries in flight at once."""

    def __init__(self) -> None:
        super().__init__()
        self.in_flight = 0
        self.peak = 0

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux != core.Q_CACHE:
            return await super().query(flux, params)
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            await asyncio.sleep(0.01)
            return await super().query(flux, params)
        finally:
            self.in_flight -= 1


@pytest.fixture
def slow(monkeypatch: pytest.MonkeyPatch) -> Iterator[SlowReader]:
    fake = SlowReader()
    use_reader(monkeypatch, fake)
    yield fake


LATE = datetime(
    2026, 11, 22, 5, 50, tzinfo=UTC
)  # 23:50 Chicago: 24 hour slices to read


async def test_viewers_refreshing_at_once_share_one_read_four_queries_at_a_time(
    slow: SlowReader,
) -> None:
    slow.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    snaps = await asyncio.gather(
        *(svc.snapshot(by, now=LATE) for by in list(BreakdownDimension) * 2)
    )
    assert _cache_reads(slow) == 24  # each hour once, for 12 refreshes at once
    assert slow.peak <= core.DAY_PARALLEL
    assert all(s.cache is not None and s.cache[0].read == 24 for s, _ in snaps)


async def test_a_closed_page_does_not_cancel_the_shared_read(slow: SlowReader) -> None:
    slow.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    gone = asyncio.create_task(svc.snapshot(BreakdownDimension.REPO, now=LATE))
    await asyncio.sleep(0.005)
    gone.cancel()
    snap, _ = await svc.snapshot(BreakdownDimension.MODEL, now=LATE)
    assert snap.cache is not None and snap.cache[0].read == 24


async def test_a_failed_read_is_held_for_five_minutes_then_retried(
    reader: FakeReader,
) -> None:
    def fail_first_hour(params: Mapping[str, object]) -> list[Row]:
        if params["start"] == _at(20, 38):
            raise InfluxDBError(message="400")  # one dirty row in that hour
        return [dict(ROW)]

    reader.answer(core.Q_CACHE, fail_first_hour)
    svc = core.usage_core_service
    snap, stale = await svc.snapshot(BreakdownDimension.REPO, now=_at(22, 0))
    assert snap.cache is None and stale is False
    reads = _cache_reads(reader)
    await svc.snapshot(BreakdownDimension.REPO, now=_at(22, 3))
    assert _cache_reads(reader) == reads  # not re-read on every 30 s refresh
    reader.answer(core.Q_CACHE, [ROW])
    await svc.snapshot(BreakdownDimension.REPO, now=_at(22, 5))  # starts the retry
    await _settled(svc)
    snap, _ = await svc.snapshot(BreakdownDimension.REPO, now=_at(22, 6))
    assert snap.cache is not None and snap.cache[0].read == 2


async def test_a_new_day_is_read_at_once_not_after_the_hold(reader: FakeReader) -> None:
    reader.answer(core.Q_CACHE, [ROW])
    svc = core.usage_core_service
    await svc.snapshot(BreakdownDimension.REPO, now=_at(5, 58, day=21))  # 23:58 Chicago
    snap, _ = await svc.snapshot(
        BreakdownDimension.REPO, now=_at(6, 1, day=21)
    )  # 00:01
    sent = reader.params_of(core.Q_CACHE)
    assert sent[-1]["start"] == datetime(2026, 11, 21, 6, 0, tzinfo=UTC)
    assert snap.cache is not None and snap.cache[0].read == 1


async def test_a_refresh_at_the_instant_of_midnight_sends_no_empty_range(
    reader: FakeReader,
) -> None:
    day = datetime(2026, 11, 21, 6, 0, tzinfo=UTC)
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=day)
    assert _cache_reads(reader) == 0 and snap.cache == []


def test_cache_panel_hit_rate_counts_every_prompt_token_and_sums_known_savings() -> (
    None
):
    rows = [
        CacheRow(
            model="claude-opus-5-5",
            input=10,
            read=900,
            write_5m=60,
            write_1h=30,
            saved_usd=2.0,
        ),
        CacheRow(
            model="claude-future-9",
            input=100,
            read=0,
            write_5m=0,
            write_1h=0,
            saved_usd=None,
        ),
    ]
    panel = cache_panel(rows)
    assert panel.hit_percent == pytest.approx(
        100 * 900 / 1100
    )  # rounded only on display
    assert panel.saved_usd == 2.0
    assert [(m.model_name, m.hit_percent, m.saved_usd) for m in panel.models] == [
        ("opus-5-5", 90.0, 2.0),
        ("future-9", 0.0, None),
    ]
    none = cache_panel([rows[1].model_copy(update={"model": NONE_LABEL})])
    assert (
        none.models[0].model_name == NONE_LABEL
    )  # a missing model still reads "(none)"
    assert cache_panel([]).hit_percent == 0.0


@pytest.mark.parametrize(
    ("tokens", "hot"),
    # Judged on the figure shown beside it: 849,999 shows as 850.0k, so it is red.
    [
        (None, False),
        (0, False),
        (849_949, False),
        (849_999, True),
        (850_000, True),
        (990_000, True),
    ],
)
def test_context_is_red_at_85_percent_of_the_window(
    tokens: int | None, hot: bool
) -> None:
    assert context_hot(tokens) is hot


@pytest.mark.parametrize(
    ("by", "tag"),
    [
        (BreakdownDimension.SKILL, "skill.name"),
        (BreakdownDimension.MCP, "mcp_server.name"),
        (BreakdownDimension.EFFORT, "effort"),
    ],
)
async def test_today_by_skill_mcp_and_effort_groups_on_their_tag(
    reader: FakeReader, by: BreakdownDimension, tag: str
) -> None:
    reader.answer(
        core.Q_BREAKDOWN, [{tag: "fleet-start", "_value": 3.0}, {"_value": 1.0}]
    )
    snap, _ = await core.usage_core_service.snapshot(by, now=NOW)
    assert [(b.label, b.usd) for b in snap.breakdown] == [
        ("fleet-start", 3.0),
        (NONE_LABEL, 1.0),
    ]
    assert [p["tag"] for p in reader.params_of(core.Q_BREAKDOWN)] == [tag]
