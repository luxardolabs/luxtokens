"""Trends' tokens view (pages/trends.html with measure=tokens, token_figures_core_service): each
token type and what the cache did against the period before, what caching saved at least per
bar, tokens per dollar, and the tokens per repo, model and host; and the tokens figure on Today."""

import re
from collections.abc import AsyncIterator, Iterator
from datetime import date
from html import unescape

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import HistoryDimension, TrendGroup
from app.schemas.history_schema import Measures, Period
from app.services.core import history_core_service as history
from app.services.core import token_figures_core_service as tokens
from app.services.views import trends_view_service as trends
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client
from tests.test_history_core import HistoryReader, cost
from tests.test_history_core import tokens as token_row
from tests.test_trends import NOW, TODAY

OPUS, HAIKU = "claude-opus-5-5", "claude-haiku-5-5"


def _m(
    usd: float | None = 0.0,
    input_tokens: int | None = 0,
    output_tokens: int | None = 0,
    read: int | None = 0,
    write: int | None = 0,
    sessions: int | None = 0,
) -> Measures:
    return Measures(
        usd=usd,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=read,
        cache_write_tokens=write,
        lines_added=0,
        lines_removed=0,
        commits=0,
        sessions=sessions,
    )


# ---- the figures -------------------------------------------------------------------------------


def test_all_tokens_and_the_cache_hit_rate() -> None:
    m = _m(input_tokens=100, output_tokens=50, read=800, write=100)
    assert tokens.all_tokens(m) == 1050
    # The prompt is input + cache read + cache write: 800 of 1000 came from the cache.
    assert tokens.hit_rate(m) == pytest.approx(80.0)
    assert tokens.hit_rate(_m()) is None  # no prompt sent
    assert tokens.hit_rate(_m(read=None)) is None
    assert tokens.all_tokens(_m(write=None)) is None


def test_tokens_per_dollar_and_output_per_session() -> None:
    m = _m(usd=2.0, input_tokens=1000, output_tokens=600, sessions=3)
    assert tokens.per_dollar(m) == pytest.approx(800.0)
    assert tokens.output_per_session(m) == pytest.approx(200.0)
    assert tokens.per_dollar(_m(usd=0.0, input_tokens=5)) is None
    assert tokens.per_dollar(_m(usd=None, input_tokens=5)) is None
    assert tokens.output_per_session(_m(output_tokens=5, sessions=0)) is None


def test_caching_saved_at_least_prices_each_model_the_way_that_saves_least() -> None:
    # Opus: a read saves 4.00 - 0.20 per million; a write costs at most 8.00 - 4.00 over input.
    assert tokens.saved_at_least({OPUS: _m(read=1_000_000)}) == pytest.approx(3.80)
    assert tokens.saved_at_least({OPUS: _m(write=1_000_000)}) == pytest.approx(-4.00)
    # Haiku has two prompt-size tiers: the smaller discount (0.10 - 0.01) and the larger
    # premium (1.00 - 0.50).
    haiku = tokens.saved_at_least({HAIKU: _m(read=1_000_000, write=1_000_000)})
    assert haiku == pytest.approx(0.09 - 0.50)
    both = tokens.saved_at_least({OPUS: _m(read=1_000_000), HAIKU: _m(read=1_000_000)})
    assert both == pytest.approx(3.80 + 0.09)


def test_a_saving_is_unknown_for_an_unpriced_model_or_an_unknown_count() -> None:
    assert tokens.saved_at_least({"(none)": _m(read=10)}) is None
    assert tokens.saved_at_least({"claude-unknown-9": _m(write=10)}) is None
    # A model that used no cache says nothing about savings.
    assert tokens.saved_at_least({OPUS: _m(read=1_000_000), "(none)": _m()}) == (
        pytest.approx(3.80)
    )
    assert tokens.saved_at_least({OPUS: _m(read=None)}) is None


# ---- figures over the history ------------------------------------------------------------------


@pytest.fixture
def tokened(
    monkeypatch: pytest.MonkeyPatch, reader: FakeReader
) -> Iterator[HistoryReader]:
    """A week of token use: luxpm on opus, luxwx on haiku, on two hosts."""
    fake = HistoryReader()
    monkeypatch.setattr(history, "store", fake)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(trends, "utc_now", lambda: NOW)
    d1, d2 = date(2026, 12, 1), TODAY
    opus = {"repo": "luxpm", "host": "host10.example.net", "model": OPUS}
    haiku = {"repo": "luxwx", "host": "host11.example.net", "model": HAIKU}
    fake.cost = [cost(d1, 4.0, **opus), cost(d2, 1.0, **haiku)]
    fake.tokens = [
        token_row(d1, "input", 1000, **opus),
        token_row(d1, "output", 2000, **opus),
        token_row(d1, "cacheRead", 1_000_000, **opus),
        token_row(d1, "cacheCreation", 0, **opus),
        token_row(d2, "input", 500, **haiku),
        token_row(d2, "cacheRead", 1_000_000, **haiku),
    ]
    yield fake


async def _facts(period: Period) -> history.HistoryFacts:
    return await history.history_core_service.facts(period, NOW)


WEEK = Period(first=date(2026, 11, 27), last=TODAY)


async def test_bars_carry_each_day_s_totals_and_saving(tokened: HistoryReader) -> None:
    facts = await _facts(WEEK)
    bars = tokens.bars(facts, WEEK, {}, TrendGroup.DAY, TODAY)
    by_day = {b.start: b for b in bars}
    assert by_day[date(2026, 12, 1)].saved == pytest.approx(3.80)
    assert by_day[TODAY].saved == pytest.approx(0.09)
    assert by_day[TODAY].partial and not by_day[date(2026, 12, 1)].partial
    assert tokens.all_tokens(by_day[date(2026, 12, 1)].totals) == 1_003_000
    # By week, Dec 1 and Dec 3 are one bar (Mon Nov 30 to Sun Dec 6).
    [week] = [
        b
        for b in tokens.bars(facts, WEEK, {}, TrendGroup.WEEK, TODAY)
        if b.start == date(2026, 11, 30)
    ]
    assert week.saved == pytest.approx(3.89) and week.partial


async def test_a_table_ranks_by_tokens_with_a_line_per_day(
    tokened: HistoryReader,
) -> None:
    facts = await _facts(WEEK)
    rows = tokens.table(facts, WEEK, {}, HistoryDimension.REPO)
    assert [r.value for r in rows] == ["luxpm", "luxwx"]
    luxpm = rows[0]
    assert len(luxpm.daily) == 7  # Nov 27 - Dec 3, a day without tokens as 0
    assert luxpm.daily[4] == 1_003_000 and luxpm.daily[6] == 0
    # The filters narrow it like every Trends figure.
    only = tokens.table(
        facts, WEEK, {HistoryDimension.REPO: ("luxwx",)}, HistoryDimension.REPO
    )
    assert [r.value for r in only] == ["luxwx"]


# ---- the page ----------------------------------------------------------------------------------


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


def _hrefs(html: str) -> list[str]:
    return [unescape(h) for h in re.findall(r'href="([^"]*)"', html)]


async def test_the_tokens_measure_adds_the_tokens_view(
    client: httpx.AsyncClient, tokened: HistoryReader
) -> None:
    r = await client.get("/trends", params={"range": "7d", "measure": "tokens"})
    assert r.status_code == 200
    html = r.text
    for label in (
        ">input<",
        ">output<",
        ">cache read<",
        ">cache write<",
        ">cache hit rate<",
        ">saved by caching, at least<",
        ">tokens per $<",
        ">output per session<",
    ):
        assert label in html, label
    # 2,000,000 of 2,001,500 prompt tokens came from the cache.
    assert ">99.9%<" in html
    # Caching saved at least $3.80 + $0.09.
    assert ">$3.89<" in html
    for title in ("tokens by repo", "tokens by model", "tokens by host"):
        assert title in html
    hrefs = _hrefs(html)
    # A name filters the page to it, keeping the range and the measure.
    assert "/trends?range=7d&measure=tokens&repo=luxwx" in hrefs
    assert "/trends?range=7d&measure=tokens&model=claude-haiku-5-5" in hrefs
    assert "<polyline points=" in html  # each row's line per day


async def test_the_spend_measure_has_no_tokens_view(
    client: httpx.AsyncClient, tokened: HistoryReader
) -> None:
    html = (await client.get("/trends", params={"range": "7d"})).text
    assert "tokens by repo" not in html and "cache hit rate" not in html


async def test_today_shows_today_s_tokens_beside_spend(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    html = (await client.get("/")).text
    # The seed's 5,000,000 cache read and 1,200 output tokens.
    assert re.search(
        r'<span class="stat-label">tokens today</span>\s*<span class="stat-value">5\.0M</span>',
        html,
    )
