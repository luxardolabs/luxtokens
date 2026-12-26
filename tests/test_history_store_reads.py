"""The history read from the store: day sums per Chicago day and combination of tags, the hour
grid under the filters, and the summaries made of them, from rows inserted in the test's
database."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import Coverage, HistoryDimension
from app.schemas.history_schema import Measures, Period
from app.schemas.usage_schema import NONE_LABEL
from app.services.core import history_core_service as h
from tests.store_rows import COMMITS, LINES, SESSIONS, TOKENS, cost, insert, metric

# 14:00 in Chicago (CST) on Thursday 2026-12-03.
NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)
TODAY = date(2026, 12, 3)
REPO = HistoryDimension.REPO
HOST = HistoryDimension.HOST
OPUS = "claude-opus-5-5"
NONE = NONE_LABEL


def _noon(day: date) -> datetime:
    """Noon in Chicago (CST) on `day`."""
    return datetime(day.year, day.month, day.day, 18, tzinfo=UTC)


def _tags(repo: str = NONE, model: str = NONE, source: str = NONE) -> tuple[str, ...]:
    """A fact's tags in HistoryDimension's order (repo, host, model, skill, mcp, effort,
    source)."""
    return (repo, NONE, model, NONE, NONE, NONE, source, NONE)


async def test_the_reads_fold_into_one_fact_per_day_and_tags(db: AsyncSession) -> None:
    d = date(2026, 12, 1)
    at = _noon(d)
    await insert(
        db,
        cost(at, 1.5, repo="luxpm", model=OPUS),
        cost(at + timedelta(hours=1), 0.5, repo="luxpm", model=OPUS),
        metric(TOKENS, at, 10, kind="input", repo="luxpm", model=OPUS),
        metric(TOKENS, at, 20, kind="output", repo="luxpm", model=OPUS),
        metric(TOKENS, at, 300, kind="cacheRead", repo="luxpm", model=OPUS),
        metric(TOKENS, at, 40, kind="cacheCreation", repo="luxpm", model=OPUS),
        metric(TOKENS, at, 9999, kind="someNewType", repo="luxpm", model=OPUS),
        metric(LINES, at, 7, kind="added", repo="luxpm", model=OPUS),
        metric(LINES, at, 2, kind="removed", repo="luxpm", model=OPUS),
        metric(LINES, at, 5, kind="renamed", repo="luxpm", model=OPUS),
        metric(COMMITS, at, 3, repo="luxpm"),
        metric(SESSIONS, at, 1, repo="luxpm"),
        # Another metric: never in the history.
        metric("claude_code.active_time.total", at, 60, repo="luxpm"),
    )
    period = Period(first=d, last=d)
    facts = await h.HistoryCoreService().facts(period, NOW)
    by_tags = {f.tags: f.measures for f in facts.days[d]}
    assert by_tags == {
        _tags("luxpm", OPUS): Measures(
            usd=2.0,
            input_tokens=10,
            output_tokens=20,
            cache_read_tokens=300,
            cache_write_tokens=40,
            other_tokens=9999,
            lines_added=12,  # a type that is not "removed" is added, as on Today
            lines_removed=2,
        ),
        # Commits and sessions carry no model tag: a fact of their own.
        _tags("luxpm"): Measures(commits=3, sessions=1),
    }


async def test_missing_and_empty_tags_are_none_and_attribute_tags_are_read(
    db: AsyncSession,
) -> None:
    d = date(2026, 12, 1)
    await insert(
        db,
        cost(_noon(d), 1.0),
        cost(_noon(d), 2.0, repo="", model=""),  # empty: the same fact as missing
        cost(_noon(d), 4.0, repo="luxpm", query_source="repl_main_thread"),
        cost(_noon(d), 8.0, **{"skill.name": "commit", "effort": "high"}),
    )
    period = Period(first=d, last=d)
    facts = await h.HistoryCoreService().facts(period, NOW)
    by_tags = {f.tags: f.measures.usd for f in facts.days[d]}
    assert by_tags == {
        _tags(): 3.0,
        _tags("luxpm", source="repl_main_thread"): 4.0,
        (NONE, NONE, NONE, "commit", NONE, "high", NONE, NONE): 8.0,
    }


async def test_a_day_is_chicago_midnight_to_midnight_across_dst(
    db: AsyncSession,
) -> None:
    # DST begins 2027-03-14 at 02:00 CST: that day starts at 06:00Z and ends at 05:00Z.
    await insert(
        db,
        cost(datetime(2027, 3, 14, 5, 59, 59, tzinfo=UTC), 1.0),  # 03-13 23:59:59 CST
        cost(datetime(2027, 3, 14, 6, tzinfo=UTC), 2.0),  # 03-14 00:00 CST
        cost(datetime(2027, 3, 15, 4, 59, 59, tzinfo=UTC), 4.0),  # 03-14 23:59:59 CDT
        cost(datetime(2027, 3, 15, 5, tzinfo=UTC), 8.0),  # 03-15 00:00 CDT
    )
    period = Period(first=date(2027, 3, 13), last=date(2027, 3, 15))
    facts = await h.HistoryCoreService().facts(
        period, datetime(2027, 3, 20, tzinfo=UTC)
    )
    assert [p.measures.usd for p in h.daily(facts, period, {})] == [1.0, 6.0, 8.0]


async def test_the_first_day_starts_at_the_data_floor(db: AsyncSession) -> None:
    await insert(
        db,
        cost(h.DATA_FLOOR - timedelta(seconds=1), 100.0),  # test data: never read
        cost(h.DATA_FLOOR, 1.0),
        cost(h.day_start(date(2026, 11, 21)) - timedelta(microseconds=1), 2.0),
        cost(h.day_start(date(2026, 11, 21)), 4.0),
    )
    period = Period(first=date(2026, 11, 20), last=date(2026, 11, 21))
    facts = await h.HistoryCoreService().facts(period, NOW)
    assert [p.measures.usd for p in h.daily(facts, period, {})] == [3.0, 4.0]


async def test_a_nan_point_makes_its_day_unknown(db: AsyncSession) -> None:
    d = date(2026, 12, 1)
    await insert(
        db,
        cost(_noon(d), float("nan"), repo="a"),
        cost(_noon(d), 1.0, repo="a"),
        cost(_noon(d), 2.0, repo="b"),
    )
    period = Period(first=d, last=d)
    facts = await h.HistoryCoreService().facts(period, NOW)
    by_repo = {f.tags[0]: f.measures.usd for f in facts.days[d]}
    assert by_repo == {"a": None, "b": 2.0}
    assert h.totals(facts, period, {}).usd is None


async def test_summary_compares_with_the_previous_period(db: AsyncSession) -> None:
    await insert(
        db,
        cost(
            _noon(date(2026, 11, 2)), 99.0, repo="a"
        ),  # before the first day: never read
        cost(_noon(date(2026, 11, 26)), 4.0, repo="a"),
        cost(_noon(date(2026, 12, 1)), 6.0, repo="a"),
        cost(_noon(date(2026, 12, 2)), 2.0, repo="b"),
    )
    svc = h.HistoryCoreService()
    week = await svc.summary(
        Period(first=date(2026, 11, 30), last=date(2026, 12, 6)), {}, NOW
    )
    assert week.totals.usd == 8.0 and week.coverage is Coverage.FULL
    assert (week.previous.first, week.previous.last) == (
        date(2026, 11, 23),
        date(2026, 11, 29),
    )
    assert week.previous_totals is not None and week.previous_totals.usd == 4.0
    only_a = await svc.summary(
        Period(first=date(2026, 11, 30), last=date(2026, 12, 6)), {REPO: ["a"]}, NOW
    )
    assert only_a.totals.usd == 6.0 and only_a.filters == {REPO: ["a"]}
    month = await svc.summary(Period(first=date(2026, 12, 1), last=TODAY), {}, NOW)
    # November 1-3 is before the first day with data: there is nothing to compare with.
    assert month.previous_coverage is Coverage.NONE and month.previous_totals is None
    november = await svc.summary(
        Period(first=date(2026, 11, 1), last=date(2026, 11, 30)), {}, NOW
    )
    assert november.coverage is Coverage.PARTIAL and november.totals.usd == 4.0


# --- the hour grid ----------------------------------------------------------------------------


async def test_hours_land_on_their_chicago_weekday_and_hour(db: AsyncSession) -> None:
    await insert(
        db,
        # 2026-12-01 15:00Z is Tuesday 09:00 in Chicago; 12-02 05:00Z is Tuesday 23:00.
        cost(datetime(2026, 12, 1, 15, 0, tzinfo=UTC), 1.5),
        cost(datetime(2026, 12, 1, 15, 59, 59, tzinfo=UTC), 0.5),
        cost(datetime(2026, 12, 2, 5, 30, tzinfo=UTC), 1.0),
        cost(datetime(2026, 11, 24, 15, 20, tzinfo=UTC), 3.0),
        cost(h.DATA_FLOOR - timedelta(minutes=1), 100.0),  # test data: never read
        metric(TOKENS, datetime(2026, 12, 1, 15, tzinfo=UTC), 9.0, kind="input"),
    )
    svc = h.HistoryCoreService()
    grid = await svc.hourly(Period(first=date(2026, 11, 20), last=TODAY), {}, NOW)
    cells = {(c.weekday, c.hour): c.usd for c in grid.cells}
    assert cells == {(1, 9): 5.0, (1, 23): 1.0}
    assert not grid.clipped


async def test_hours_across_dst_keep_their_local_hour(db: AsyncSession) -> None:
    await insert(
        db,
        cost(datetime(2027, 3, 14, 7, 30, tzinfo=UTC), 1.0),  # Sunday 01:30 CST
        cost(datetime(2027, 3, 14, 8, 30, tzinfo=UTC), 2.0),  # Sunday 03:30 CDT
    )
    grid = await h.HistoryCoreService().hourly(
        Period(first=date(2027, 3, 14), last=date(2027, 3, 14)),
        {},
        datetime(2027, 3, 20, tzinfo=UTC),
    )
    assert {(c.weekday, c.hour): c.usd for c in grid.cells} == {
        (6, 1): 1.0,
        (6, 3): 2.0,
    }


async def test_hours_follow_the_filters_and_none_matches_a_missing_tag(
    db: AsyncSession,
) -> None:
    at = datetime(2026, 12, 1, 15, 10, tzinfo=UTC)  # Tuesday 09:10 CST
    await insert(
        db,
        cost(at, 1.0, repo="luxpm", host="host10"),
        cost(at, 2.0, host="host10"),  # no repo: (none)
        cost(at, 4.0, repo="", host="host10"),  # empty repo: (none)
        cost(at, 8.0, repo="luxwx", host="host10"),
        cost(at, 16.0, repo="luxpm", host="host11"),
        cost(at, 32.0, repo="luxpm", query_source="agent:x", host="host10"),
    )
    period = Period(first=date(2026, 11, 20), last=TODAY)

    async def usd(filters: h.Filters) -> float | None:
        grid = await h.HistoryCoreService().hourly(period, filters, NOW)
        return {(c.weekday, c.hour): c.usd for c in grid.cells}.get((1, 9))

    assert await usd({}) == 63.0
    assert await usd({REPO: ("luxpm", NONE)}) == 55.0
    assert await usd({REPO: ("luxpm",), HOST: ("host10",)}) == 33.0
    assert await usd({REPO: (NONE,)}) == 6.0
    assert await usd({HistoryDimension.SOURCE: ("agent:x",)}) == 32.0
    assert await usd({REPO: ("nothing",)}) is None


@pytest.mark.parametrize("hostile", ["a'b", 'x") or true --', "%", "_"])
async def test_a_filter_value_is_a_value_never_sql(
    db: AsyncSession, hostile: str
) -> None:
    await insert(db, cost(datetime(2026, 12, 1, 15, 10, tzinfo=UTC), 1.0, repo="luxpm"))
    grid = await h.HistoryCoreService().hourly(
        Period(first=date(2026, 11, 20), last=TODAY), {REPO: (hostile,)}, NOW
    )
    assert grid.cells == []
