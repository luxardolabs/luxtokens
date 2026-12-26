"""The usage history: day facts read from the store, kept per settled day, sliced in memory.

The reads are answered here by a fake with the day rows the store's reads give (their SQL is
tested on the database in test_history_store_reads)."""

from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, timedelta

import pytest

from app.crud.usage_crud import Row
from app.models.enum_model import Coverage, HistoryDimension
from app.schemas.history_schema import HistoryFacts, Measures, Period
from app.schemas.usage_schema import NONE_LABEL
from app.services.core import history_core_service as h
from tests.conftest import FakeReader, store_down

# 14:00 in Chicago (CST) on Thursday 2026-12-03.
NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)
TODAY = date(2026, 12, 3)
REPO = HistoryDimension.REPO
HOST = HistoryDimension.HOST
MODEL = HistoryDimension.MODEL


def _start(day: date) -> datetime:
    """A row's `_time`: its window's start, Chicago midnight in UTC (CST is UTC-6)."""
    return datetime(day.year, day.month, day.day, 6, tzinfo=UTC)


def cost(day: date, usd: object, **tags: str) -> Row:
    return {"_time": _start(day), "_value": usd, **_tags(tags)}


def tokens(day: date, kind: str, n: object, **tags: str) -> Row:
    return {"_time": _start(day), "_value": n, "type": kind, **_tags(tags)}


def activity(
    day: date, measurement: str, n: object, kind: str = "", **tags: str
) -> Row:
    row: Row = {
        "_time": _start(day),
        "_value": n,
        "_measurement": measurement,
        **_tags(tags),
    }
    if kind:
        row["type"] = kind
    return row


def _tags(tags: Mapping[str, str]) -> dict[str, str]:
    names = {
        "repo": "vcs.repository.name",
        "host": "host.name",
        "model": "model",
        "skill": "skill.name",
        "mcp": "mcp_server.name",
        "effort": "effort",
        "source": "query_source",
        "user": "user",
    }
    return {names[k]: v for k, v in tags.items()}


class HistoryReader(FakeReader):
    """Answers the history's queries from fixed rows, per call: cost and activity rows within
    the call's [start, stop), and token rows of the call's `type`."""

    def __init__(self) -> None:
        super().__init__()
        self.cost: list[Row] = []
        self.tokens: list[Row] = []
        self.activity: list[Row] = []
        self.calls: list[Mapping[str, object]] = []
        self.answer(h.Q_DAY_COST, lambda p: self._within(self.cost, p))
        self.answer(h.Q_DAY_ACTIVITY, lambda p: self._within(self.activity, p))
        self.answer(
            h.Q_DAY_TOKENS,
            lambda p: [
                r for r in self._within(self.tokens, p) if r["type"] == p["type"]
            ],
        )

    def _within(self, rows: list[Row], params: Mapping[str, object]) -> list[Row]:
        self.calls.append(params)
        start, stop = params["start"], params["stop"]
        assert isinstance(start, datetime) and isinstance(stop, datetime)
        out = []
        for r in rows:
            at = r["_time"]
            assert isinstance(at, datetime)
            # The window that starts at `at` holds data from max(at, start).
            if at < stop and at + timedelta(days=1) > start:
                out.append(r)
        return out


@pytest.fixture
def history(monkeypatch: pytest.MonkeyPatch) -> Iterator[HistoryReader]:
    fake = HistoryReader()
    monkeypatch.setattr(h, "store", fake)
    yield fake


def _all(days: Mapping[date, list[h.DayFact]]) -> HistoryFacts:
    return HistoryFacts(days=dict(days), read_at=NOW)


def test_rows_of_the_three_reads_fold_into_one_fact_per_day_and_tags() -> None:
    d = date(2026, 12, 1)
    facts = h.fold(
        [
            cost(d, 1.5, repo="luxpm", model="opus"),
            cost(d, 0.5, repo="luxpm", model="opus"),
        ],
        [
            tokens(d, "input", 10, repo="luxpm", model="opus"),
            tokens(d, "output", 20, repo="luxpm", model="opus"),
            tokens(d, "cacheRead", 300, repo="luxpm", model="opus"),
            tokens(d, "cacheCreation", 40, repo="luxpm", model="opus"),
            tokens(d, "someNewType", 9999, repo="luxpm", model="opus"),
        ],
        [
            activity(d, h.LINES, 7, "added", repo="luxpm", model="opus"),
            activity(d, h.LINES, 2, "removed", repo="luxpm", model="opus"),
            activity(d, h.LINES, 5, "renamed", repo="luxpm", model="opus"),
            activity(d, h.COMMITS, 3, repo="luxpm"),
            activity(d, h.SESSIONS, 1, repo="luxpm"),
        ],
    )
    assert list(facts) == [d]
    by_tags = {f.tags: f.measures for f in facts[d]}
    none = NONE_LABEL
    with_model = ("luxpm", none, "opus", none, none, none, none, none)
    no_model = ("luxpm", none, none, none, none, none, none, none)
    assert by_tags[with_model] == Measures(
        usd=2.0,
        input_tokens=10,
        output_tokens=20,
        cache_read_tokens=300,
        cache_write_tokens=40,
        other_tokens=9999,
        lines_added=12,  # a type that is not "removed" is added, as on Today
        lines_removed=2,
    )
    assert by_tags[with_model].tokens == 370 + 9999
    # Commits and sessions carry no model tag: a fact of their own, with every other measure 0.
    assert by_tags[no_model] == Measures(commits=3, sessions=1)


def test_a_row_lands_on_its_chicago_day() -> None:
    # A window that starts at Chicago midnight in CDT (05:00Z) or CST (06:00Z).
    rows = [
        {"_time": datetime(2027, 3, 15, 5, tzinfo=UTC), "_value": 1.0},
        {"_time": datetime(2027, 3, 14, 6, tzinfo=UTC), "_value": 2.0},
    ]
    assert sorted(h.fold(rows, [], [])) == [date(2027, 3, 14), date(2027, 3, 15)]
    assert h.day_start(date(2027, 3, 14)) == datetime(2027, 3, 14, 6, tzinfo=UTC)
    assert h.day_start(date(2027, 3, 15)) == datetime(2027, 3, 15, 5, tzinfo=UTC)


@pytest.mark.parametrize(
    "dirty", [float("nan"), float("inf"), 1e30, -5, "7", True, None]
)
def test_a_dirty_point_makes_its_measure_unknown_and_only_that_one(
    dirty: object,
) -> None:
    d = date(2026, 12, 1)
    facts = h.fold(
        [cost(d, 1.0, repo="a")],
        [tokens(d, "input", dirty, repo="a"), tokens(d, "output", 5, repo="a")],
        [],
    )
    (fact,) = facts[d]
    assert fact.measures.usd == 1.0
    assert fact.measures.output_tokens == 5
    assert fact.measures.input_tokens is None
    assert fact.measures.tokens is None
    # The unknown stays unknown in every total it is part of.
    total = h.add_measures([fact.measures, Measures(input_tokens=3)])
    assert total.input_tokens is None and total.output_tokens == 5


def test_a_negative_spend_is_summed_and_a_total_past_its_bound_is_unknown() -> None:
    assert h.add_measures([Measures(usd=2.0), Measures(usd=-0.5)]).usd == 1.5
    assert h.add_measures([Measures(usd=h.MAX_USD), Measures(usd=1.0)]).usd is None
    assert (
        h.add_measures([Measures(commits=h.MAX_COUNT), Measures(commits=1)]).commits
        is None
    )


async def test_settled_days_are_kept_and_read_again_when_due(
    history: HistoryReader,
) -> None:
    history.cost = [cost(date(2026, 12, 1), 4.0, repo="a"), cost(TODAY, 1.0, repo="a")]
    svc = h.HistoryCoreService()
    period = Period(first=date(2026, 11, 30), last=TODAY)
    facts = await svc.facts(period, NOW)
    assert h.totals(facts, period, {}).usd == 5.0
    assert set(facts.days) == {
        date(2026, 11, 30),
        date(2026, 12, 1),
        date(2026, 12, 2),
        TODAY,
    }
    first_round = len(history.sent)
    assert (
        first_round == 14
    )  # settled 11-30..12-02 in one read, today in another: 7 queries each

    # Within LIVE_TTL: nothing is read again.
    await svc.facts(period, NOW + timedelta(seconds=30))
    assert len(history.sent) == first_round

    # Past LIVE_TTL: only today is read again.
    history.cost = [
        cost(date(2026, 12, 1), 999.0, repo="a"),
        cost(TODAY, 2.0, repo="a"),
    ]
    facts = await svc.facts(period, NOW + h.LIVE_TTL)
    assert len(history.sent) == first_round + 7
    assert all(p["start"] == h.day_start(TODAY) for p in history.calls[-7:])
    assert h.totals(facts, period, {}).usd == 6.0

    # Past RECENT_TTL: a recent settled day is read again, so what came late is in its sum.
    facts = await svc.facts(period, NOW + h.RECENT_TTL)
    assert h.totals(facts, period, {}).usd == 1001.0


async def test_yesterday_is_live_until_it_settles(history: HistoryReader) -> None:
    yesterday = date(2026, 12, 2)
    just_after_midnight = h.day_start(TODAY) + timedelta(minutes=5)
    assert not h.settled(yesterday, just_after_midnight)
    assert h.settled(yesterday, h.day_start(TODAY) + h.SETTLE)
    history.cost = [cost(yesterday, 1.0, repo="a")]
    svc = h.HistoryCoreService()
    period = Period(first=yesterday, last=yesterday)
    await svc.facts(period, just_after_midnight)
    # A point that arrives late for yesterday is still read while yesterday is live.
    history.cost = [cost(yesterday, 1.25, repo="a")]
    facts = await svc.facts(period, just_after_midnight + h.LIVE_TTL)
    assert h.totals(facts, period, {}).usd == 1.25
    facts = await svc.facts(period, h.day_start(TODAY) + h.SETTLE)
    assert h.totals(facts, period, {}).usd == 1.25


async def test_a_day_that_has_just_settled_is_served_when_its_read_fails(
    history: HistoryReader,
) -> None:
    yesterday = date(2026, 12, 2)
    settles = h.day_start(TODAY) + h.SETTLE
    history.cost = [cost(yesterday, 4.0, repo="a")]
    svc = h.HistoryCoreService()
    period = Period(first=yesterday, last=yesterday)
    await svc.facts(period, settles - timedelta(minutes=1))
    history.error = store_down()
    # On every call while the store is down, not on the first alone.
    for later in (timedelta(0), timedelta(minutes=5)):
        facts = await svc.facts(period, settles + later)
        assert facts.stale and h.totals(facts, period, {}).usd == 4.0
    # It is still due: the first read that works brings what came late.
    history.error = None
    history.cost = [cost(yesterday, 4.5, repo="a")]
    facts = await svc.facts(period, settles + timedelta(minutes=6))
    assert not facts.stale and h.totals(facts, period, {}).usd == 4.5


async def test_nothing_is_read_before_the_first_day_or_after_today(
    history: HistoryReader,
) -> None:
    svc = h.HistoryCoreService()
    facts = await svc.facts(
        Period(first=date(2026, 10, 1), last=date(2027, 1, 31)), NOW
    )
    assert min(facts.days) == h.first_day() == date(2026, 11, 20)
    assert max(facts.days) == TODAY
    # The first day starts at DATA_FLOOR, not at its midnight (its earlier rows are test data).
    assert any(p["start"] == h.DATA_FLOOR for p in history.calls), (
        "the first read starts at DATA_FLOOR"
    )
    facts = await svc.facts(
        Period(first=date(2026, 11, 1), last=date(2026, 11, 10)), NOW
    )
    assert facts.days == {}


async def test_a_long_span_is_read_in_chunks(history: HistoryReader) -> None:
    # On 2027-01-10, 11-20..01-09 is 51 settled days: chunks of 14, 14, 14 and 9, then today.
    later = datetime(2027, 1, 10, 20, 0, tzinfo=UTC)
    history.cost = [
        cost(h.first_day() + timedelta(days=n), 1.0, repo="a") for n in range(52)
    ]
    svc = h.HistoryCoreService()
    period = Period(first=h.first_day(), last=date(2027, 1, 10))
    facts = await svc.facts(period, later)
    spans = sorted({(p["start"], p["stop"]) for p in history.calls})
    assert [
        (stop - h.day_start(start.astimezone(UTC).date())).days for start, stop in spans
    ] == [
        14,
        14,
        14,
        9,
        0,  # today, up to now
    ]
    assert spans[0][0] == h.DATA_FLOOR
    assert h.totals(facts, period, {}).usd == 52.0


async def test_each_read_asks_for_chicago_days_and_every_token_type(
    history: HistoryReader,
) -> None:
    svc = h.HistoryCoreService()
    await svc.facts(Period(first=TODAY, last=TODAY), NOW)
    assert history.sent == ["day cost", "day activity", *["day tokens"] * 5]
    assert all(
        (p["zone"], p["start"], p["stop"])
        == (
            "America/Chicago",
            datetime(2026, 12, 3, 6, tzinfo=UTC),
            NOW,
        )
        for p in history.calls
    )
    types = sorted(str(p["type"]) for p in history.calls if "type" in p)
    assert types == [h.OTHER_TYPES, "cacheCreation", "cacheRead", "input", "output"]


async def test_a_failed_live_read_serves_the_last_one_as_stale(
    history: HistoryReader,
) -> None:
    history.cost = [cost(TODAY, 3.0, repo="a")]
    svc = h.HistoryCoreService()
    period = Period(first=TODAY, last=TODAY)
    await svc.facts(period, NOW)
    history.error = store_down()
    facts = await svc.facts(period, NOW + h.LIVE_TTL)
    assert facts.stale and h.totals(facts, period, {}).usd == 3.0
    # With nothing read before, a failure is an error, never empty figures.
    with pytest.raises(h.HistoryUnavailableError):
        await h.HistoryCoreService().facts(period, NOW)
    # A settled day that cannot be read is an error too, and is read again next time.
    with pytest.raises(h.HistoryUnavailableError):
        await svc.facts(Period(first=date(2026, 12, 1), last=date(2026, 12, 1)), NOW)
    history.error = None
    history.cost = [cost(date(2026, 12, 1), 8.0, repo="a")]
    facts = await svc.facts(
        Period(first=date(2026, 12, 1), last=date(2026, 12, 1)), NOW
    )
    assert (
        h.totals(facts, Period(first=date(2026, 12, 1), last=date(2026, 12, 1)), {}).usd
        == 8.0
    )


def _facts() -> HistoryFacts:
    d1, d2 = date(2026, 12, 1), date(2026, 12, 2)
    return _all(
        h.fold(
            [
                cost(d1, 10.0, repo="luxpm", host="host10", model="opus"),
                cost(d1, 1.0, repo="luxpm", host="host11", model="haiku"),
                cost(d2, 5.0, repo="luxwx", host="host10", model="opus"),
                cost(d2, 2.0, host="host11", model="opus"),
            ],
            [tokens(d2, "output", 100, repo="luxwx", host="host10", model="opus")],
            [],
        )
    )


def test_filters_select_every_matching_value_of_every_dimension() -> None:
    facts = _facts()
    period = Period(first=date(2026, 12, 1), last=date(2026, 12, 2))
    assert h.totals(facts, period, {}).usd == 18.0
    assert h.totals(facts, period, {HOST: ["host10"]}).usd == 15.0
    assert (
        h.totals(
            facts, period, {HOST: ["host10"], MODEL: ["opus"], REPO: ["luxwx"]}
        ).usd
        == 5.0
    )
    assert h.totals(facts, period, {REPO: ["luxpm", NONE_LABEL]}).usd == 13.0
    assert (
        h.totals(facts, period, {REPO: []}).usd == 18.0
    )  # an empty filter filters nothing
    assert h.totals(facts, period, {REPO: ["nope"]}) == Measures()
    assert (
        h.totals(facts, Period(first=date(2026, 12, 2), last=date(2026, 12, 2)), {}).usd
        == 7.0
    )


def test_daily_has_every_day_and_splits_by_a_dimension() -> None:
    facts = _facts()
    points = h.daily(
        facts, Period(first=date(2026, 11, 19), last=date(2026, 12, 3)), {}, MODEL
    )
    assert [p.day for p in points][:2] == [date(2026, 11, 19), date(2026, 11, 20)]
    assert len(points) == 15
    assert [p.has_data for p in points[:2]] == [False, True]
    by_day = {p.day: p for p in points}
    assert by_day[date(2026, 12, 1)].split["opus"].usd == 10.0
    assert by_day[date(2026, 12, 1)].split["haiku"].usd == 1.0
    assert by_day[date(2026, 12, 2)].measures.usd == 7.0
    assert (
        by_day[date(2026, 12, 3)].measures == Measures()
        and by_day[date(2026, 12, 3)].split == {}
    )


def test_breakdown_orders_by_spend_and_splits_by_a_second_dimension() -> None:
    facts = _facts()
    period = Period(first=date(2026, 12, 1), last=date(2026, 12, 2))
    lines = h.breakdown(facts, period, {}, REPO)
    assert [(line.value, line.measures.usd) for line in lines] == [
        ("luxpm", 11.0),
        ("luxwx", 5.0),
        (NONE_LABEL, 2.0),
    ]
    pairs = h.breakdown(facts, period, {HOST: ["host10"]}, REPO, MODEL)
    assert [(p.value, p.then, p.measures.usd) for p in pairs] == [
        ("luxpm", "opus", 10.0),
        ("luxwx", "opus", 5.0),
    ]


def test_an_unknown_spend_sorts_last() -> None:
    d = date(2026, 12, 1)
    facts = _all(
        h.fold(
            [cost(d, float("nan"), repo="dirty"), cost(d, 1.0, repo="clean")], [], []
        )
    )
    lines = h.breakdown(facts, Period(first=d, last=d), {}, REPO)
    assert [line.value for line in lines] == ["clean", "dirty"]


@pytest.mark.parametrize(
    ("period", "previous"),
    [
        # A whole month: the month before.
        (
            (date(2026, 12, 1), date(2026, 12, 31)),
            (date(2026, 11, 1), date(2026, 11, 30)),
        ),
        ((date(2027, 3, 1), date(2027, 3, 31)), (date(2027, 2, 1), date(2027, 2, 28))),
        (
            (date(2027, 1, 1), date(2027, 1, 31)),
            (date(2026, 12, 1), date(2026, 12, 31)),
        ),
        # A month to date: the same days of the month before, cut at its end.
        (
            (date(2026, 12, 1), date(2026, 12, 3)),
            (date(2026, 11, 1), date(2026, 11, 3)),
        ),
        ((date(2027, 3, 1), date(2027, 3, 30)), (date(2027, 2, 1), date(2027, 2, 28))),
        # A single day: the day before, even on the 1st.
        (
            (date(2026, 12, 1), date(2026, 12, 1)),
            (date(2026, 11, 30), date(2026, 11, 30)),
        ),
        # Any other span: the same number of days just before.
        (
            (date(2026, 11, 30), date(2026, 12, 6)),
            (date(2026, 11, 23), date(2026, 11, 29)),
        ),
        (
            (date(2026, 11, 25), date(2026, 12, 3)),
            (date(2026, 11, 16), date(2026, 11, 24)),
        ),
    ],
)
def test_the_previous_period(
    period: tuple[date, date], previous: tuple[date, date]
) -> None:
    got = h.previous_period(Period(first=period[0], last=period[1]))
    assert (got.first, got.last) == previous


def test_change_against_the_previous_figure() -> None:
    assert h.change(150.0, 100.0).model_dump() == {
        "current": 150.0,
        "previous": 100.0,
        "delta": 50.0,
        "percent": 50.0,
    }
    assert h.change(5.0, 0.0).percent is None and h.change(5.0, 0.0).delta == 5.0
    # From a loss (what caching saved can be one), a percentage would call the rise a fall.
    assert h.change(5.0, -2.0).percent is None and h.change(5.0, -2.0).delta == 7.0
    assert h.change(None, 3.0).delta is None and h.change(3.0, None).percent is None


def test_the_month_run_rate() -> None:
    # December has 31 days; at Chicago midnight starting the 16th, 15 of them have passed.
    at = h.day_start(date(2026, 12, 16))
    rate = h.month_run_rate(1500.0, at)
    assert rate is not None and abs(rate - 1500.0 * 31 / 15) < 1e-6
    assert h.month_run_rate(None, at) is None
    # In the month's first hour the pace says nothing yet.
    assert (
        h.month_run_rate(10.0, h.day_start(date(2026, 12, 1)) + timedelta(minutes=59))
        is None
    )
    # November 2027 holds the DST change on the 7th: 30 days and one hour long.
    nov_end = h.day_start(date(2027, 12, 1))
    rate = h.month_run_rate(100.0, nov_end - timedelta(hours=1))
    full = nov_end - h.day_start(date(2027, 11, 1))
    assert full == timedelta(days=30, hours=1)
    assert (
        rate is not None
        and abs(rate - 100.0 * full / (full - timedelta(hours=1))) < 1e-6
    )
    # The data starts within November 2026: the pace runs from there.
    ends = h.day_start(date(2026, 12, 1))
    half = h.DATA_FLOOR + (ends - h.DATA_FLOOR) / 2
    rate = h.month_run_rate(100.0, half)
    assert rate is not None and abs(rate - 200.0) < 1e-6


def test_coverage_of_a_period() -> None:
    assert (
        h.coverage(Period(first=date(2026, 10, 1), last=date(2026, 10, 31)))
        is Coverage.NONE
    )
    assert (
        h.coverage(Period(first=date(2026, 11, 1), last=date(2026, 11, 30)))
        is Coverage.PARTIAL
    )
    assert (
        h.coverage(Period(first=date(2026, 11, 20), last=date(2026, 11, 30)))
        is Coverage.FULL
    )
