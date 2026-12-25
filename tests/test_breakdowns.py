"""The Breakdowns page and the monthly report (breakdowns_core_service, breakdowns_view_service,
report_view_service): the figures per value of one dimension or pair of two over any range against
the period before, sorting, drilling in, the share of spend, the requests the events' daily rollup
counts, and one calendar month's report with its navigation."""

import re
from collections.abc import AsyncIterator, Iterator, Mapping
from datetime import UTC, date, datetime
from html import unescape

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import telemetry_crud, usage_crud
from app.crud.usage_crud import Row
from app.models.enum_model import BreakdownSort, HistoryDimension
from app.schemas.breakdowns_schema import BreakdownRow, RequestFact
from app.schemas.history_schema import DayFact, HistoryFacts, Measures, Period
from app.schemas.telemetry_schema import EventRecord
from app.schemas.usage_schema import NONE_LABEL
from app.services.core import breakdowns_core_service as bd
from app.services.core import history_core_service as history
from app.services.views import breakdowns_view_service as bd_view
from app.services.views import report_view_service as report_view
from app.services.views import trends_view_service as trends
from tests.conftest import signed_in_client, store_down
from tests.test_history_core import HistoryReader, activity, cost, tokens
from tests.test_trends import NOW, TODAY

REPO = HistoryDimension.REPO
HOST = HistoryDimension.HOST
MODEL = HistoryDimension.MODEL
USER = HistoryDimension.USER
SOURCE = HistoryDimension.SOURCE
OPUS, HAIKU = "claude-opus-5-5", "claude-haiku-5-5"
HOST10, HOST11 = "host10.example.net", "host11.example.net"
NOV_26, DEC_1 = date(2026, 11, 26), date(2026, 12, 1)


def _midnight(day: date) -> datetime:
    """Chicago midnight in UTC (CST is UTC-6)."""
    return datetime(day.year, day.month, day.day, 6, tzinfo=UTC)


def _requests(
    day: date,
    n: int,
    host: str,
    repo: str,
    model: str,
    source: str | None,
    **more: str,
) -> Row:
    """A row of the request read; `more` sets user, effort, skill or mcp (None when not given)."""
    return {
        "_time": _midnight(day),
        "host": host,
        "repo": repo,
        "model": model,
        "source": source,
        "user": more.get("user"),
        "effort": more.get("effort"),
        "skill": more.get("skill"),
        "mcp": more.get("mcp"),
        "_value": float(n),
    }


def _fact(day: date, n: int, **tags: str) -> RequestFact:
    """A request fact with the given tags by dimension name, the rest NONE_LABEL."""
    return RequestFact(
        day=day,
        tags=tuple(tags.get(d.value, NONE_LABEL) for d in HistoryDimension),
        n=n,
    )


def _within(rows: list[Row], params: Mapping[str, object]) -> list[Row]:
    start, stop = params["start"], params["stop"]
    assert isinstance(start, datetime) and isinstance(stop, datetime)
    out = []
    for r in rows:
        at = r["_time"]
        assert isinstance(at, datetime)
        if start <= at < stop:
            out.append(r)
    return out


def _day_of(row: Row) -> date:
    at = row["_time"]
    assert isinstance(at, datetime)
    return history.today(at)


# ---- the request counts' read, on the database ------------------------------------------------


def _event(
    name: str,
    at: datetime,
    key: str,
    repo: str | None = "luxtokens",
    source: str | None = None,
    **attrs: object,
) -> EventRecord:
    attributes: dict[str, object] = dict(attrs)
    if source is not None:
        attributes["query_source"] = source
    return EventRecord(
        time=at,
        name=name,
        session_id="s1",
        host_name="host10",
        repository=repo,
        model=OPUS,
        body=None,
        attributes=attributes,
        series_key=key,
    )


async def test_requests_are_counted_per_chicago_day_host_repo_model_and_source(
    db: AsyncSession,
) -> None:
    # 05:30Z on Dec 2 is 23:30 on Dec 1 in Chicago; 06:30Z is 00:30 on Dec 2.
    late_dec_1 = datetime(2026, 12, 2, 5, 30, tzinfo=UTC)
    early_dec_2 = datetime(2026, 12, 2, 6, 30, tzinfo=UTC)
    await telemetry_crud.insert_events(
        db,
        [
            _event("api_request", late_dec_1, "r1", source="repl_main_thread"),
            _event("api_request", late_dec_1, "r2", source="repl_main_thread"),
            _event("api_request", late_dec_1, "r3", repo=None),
            _event("api_request", early_dec_2, "r4", source="repl_main_thread"),
            _event("tool_result", late_dec_1, "t1"),
        ],
    )
    rows = await usage_crud.request_day_counts(
        db, _midnight(DEC_1), _midnight(date(2026, 12, 3))
    )
    got = sorted(
        ((_day_of(r), r["repo"] or "", r["source"] or "", r["_value"]) for r in rows),
        key=repr,
    )
    assert got == [
        (DEC_1, "", "", 1.0),
        (DEC_1, "luxtokens", "repl_main_thread", 2.0),
        (date(2026, 12, 2), "luxtokens", "repl_main_thread", 1.0),
    ]
    assert {r["host"] for r in rows} == {"host10"}
    assert {r["model"] for r in rows} == {OPUS}
    # A day outside [start, stop) is not read.
    only_dec_2 = await usage_crud.request_day_counts(
        db, _midnight(date(2026, 12, 2)), _midnight(date(2026, 12, 3))
    )
    assert [r["_value"] for r in only_dec_2] == [1.0]


async def test_requests_are_counted_per_user_effort_skill_and_mcp_server(
    db: AsyncSession,
) -> None:
    at = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
    tags = {"effort": "high", "skill.name": "release", "mcp_server.name": "luxpm"}
    await telemetry_crud.insert_events(
        db,
        [
            _event(
                "api_request", at, "a1", **{"user.email": "dev@example.com", **tags}
            ),
            _event(
                "api_request", at, "a2", **{"user.email": "dev@example.com", **tags}
            ),
            # No email: the user is its id, as the history's user tag reads it.
            _event("api_request", at, "a3", **{"user.email": "", "user.id": "u-7"}),
            # Another event's tags are not kept: its rows stay one per item.
            _event(
                "tool_result", at, "t1", **{"user.email": "dev@example.com", **tags}
            ),
        ],
    )
    rows = await usage_crud.request_day_counts(
        db, _midnight(date(2026, 12, 2)), _midnight(date(2026, 12, 3))
    )
    got = sorted(
        (
            (
                r["user"],
                r["effort"] or "",
                r["skill"] or "",
                r["mcp"] or "",
                r["_value"],
            )
            for r in rows
        ),
        key=repr,
    )
    assert got == [
        ("dev@example.com", "high", "release", "luxpm", 2.0),
        ("u-7", "", "", "", 1.0),
    ]
    result = await db.execute(
        text(
            "SELECT user_name, effort, skill, mcp FROM claude_event_daily"
            " WHERE name = 'tool_result'"
        )
    )
    assert [tuple(r) for r in result] == [(None, None, None, None)]


# ---- the figures --------------------------------------------------------------------------------


def test_request_facts_name_a_missing_tag_and_drop_a_count_that_is_not_one() -> None:
    facts = bd.request_facts(
        [
            _requests(DEC_1, 3, HOST10, "luxpm", OPUS, None),
            {**_requests(DEC_1, 1, HOST10, "", OPUS, "x"), "_value": float("nan")},
            {**_requests(DEC_1, 1, HOST10, "a", OPUS, "x"), "_value": -1.0},
        ]
    )
    assert facts == [_fact(DEC_1, 3, host=HOST10, repo="luxpm", model=OPUS)]


def test_requests_are_counted_by_every_dimension() -> None:
    facts = [
        _fact(DEC_1, 4, repo="luxpm", user="a@example.com", effort="high", skill="s"),
        _fact(DEC_1, 1, repo="luxpm", user="b@example.com", mcp="luxpm"),
        _fact(DEC_1, 2, repo="luxwx"),
    ]
    day = Period(first=DEC_1, last=DEC_1)
    assert bd.request_counts(facts, day, {}, USER, None) == {
        ("a@example.com", None): 4,
        ("b@example.com", None): 1,
        (NONE_LABEL, None): 2,
    }
    assert bd.request_counts(
        facts, day, {HistoryDimension.EFFORT: ("high",)}, REPO, USER
    ) == {("luxpm", "a@example.com"): 4}
    # A filter with no values filters nothing.
    assert sum(bd.request_counts(facts, day, {USER: ()}, REPO, None).values()) == 7


def test_request_counts_follow_the_period_the_filters_and_the_split() -> None:
    facts = [
        _fact(DEC_1, 5, host=HOST10, repo="luxpm", model=OPUS, source="main"),
        _fact(DEC_1, 2, host=HOST11, repo="luxpm", model=HAIKU, source="main"),
        _fact(TODAY, 1, host=HOST11, repo="luxwx", model=OPUS, source="main"),
        _fact(NOV_26, 40, host=HOST10, repo="luxpm", model=OPUS, source="main"),
    ]
    week = Period(first=date(2026, 11, 27), last=TODAY)
    assert bd.request_counts(facts, week, {}, REPO, None) == {
        ("luxpm", None): 7,
        ("luxwx", None): 1,
    }
    assert bd.request_counts(
        facts, week, {HOST: ("host11.example.net",)}, REPO, MODEL
    ) == {
        ("luxpm", HAIKU): 2,
        ("luxwx", OPUS): 1,
    }
    assert bd.total_requests(facts, week) == 8


def _row(
    value: str, usd: float | None, previous: float | None = 0.0, **m: int
) -> BreakdownRow:
    return BreakdownRow(
        value=value,
        measures=Measures(usd=usd, **m),
        previous=None if previous is None else Measures(usd=previous),
        requests=m.get("sessions"),
        previous_requests=None,
    )


def test_rows_sort_by_any_column_the_largest_first_and_unknown_last() -> None:
    rows = [
        _row("b", 5.0, previous=1.0, sessions=9, commits=1),
        _row("a", None, previous=0.0, sessions=1, commits=4),
        _row("c", 9.0, previous=10.0, sessions=None, commits=0),
    ]

    def order(sort: BreakdownSort) -> list[str]:
        return [r.value for r in bd.sort_rows(rows, sort)]

    assert order(BreakdownSort.USD) == ["c", "b", "a"]
    assert order(BreakdownSort.NAME) == ["a", "b", "c"]
    assert order(BreakdownSort.SESSIONS) == ["b", "a", "c"]
    assert order(BreakdownSort.REQUESTS) == ["b", "a", "c"]
    assert order(BreakdownSort.COMMITS) == ["a", "b", "c"]
    # The largest rise in spend first: b +4, c -1, a unknown.
    assert order(BreakdownSort.CHANGE) == ["b", "c", "a"]


def test_the_share_names_the_largest_and_sums_the_rest_as_other() -> None:
    rows = [_row(str(n), float(n)) for n in range(1, 10)]
    parts = bd.share(rows, shown=3)
    assert parts == [("9", 9.0), ("8", 8.0), ("7", 7.0), (bd.OTHER, 21.0)]
    assert bd.share(rows[:2], shown=3) == [("2", 2.0), ("1", 1.0)]
    pair = BreakdownRow(
        value="luxpm",
        then=OPUS,
        measures=Measures(usd=1.0),
        previous=None,
        requests=None,
        previous_requests=None,
    )
    assert bd.share([pair]) == [(f"luxpm · {OPUS}", 1.0)]


def test_a_drill_down_splits_by_the_next_dimension_not_yet_filtered() -> None:
    assert bd.next_dimension(REPO, {REPO: ("x",)}) is MODEL
    assert bd.next_dimension(MODEL, {REPO: ("x",), MODEL: ("y",)}) is HOST
    assert bd.next_dimension(HOST, {}) is REPO
    every = dict.fromkeys(HistoryDimension, ("v",))
    assert bd.next_dimension(REPO, every) is None


def test_months_parse_and_run_to_today_in_the_current_one() -> None:
    assert bd.parse_month("2026-11") == date(2026, 11, 1)
    for bad in (
        "2026-13",
        "2026-00",
        "2026-1",
        "26-11",
        "2026-11-01",
        "abcd-ef",
        "0000-01",
    ):
        assert bd.parse_month(bad) is None, bad
    assert bd.month_period(date(2026, 11, 1), TODAY) == Period(
        first=date(2026, 11, 1), last=date(2026, 11, 30)
    )
    assert bd.month_period(date(2026, 12, 1), TODAY) == Period(first=DEC_1, last=TODAY)
    assert bd.month_before(date(2026, 1, 1)) == date(2025, 12, 1)
    assert bd.month_after(date(2026, 12, 1)) == date(2027, 1, 1)
    assert bd.first_month() == date(2026, 11, 1)


def test_the_busiest_days_spent_the_most() -> None:
    days = {
        date(2026, 11, d): Measures(usd=usd)
        for d, usd in ((21, 5.0), (22, 0.0), (23, 9.0), (24, 5.0), (25, None))
    }
    assert bd.busiest(days, 3) == [
        date(2026, 11, 23),
        date(2026, 11, 21),
        date(2026, 11, 24),
    ]


def test_the_top_values_leave_out_one_that_spent_nothing() -> None:
    """Sessions, lines and commits carry no model: their `(none)` spent $0 and is no top model."""

    def fact(model: str, usd: float, sessions: int) -> DayFact:
        tags = tuple(model if d is MODEL else NONE_LABEL for d in HistoryDimension)
        return DayFact(
            day=DEC_1, tags=tags, measures=Measures(usd=usd, sessions=sessions)
        )

    facts = HistoryFacts(
        days={DEC_1: [fact(NONE_LABEL, 0.0, 4), fact(OPUS, 9.0, 0)]}, read_at=NOW
    )
    period = Period(first=DEC_1, last=DEC_1)
    assert [n.value for n in bd.top_lines(facts, period, MODEL)] == [OPUS]
    # Spend with no repo is spend: it stays.
    assert [n.value for n in bd.top_lines(facts, period, REPO)] == [NONE_LABEL]


# ---- the pages ----------------------------------------------------------------------------------


@pytest.fixture
def seeded(monkeypatch: pytest.MonkeyPatch) -> Iterator[HistoryReader]:
    """Nov 26: luxpm $100 (host10, opus). Dec 1: luxpm $40 (host10, opus) with 5,000 output tokens and 3
    sessions, luxwx $2 (host11, haiku). Dec 3 (today): luxwx $10 (host11, opus). Requests: luxpm 20 on
    Nov 26 and 7 on Dec 1, luxwx 2 on Dec 3."""
    fake = HistoryReader()
    monkeypatch.setattr(history, "store", fake)
    monkeypatch.setattr(bd, "store", fake)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(bd, "breakdowns_core_service", bd.BreakdownsCoreService())
    for module in (trends, bd_view, report_view, bd):
        monkeypatch.setattr(module, "utc_now", lambda: NOW)
    fake.cost = [
        cost(NOV_26, 100.0, repo="luxpm", host=HOST10, model=OPUS),
        cost(DEC_1, 40.0, repo="luxpm", host=HOST10, model=OPUS),
        cost(DEC_1, 2.0, repo="luxwx", host=HOST11, model=HAIKU),
        cost(TODAY, 10.0, repo="luxwx", host=HOST11, model=OPUS),
    ]
    fake.tokens = [tokens(DEC_1, "output", 5000, repo="luxpm", model=OPUS)]
    fake.activity = [activity(DEC_1, history.SESSIONS, 3, repo="luxpm")]
    requests = [
        _requests(NOV_26, 20, HOST10, "luxpm", OPUS, "main"),
        _requests(DEC_1, 7, HOST10, "luxpm", OPUS, "main"),
        _requests(TODAY, 2, HOST11, "luxwx", OPUS, "main"),
    ]
    fake.answer(bd.Q_REQUEST_DAYS, lambda p: _within(requests, p))
    yield fake


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


def _hrefs(html: str) -> list[str]:
    return [unescape(h) for h in re.findall(r'href="([^"]*)"', html)]


def _table_rows(html: str) -> list[str]:
    table = html.split('class="rows breakdown-rows"')[1].split("</ul>")[0]
    return [
        unescape(re.sub(r"(?:<[^>]+>)+", "|", r))
        for r in table.split('<li class="row">')[1:]
    ]


async def test_the_breakdown_splits_the_range_by_repo_against_the_period_before(
    client: httpx.AsyncClient, seeded: HistoryReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The data starts the day before the period compared with, so all of that period is whole.
    monkeypatch.setattr(history, "first_day", lambda: date(2026, 11, 19))
    r = await client.get("/breakdowns", params={"range": "7d"})
    assert r.status_code == 200
    html = r.text
    assert "Nov 27 – Dec 3 · 7 days" in html and "vs Nov 20 – Nov 26 · 7 days" in html
    rows = _table_rows(html)
    assert len(rows) == 2
    # luxpm: $40 against $100 (▼ 60%), 5k tokens, 3 sessions, 7 requests; luxwx: $12, new.
    assert rows[0].startswith("|luxpm|") and "$40.00" in rows[0] and "▼ 60%" in rows[0]
    assert "|5.0k|" in rows[0] and "|3|" in rows[0] and "|7|" in rows[0]
    assert rows[1].startswith("|luxwx|") and "$12.00" in rows[1] and "|–|" in rows[1]
    assert "|2|" in rows[1]
    hrefs = _hrefs(html)
    # A name drills in: it becomes a filter and the page splits by the next dimension.
    assert "/breakdowns?range=7d&repo=luxpm&by=model" in hrefs
    # Each sortable head sorts; the dimension and the second one are choices.
    assert "/breakdowns?range=7d&sort=sessions" in hrefs
    assert "/breakdowns?range=7d&by=host" in hrefs
    assert "/breakdowns?range=7d&then=model" in hrefs
    # The share of spend: luxpm 40 of 52, luxwx 12 of 52.
    share = html.split("share of spend")[1].split("</section>")[0]
    assert re.search(r'title="luxpm">luxpm</span>.*?\$40\.00.*?77%', share, re.S)
    assert re.search(r'title="luxwx">luxwx</span>.*?\$12\.00.*?23%', share, re.S)
    assert "requests" in html and "Requests are counted" not in html
    # The navigation marks Breakdowns.
    assert (
        '<a class="nav-link on" href="/breakdowns" aria-current="page">Breakdowns</a>'
        in html
    )


async def test_a_second_dimension_splits_each_value_and_drills_into_both(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (
        await client.get("/breakdowns", params={"range": "mtd", "then": "model"})
    ).text
    # Each pair, the most spent first; the sessions carry no model, so they are luxpm · (none).
    pairs = [(r.split("|")[1].strip(), r.split("|")[2]) for r in _table_rows(html)]
    assert pairs == [
        ("luxpm", f"· {OPUS}"),
        ("luxwx", f"· {OPUS}"),
        ("luxwx", f"· {HAIKU}"),
        ("luxpm", f"· {NONE_LABEL}"),
    ]
    assert "by repo, then model" in html
    hrefs = _hrefs(html)
    assert f"/breakdowns?range=mtd&repo=luxwx&model={HAIKU}&by=host" in hrefs
    # The second dimension is never the first: a then equal to by is no split.
    same = (await client.get("/breakdowns", params={"by": "repo", "then": "repo"})).text
    assert "by repo, then repo" not in same and "by repo<" in same.replace(
        "</span>", "<"
    )


async def test_a_split_by_user_counts_its_requests(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/breakdowns", params={"range": "7d", "by": "user"})).text
    # (none) is a row of its own: no user tag on these rows, which made 7 + 2 requests.
    row = _table_rows(html)[0]
    assert row.startswith(f"|{NONE_LABEL}|") and "|9|" in row
    assert "Requests are counted" not in html and "could not be read" not in html


async def test_requests_unreadable_still_show_the_page(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    def down(_: Mapping[str, object]) -> list[Row]:
        raise store_down()

    seeded.answer(bd.Q_REQUEST_DAYS, down)
    r = await client.get("/breakdowns", params={"range": "7d"})
    assert r.status_code == 200
    assert "Requests could not be read" in r.text and "$40.00" in r.text


async def test_filters_sort_and_bad_choices(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (
        await client.get(
            "/breakdowns", params=[("range", "mtd"), ("host", HOST11), ("sort", "name")]
        )
    ).text
    assert [r.split("|")[1] for r in _table_rows(html)] == ["luxwx"]
    assert (
        f'name="host" value="{HOST11}"' in html and 'name="sort" value="name"' in html
    )
    for bad in ({"by": "planet"}, {"then": "x"}, {"sort": "joy"}, {"range": "1y"}):
        r = await client.get("/breakdowns", params=bad)
        assert r.status_code == 422, bad
        # A page, naming the choice and never echoing what was sent.
        assert r.headers["content-type"].startswith("text/html"), bad
        assert "holds a choice it does not have" in r.text, bad
        assert "planet" not in r.text and "joy" not in r.text


async def test_this_month_s_report_and_the_redirect_to_it(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    r = await client.get("/report")
    assert r.status_code == 302 and r.headers["location"] == "/report/2026-12"
    html = (await client.get("/report/2026-12")).text
    assert "december 2026" in html and "To date: through Dec 3." in html
    # Dec 1-3 against Nov 1-3, which the data does not reach.
    assert ">$52.00<" in html and "nothing to compare" in html
    hrefs = _hrefs(html)
    assert "/report/2026-11" in hrefs and "/report/2027-01" not in hrefs
    assert "/trends?range=custom&from=2026-12-01&to=2026-12-03&repo=luxpm" in hrefs
    assert "/breakdowns?range=custom&from=2026-12-01&to=2026-12-03" in hrefs
    for title in ("top repos", "top models", "top hosts", "busiest days"):
        assert title in html
    # The busiest day is Dec 1 ($42 of $52), opening it on Trends.
    assert "/trends?range=custom&from=2026-12-01&to=2026-12-01" in hrefs
    assert (
        '<a class="nav-link on" href="/report" aria-current="page">Report</a>' in html
    )


async def test_the_first_month_says_where_the_data_starts(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/report/2026-11")).text
    assert "november 2026" in html
    assert "Data starts Nov 20, 2026; earlier days are empty." in html
    assert ">$100.00<" in html and ">20<" in html  # spend, requests
    hrefs = _hrefs(html)
    # No month before the data's first; the next is December.
    assert "/report/2026-10" not in hrefs and "/report/2026-12" in hrefs


async def test_a_month_before_the_data_shows_no_figures(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/report/2026-10")).text
    assert "No data this month: it starts Nov 20, 2026." in html
    assert "$0.00" not in html and "top repos" not in html
    assert "/report/2026-11" in _hrefs(html)
    assert not seeded.calls  # nothing was read


async def test_a_month_not_started_or_not_a_month_is_not_found(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    for month in ("2027-01", "2026-13", "abc", "2026-1", "2024-12", "2026-11x"):
        assert (await client.get(f"/report/{month}")).status_code == 404, month


async def test_the_store_down_says_so_on_both_pages(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    seeded.error = store_down()
    for path in ("/breakdowns", "/report/2026-12"):
        r = await client.get(path)
        assert r.status_code == 200 and "The usage database is not answering" in r.text


async def test_both_pages_need_a_session(
    db: AsyncSession, seeded: HistoryReader
) -> None:
    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as anonymous:
        for path in ("/breakdowns", "/report", "/report/2026-12"):
            r = await anonymous.get(path)
            assert r.status_code in (302, 303, 401) and "$" not in r.text, path


async def test_an_empty_second_dimension_is_none(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    # A form's "none" submits an empty value: no split, never a 422.
    r = await client.get("/breakdowns", params={"range": "7d", "then": ""})
    assert r.status_code == 200 and "by repo<" in r.text.replace("</span>", "<")


async def test_the_month_s_calendar_is_trends_calendar(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/report/2026-11")).text
    busiest = html.split("busiest days")[1]
    # Drawn as Trends' calendar: a year of weeks spanning its row, ending with the month's.
    assert '<figure class="heatmap full calendar">' in busiest
    # 53 weeks ending with Monday Nov 30's: Monday Dec 1 2025 to Monday Nov 30 2026, 365 days,
    # the 335 before November blank.
    assert busiest.count('class="cell l') == 365


async def test_the_top_bar_lists_the_pages_in_order(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/breakdowns")).text
    nav = html.split('class="appnav"')[1].split("</nav>")[0]
    assert re.findall(r">([A-Za-z]+)</a>", nav) == [
        "Today",
        "Trends",
        "Breakdowns",
        "Report",
        "Insights",
        "Admin",
    ]
