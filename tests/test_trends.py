"""The Trends page: its range and filter choices in the URL, the chart's geometry, and the page
rendered from the history."""

import re
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime
from html import unescape
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import HistoryDimension, RangePreset, TrendMeasure
from app.services.core import history_core_service as history
from app.services.core import trends_core_service as trends_core
from app.services.views import trends_view_service as trends
from app.services.views.chart_view_service import (
    ChartViewService,
    Column,
    Series,
    nice_ceiling,
)
from app.services.views.trends_view_service import (
    HistoryChoice,
    query,
    resolve,
)
from app.web.template_filters import change_pct
from tests.conftest import FakeReader, signed_in_client, store_down
from tests.markup import Link, elements, links
from tests.test_history_core import HistoryReader, activity, cost, tokens

NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)
TODAY = date(2026, 12, 3)
REPO = HistoryDimension.REPO


@pytest.mark.parametrize(
    ("choice", "first", "last"),
    [
        (HistoryChoice(), date(2026, 11, 4), TODAY),
        (HistoryChoice(range=RangePreset.D7), date(2026, 11, 27), TODAY),
        (HistoryChoice(range=RangePreset.D90), date(2026, 9, 5), TODAY),
        (HistoryChoice(range=RangePreset.MTD), date(2026, 12, 1), TODAY),
        (
            HistoryChoice(range=RangePreset.LAST_MONTH),
            date(2026, 11, 1),
            date(2026, 11, 30),
        ),
        (HistoryChoice(range=RangePreset.ALL), date(2026, 11, 20), TODAY),
        (
            HistoryChoice(
                range=RangePreset.CUSTOM,
                first=date(2026, 11, 25),
                last=date(2026, 11, 28),
            ),
            date(2026, 11, 25),
            date(2026, 11, 28),
        ),
        # Days given backwards are read in order; a range past today ends today.
        (
            HistoryChoice(
                range=RangePreset.CUSTOM,
                first=date(2026, 12, 9),
                last=date(2026, 11, 30),
            ),
            date(2026, 11, 30),
            TODAY,
        ),
        # One day given: that day alone.
        (
            HistoryChoice(range=RangePreset.CUSTOM, first=date(2026, 11, 26)),
            date(2026, 11, 26),
            date(2026, 11, 26),
        ),
        # Custom with no days: the default range.
        (HistoryChoice(range=RangePreset.CUSTOM), date(2026, 11, 4), TODAY),
        # A range wholly in the future is today.
        (
            HistoryChoice(
                range=RangePreset.CUSTOM, first=date(2027, 1, 1), last=date(2027, 1, 5)
            ),
            TODAY,
            TODAY,
        ),
    ],
)
def test_the_range_a_choice_covers(
    choice: HistoryChoice, first: date, last: date
) -> None:
    period = resolve(choice, TODAY)
    assert (period.first, period.last) == (first, last)


def test_the_choice_in_the_url_leaves_defaults_out() -> None:
    assert query(HistoryChoice()) == []
    choice = HistoryChoice(
        range=RangePreset.CUSTOM,
        first=date(2026, 11, 25),
        last=date(2026, 11, 28),
        measure=TrendMeasure.TOKENS,
        filters={HistoryDimension.MODEL: ("opus",), REPO: ("a", "b")},
    )
    assert query(choice) == [
        ("range", "custom"),
        ("from", "2026-11-25"),
        ("to", "2026-11-28"),
        ("measure", "tokens"),
        ("repo", "a"),
        ("repo", "b"),
        ("model", "opus"),
    ]


def test_filter_values_are_kept_once_and_bounded() -> None:
    assert trends_core.clean_values(["a", "", "a", "b"]) == ("a", "b")
    assert trends_core.clean_values(["x" * 201, "ok"]) == ("ok",)
    assert (
        len(trends_core.clean_values([str(n) for n in range(50)]))
        == trends_core.MAX_FILTER_VALUES
    )


def test_nice_ceiling() -> None:
    cases = {
        0: 0,
        0.7: 1,
        1: 1,
        1.2: 2,
        2.2: 2.5,
        3: 5,
        7: 10,
        2415.74: 2500,
        12657: 20000,
    }
    for value, ceiling in cases.items():
        assert nice_ceiling(value) == pytest.approx(ceiling), value


def test_bars_stack_their_series_and_scale_to_a_round_top() -> None:
    series = [Series("a", "A", "m-1"), Series("b", "B", "m-2")]
    chart = ChartViewService.bar_chart(
        [
            Column("d1", "Mon d1", {"a": 30.0, "b": 10.0}),
            Column("d2", "Tue d2", {"a": 80.0}),
            Column("d3", "Wed d3", {"a": None, "b": 5.0}, partial=True),
        ],
        series,
        "usd",
    )
    assert not chart.empty
    assert [t.value for t in chart.ticks] == [
        50.0,
        100.0,
    ]  # the top is 80 rounded up to 100
    first = chart.columns[0]
    bottom, top = first.segments
    # The first series at the bottom: 30 of 100 is 30% of the 160-unit height.
    assert (bottom.color, bottom.height, bottom.y) == ("m-1", 48.0, 112.0)
    assert (top.color, top.height, top.y) == ("m-2", 16.0, 96.0)
    assert first.total == 40.0
    # An unknown value draws nothing and makes its bar's total unknown.
    third = chart.columns[2]
    assert [s.color for s in third.segments] == ["m-2"] and third.total is None
    assert third.partial
    # Bars sit in equal slots, each 72% of its slot wide.
    assert chart.columns[1].x - chart.columns[0].x == pytest.approx(240.0)
    assert first.width == pytest.approx(240.0 * 0.72)
    # The table lists the newest day first.
    assert [r.label for r in chart.table] == ["Wed d3", "Tue d2", "Mon d1"]
    assert chart.table[2].values == [30.0, 10.0]


def test_a_chart_of_nothing_is_empty_and_spreads_its_dates() -> None:
    chart = ChartViewService.bar_chart(
        [Column(f"d{n}", f"day {n}", {}) for n in range(30)], [], "count"
    )
    assert chart.empty and chart.ticks == [] and chart.columns[0].segments == []
    assert chart.x_labels == ["d0", "d7", "d14", "d22", "d29"]


def test_change_pct() -> None:
    assert change_pct(12.4) == "▲ 12%"
    assert change_pct(-8.0) == "▼ 8%"
    assert change_pct(0.2) == "±0%"
    assert change_pct(None) == "–"


@pytest.fixture
def seeded(
    monkeypatch: pytest.MonkeyPatch, reader: FakeReader
) -> Iterator[HistoryReader]:
    fake = HistoryReader()
    monkeypatch.setattr(history, "store", fake)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(trends, "utc_now", lambda: NOW)
    d1, d2, d3 = date(2026, 11, 26), date(2026, 12, 1), TODAY
    fake.cost = [
        cost(
            d1, 100.0, repo="luxpm", host="host10.example.net", model="claude-opus-5-5"
        ),
        cost(
            d2, 40.0, repo="luxpm", host="host10.example.net", model="claude-opus-5-5"
        ),
        cost(
            d2, 2.0, repo="luxwx", host="host11.example.net", model="claude-haiku-5-5"
        ),
        cost(
            d3, 10.0, repo="luxwx", host="host11.example.net", model="claude-opus-5-5"
        ),
    ]
    fake.tokens = [tokens(d2, "output", 5000, repo="luxpm", model="claude-opus-5-5")]
    fake.activity = [activity(d2, history.SESSIONS, 3, repo="luxpm")]
    yield fake


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


def _hrefs(html: str) -> list[str]:
    return [unescape(h) for h in re.findall(r'href="([^"]*)"', html)]


async def test_the_trends_page_compares_and_charts_the_period(
    client: httpx.AsyncClient, seeded: HistoryReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The data starts the day before the period compared with, so all of that period is whole.
    monkeypatch.setattr(history, "first_day", lambda: date(2026, 11, 19))
    r = await client.get("/trends", params={"range": "7d"})
    assert r.status_code == 200
    html = r.text
    # Nov 27 - Dec 3 against Nov 20 - 26.
    assert "Nov 27 – Dec 3 · 7 days" in html and "vs Nov 20 – Nov 26 · 7 days" in html
    assert ">$52.00<" in html  # 40 + 2 + 10
    assert "▼ 48%" in html and "from $100.00" in html  # against Nov 26's 100
    # Today's bar is drawn lighter; each part says what it is.
    assert (
        '<g class="col partial" style="--i: 6"><title>Thu Dec 3: $10.00</title>' in html
    )
    assert "Tue Dec 1 · haiku: $2.00" in html and "Tue Dec 1 · opus: $40.00" in html
    # The navigation marks Trends; the 7d range and the spend measure are chosen.
    assert Link("Trends", "/trends", True) in links(html, "Pages")
    assert Link("7d", "/trends?range=7d", True) in links(html, "Range")
    assert Link("spend", "/trends?range=7d", True) in links(
        html, "What the chart shows"
    )
    hrefs = _hrefs(html)
    assert "/trends?range=7d&measure=tokens" in hrefs
    # A filter value is a link that adds it, keeping the range.
    assert (
        "/trends?range=7d&repo=luxwx" in hrefs
        and "/trends?range=7d&host=host10.example.net" in hrefs
    )
    # The custom range form keeps the other choices and picks between the first day and today.
    assert '<input type="hidden" name="range" value="custom">' in html
    assert re.search(r'min="2026-11-19"\s+max="2026-12-03"', html)


async def test_filters_narrow_every_figure_and_chips_remove_them(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    r = await client.get(
        "/trends", params=[("range", "mtd"), ("repo", "luxwx"), ("measure", "tokens")]
    )
    html = r.text
    assert ">$12.00<" in html  # luxwx: 2 + 10
    assert 'class="chip" href="/trends?range=mtd&amp;measure=tokens"' in html
    assert "month on pace for" in html
    # The chosen value is shown as chosen; its link removes it.
    assert Link("luxwx", "/trends?range=mtd&measure=tokens", True) in links(
        html, "Filter by repo"
    )
    assert '<input type="hidden" name="repo" value="luxwx">' in html
    r = await client.get("/trends", params=[("range", "mtd"), ("repo", "nope")])
    assert r.status_code == 200 and "Nothing in this range." in r.text


async def test_a_range_before_the_data_says_so(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    r = await client.get(
        "/trends", params={"range": "custom", "from": "2026-11-01", "to": "2026-11-10"}
    )
    assert r.status_code == 200
    assert "No data in this range" in r.text and "nothing to compare" in r.text
    r = await client.get("/trends", params={"range": "all"})
    assert "nothing to compare" in r.text and "Data starts" not in r.text


async def test_bad_choices_are_refused_and_long_values_dropped(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    assert (await client.get("/trends", params={"range": "1y"})).status_code == 422
    assert (await client.get("/trends", params={"measure": "joy"})).status_code == 422
    assert (
        await client.get("/trends", params={"from": "yesterday"})
    ).status_code == 422
    r = await client.get("/trends", params={"repo": "x" * 500})
    assert r.status_code == 200 and "x" * 500 not in r.text


def _section(html: str, start: str, end: str) -> str:
    """The HTML from the first `start` to the next `end` after it."""
    first = html.index(start)
    return html[first : html.index(end, first)]


async def test_repos_are_picked_on_the_page_one_or_several(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/trends", params={"range": "mtd"})).text
    row = _section(html, '<div class="filter-row">', "</nav>")
    # "all" is chosen with no repo filter; each repo adds itself.
    assert Link("all", "/trends?range=mtd", True) in links(row, "Filter by repo")
    assert {"/trends?range=mtd&repo=luxpm", "/trends?range=mtd&repo=luxwx"} <= set(
        _hrefs(row)
    )
    # The menu holds the other dimensions, not repo, and stays shut with no filter of its own.
    menu = _section(html, '<details class="drop filters"', "</details>")
    assert 'aria-label="Filter by repo"' not in menu
    assert 'aria-label="Filter by host"' in menu
    assert '<details class="drop filters">' in html
    # With one repo chosen, another repo's link adds it too, and "all" clears both.
    html = (
        await client.get("/trends", params=[("range", "mtd"), ("repo", "luxwx")])
    ).text
    hrefs = _hrefs(_section(html, '<div class="filter-row">', "</nav>"))
    assert "/trends?range=mtd&repo=luxwx&repo=luxpm" in hrefs
    assert "/trends?range=mtd" in hrefs
    assert '<details class="drop filters">' in html  # a repo filter keeps the menu shut
    html = (
        await client.get(
            "/trends", params=[("range", "mtd"), ("repo", "luxwx"), ("repo", "luxpm")]
        )
    ).text
    assert ">$52.00<" in html  # both repos: 40 + 2 + 10


async def test_the_filter_menu_stays_open_while_one_of_its_filters_is_set(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (
        await client.get(
            "/trends", params=[("range", "mtd"), ("host", "host11.example.net")]
        )
    ).text
    assert '<details class="drop filters" open>' in html


async def test_today_and_trends_are_one_column_with_sign_out_and_no_tabs(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    # Every page is Today's column; the admin's tabs are the admin section's alone.
    for path in ("/", "/trends"):
        html = (await client.get(path)).text
        assert '<main class="wrap">' in html, path
        assert links(html, "Admin") == [], path
        assert '<span class="dim account">deskadmin</span>' in html, path
        assert 'action="/logout"' in html, path


async def test_an_empty_day_in_the_custom_form_is_no_day(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    # The form submits an empty date field as `from=`: the range is then the one day given.
    r = await client.get("/trends?range=custom&from=&to=2026-12-01")
    assert r.status_code == 200 and "Dec 1 · 1 day" in r.text
    r = await client.get("/trends?range=custom&from=&to=")
    assert r.status_code == 200 and "Nov 4 – Dec 3 · 30 days" in r.text


async def test_a_tag_value_is_escaped_everywhere(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    seeded.cost.append(cost(TODAY, 1.0, repo='<script>alert("x")</script>', model="m"))
    r = await client.get("/trends", params=[("repo", '<script>alert("x")</script>')])
    assert '<script>alert("x")</script>' not in r.text
    assert "&lt;script&gt;" in r.text


async def test_the_store_down_with_nothing_held_says_so(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    seeded.error = store_down()
    r = await client.get("/trends")
    assert r.status_code == 200 and "The usage database is not answering" in r.text
    assert Link("Trends", "/trends", True) in links(r.text, "Pages")


async def test_the_today_page_links_to_trends(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    r = await client.get("/")
    pages = links(r.text, "Pages")
    assert Link("Today", "/", True) in pages
    assert Link("Trends", "/trends", False) in pages


async def test_today_and_trends_link_to_the_admin_pages(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    for path in ("/", "/trends"):
        r = await client.get(path)
        assert Link("Admin", "/admin/", False) in links(r.text, "Pages"), path


async def test_a_heatmap_with_links_is_a_group_and_names_each(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    """An image's insides are hidden from a screen reader, so one that holds links is a group."""
    page = (await client.get("/trends", params={"range": "mtd"})).text
    figures = re.findall(r'<figure class="heatmap.*?</figure>', page, re.DOTALL)
    figures = [f for f in figures if "<svg" in f]
    linked = [f for f in figures if "<a " in f]
    assert linked, "no heatmap links"
    for figure in figures:
        role = elements(figure, "svg")[0].attrs.get("role")
        assert role == ("group" if "<a " in figure else "img")
    for link in (a for f in linked for a in elements(f, "a")):
        assert re.search(r".+: .+", link.attrs.get("aria-label") or ""), link


def test_a_link_in_the_comparison_sentence_is_underlined() -> None:
    css = Path("app/static/css/input.css").read_text()
    assert ".compare a.text-button { text-decoration: underline; }" in css
