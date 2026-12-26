"""/breakdowns and /report: the requests beside the spend (kept through a failed read, unread, or of a
name the spend lacks), the table's order, its rests and what fell out of it, the period each range
compares with, a DST month's report against its rows, and what one export or one URL makes a page
cost."""

import random
import re
import threading
from collections import defaultdict
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, date, datetime, timedelta
from html import unescape
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.usage_crud import Row
from app.models.enum_model import HistoryDimension
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric
from app.schemas.breakdowns_schema import RequestCounts, RequestFact
from app.schemas.history_schema import (
    BreakdownLine,
    DayFact,
    HistoryFacts,
    Measures,
    Period,
)
from app.services.core import breakdowns_core_service as bd
from app.services.core import history_core_service as history
from app.services.core.usage_store_core_service import StoreRead
from app.services.views import breakdowns_view_service as bd_view
from app.services.views import report_view_service as report_view
from app.services.views import trends_view_service as trends
from tests.conftest import signed_in_client
from tests.store_rows import (
    COMMITS,
    LINES,
    SESSIONS,
    TOKENS,
    cost,
    event,
    insert,
    metric,
)

ZONE = ZoneInfo("America/Chicago")
OPUS = "claude-opus-5-5"
# The table's cells after the name.
USD, CHANGE, TOKEN_SUM, INPUT, OUTPUT, READ, WRITE, SESSION, REQUEST, ADDED = range(10)
REMOVED, COMMIT = 10, 11


def chicago(year: int, month: int, day: int, hour: int = 12) -> datetime:
    return datetime(year, month, day, hour, tzinfo=ZONE).astimezone(UTC)


class Clock:
    def __init__(self) -> None:
        self.now = chicago(2026, 12, 20, 14)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    held = Clock()
    for module in (trends, bd_view, report_view, bd):
        monkeypatch.setattr(module, "utc_now", lambda: held.now)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(bd, "breakdowns_core_service", bd.BreakdownsCoreService())
    return held


@pytest_asyncio.fixture
async def client(db: AsyncSession, clock: Clock) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


async def _get(client: httpx.AsyncClient, path: str, **params: str) -> str:
    r = await client.get(path, params=params or None)
    assert r.status_code == 200, r.text[:300]
    return r.text


def _words(markup: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _card(html: str, label: str) -> str:
    found = re.search(
        rf'<span class="stat-label">{re.escape(label)}</span>(.*?)</div>', html, re.S
    )
    assert found, f"no card {label}"
    return _words(found.group(1))


def _exact(html: str, label: str) -> float:
    """A card's own value, unrounded."""
    found = re.search(
        rf'<span class="stat-label">{re.escape(label)}</span>\s*'
        r'<span class="card-value" data-count="([^"]+)"',
        html,
    )
    assert found, f"no value on {label}"
    return float(found.group(1))


def _rows(html: str) -> list[tuple[str, list[str]]]:
    """The table's rows in order: the name (a pair as "a · b") and the cells after it."""
    table = html.split('class="rows breakdown-rows"')[1].split("</ul>")[0]
    out = []
    for row in table.split('<li class="row">')[1:]:
        name = _words(row.split('<span class="num')[0])
        cells = re.findall(r'<span class="num[^"]*">([^<]*)</span>', row)
        out.append((name, [unescape(c) for c in cells]))
    return out


def _bars(html: str, title: str) -> list[tuple[str, str, str]]:
    """A section's bars: name, spend, share."""
    section = html[html.index(title) :].split("</section>")[0]
    out = []
    for row in section.split('<li class="bar-row">')[1:]:
        found = re.findall(r'<(?:a|span) class="(?:bar-label|num)[^>]*>([^<]*)<', row)
        name, usd, share = (unescape(c) for c in found[:3])
        out.append((name, usd, share))
    return out


def _header(html: str) -> str:
    found = re.search(r'class="[^"]*live (ok|stale)"', html)
    assert found
    return found.group(1)


def _break_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rollup's read fails (its own timeout, say); every other read answers."""
    answers = bd.store.query

    async def query(
        read: StoreRead, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if read is bd.Q_REQUEST_DAYS:
            raise TimeoutError
        return await answers(read, params)

    monkeypatch.setattr(bd.store, "query", query)


# ── 1. Requests from an earlier read, or from none ───────────────────────────────────────────


@pytest.mark.parametrize("fails", [False, True], ids=["control", "rollup-fails"])
@pytest.mark.parametrize("path", ["/breakdowns", "/report/2026-12"])
async def test_requests_from_an_earlier_read_are_marked(
    client: httpx.AsyncClient,
    db: AsyncSession,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    fails: bool,
) -> None:
    """One request at 2 pm; nine more and their spend by 5 pm, when the rollup's read fails."""
    await insert(
        db,
        cost(chicago(2026, 12, 20, 13), 1.0, repo="luxpm"),
        event("api_request", chicago(2026, 12, 20, 13), {}, repo="luxpm"),
    )
    first = await _get(client, path)
    assert _card(first, "requests").startswith("1 ") and _header(first) == "ok"
    at = chicago(2026, 12, 20, 16)
    await insert(
        db,
        cost(at, 9.0, repo="luxpm"),
        *(event("api_request", at, {}, repo="luxpm") for _ in range(9)),
    )
    clock.now = chicago(2026, 12, 20, 17)
    if fails:
        _break_requests(monkeypatch)
    html = await _get(client, path)
    assert _card(html, "spend").startswith("$10.00")
    fresh = _card(html, "requests").startswith("10 ")
    said = _header(html) == "stale" or "could not be read" in html
    assert fresh or said, f"requests {_card(html, 'requests')!r} beside $10.00, as live"


@pytest.mark.parametrize("path", ["/breakdowns?range=mtd", "/report/2027-01"])
async def test_requests_that_cannot_be_read_are_said_to_be(
    client: httpx.AsyncClient,
    db: AsyncSession,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    """/breakdowns is the control: it says so."""
    clock.now = chicago(2027, 1, 20)
    for day in (chicago(2026, 12, 10), chicago(2027, 1, 10)):
        await insert(db, cost(day, 5.0, repo="luxpm"), event("api_request", day, {}))
    _break_requests(monkeypatch)
    r = await client.get(path)
    assert "$5.00" in _card(r.text, "spend")
    assert "could not be read" in r.text
    if path.startswith("/report"):
        assert _card(r.text, "requests") == "– could not be read just now"


# ── 2. The table against the figures over it ─────────────────────────────────────────────────


@pytest.mark.parametrize("spent", [True, False], ids=["control", "requests-only"])
async def test_the_rows_requests_add_up_to_the_cards(
    client: httpx.AsyncClient, db: AsyncSession, spent: bool
) -> None:
    """Dec 19 alone. luxwx's three requests are at 23:59:50; the metrics' 60 s export stamps
    their spend after midnight, on Dec 20."""
    late = chicago(2026, 12, 20, 0) - timedelta(seconds=10)
    await insert(
        db,
        cost(chicago(2026, 12, 19), 5.0, repo="luxpm"),
        *(event("api_request", chicago(2026, 12, 19), {}, repo="luxpm") for _ in "ab"),
        *(event("api_request", late, {}, repo="luxwx") for _ in range(3)),
        cost(late if spent else late + timedelta(seconds=40), 2.0, repo="luxwx"),
    )
    html = await _get(
        client, "/breakdowns", range="custom", **{"from": "2026-12-19"}, to="2026-12-19"
    )
    assert _card(html, "requests").startswith("5 ")
    rows = {name: cells[REQUEST] for name, cells in _rows(html)}
    assert sum(int(n) for n in rows.values()) == 5, rows


@pytest.mark.parametrize("still", [True, False], ids=["control", "stopped"])
async def test_a_name_that_stopped_is_where_the_spend_fell(
    client: httpx.AsyncClient, db: AsyncSession, still: bool
) -> None:
    """Dec 14-20 against Dec 7-13: luxwx spent $90 then, and a cent or nothing now."""
    await insert(
        db,
        cost(chicago(2026, 12, 10), 90.0, repo="luxwx"),
        cost(chicago(2026, 12, 10), 10.0, repo="luxpm"),
        cost(chicago(2026, 12, 17), 12.0, repo="luxpm"),
    )
    if still:
        await insert(db, cost(chicago(2026, 12, 17), 0.01, repo="luxwx"))
    html = await _get(
        client,
        "/breakdowns",
        range="custom",
        **{"from": "2026-12-14"},
        to="2026-12-20",
        sort="change",
    )
    assert "▼ 88%" in _card(html, "spend")
    table = html.split('class="rows breakdown-rows"')[1]
    assert "luxwx" in table, _rows(html)
    rows = dict(_rows(html))
    assert rows["luxwx"][CHANGE] == "▼ 100%"
    # The largest rise first: the name that fell furthest is last.
    assert list(rows) == ["luxpm", "luxwx"]
    # A name that spent nothing has no part of the spend.
    shares = [name for name, _, _ in _bars(html, "share of spend")]
    assert shares == (["luxpm", "luxwx"] if still else ["luxpm"])


@pytest.mark.parametrize("removed", [0, 900], ids=["control", "removals"])
async def test_the_lines_added_heading_sorts_by_lines_added(
    client: httpx.AsyncClient, db: AsyncSession, removed: int
) -> None:
    at = chicago(2026, 12, 19)
    await insert(
        db,
        metric(LINES, at, 500, repo="writes", kind="added"),
        metric(LINES, at, 10, repo="deletes", kind="added"),
        metric(LINES, at, removed, repo="deletes", kind="removed"),
    )
    html = await _get(client, "/breakdowns", range="7d", sort="lines")
    order = [(name, cells[ADDED]) for name, cells in _rows(html)]
    assert order == [("writes", "500"), ("deletes", "10")]


@pytest.mark.parametrize("name", ["zother", "other"], ids=["control", "other"])
async def test_the_rest_of_the_share_is_told_from_a_repo(
    client: httpx.AsyncClient, db: AsyncSession, name: str
) -> None:
    at = chicago(2026, 12, 19)
    await insert(
        db,
        cost(at, 50.0, repo=name),
        *(cost(at, float(n), repo=f"r{n}") for n in range(1, 9)),
    )
    bars = _bars(await _get(client, "/breakdowns", range="7d"), "share of spend")
    labels = [label for label, _, _ in bars]
    assert len(labels) == 7 and len(set(labels)) == 7, bars


# ── 3. The period each range compares with, and filters a form carries ───────────────────────


@pytest.mark.parametrize(
    ("today", "span", "before"),
    [
        (date(2027, 2, 7), "7d", "vs Jan 25 – Jan 31 · 7 days"),
        (date(2027, 4, 30), "30d", "vs Mar 2 – Mar 31 · 30 days"),
        (date(2027, 4, 1), "mtd", "vs Mar 1 · 1 day"),
        (date(2027, 3, 30), "mtd", "vs Feb 1 – Feb 28 · 28 days"),
        (date(2027, 4, 9), "last-month", "vs Feb 1 – Feb 28 · 28 days"),
    ],
)
async def test_a_range_compares_as_it_was_asked(
    client: httpx.AsyncClient, clock: Clock, today: date, span: str, before: str
) -> None:
    """The last 7 days on the 7th are no month to date; this month on its 1st is one. The report
    of the same month compares with the same days."""
    clock.now = chicago(today.year, today.month, today.day, 14)
    html = await _get(client, "/breakdowns", range=span)
    assert f'<p class="compare">{before}</p>' in html
    if span in {"mtd", "last-month"}:
        month = today if span == "mtd" else bd.month_before(today.replace(day=1))
        report = await _get(client, f"/report/{month:%Y-%m}")
        assert f'<p class="compare">{before} ·' in report


async def test_a_filter_with_a_line_break_survives_the_custom_range_form(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """A browser submits a field's line break as CRLF, whichever it holds."""
    at = chicago(2026, 12, 19)
    await insert(db, cost(at, 3.0, repo="two\nlines"), cost(at, 4.0, repo="luxpm"))
    html = await _get(client, "/breakdowns", range="7d", repo="two\nlines")
    assert _card(html, "spend").startswith("$3.00")
    form = html.split('class="drop-menu custom-form"')[1].split("</form>")[0]
    fields = re.findall(r'<input type="hidden" name="([^"]*)" value="([^"]*)">', form)
    sent = [(name, re.sub(r"\r?\n", "\r\n", unescape(value))) for name, value in fields]
    assert ("repo", "two\r\nlines") in sent
    r = await client.get(
        "/breakdowns", params=[*sent, ("from", "2026-12-18"), ("to", "2026-12-20")]
    )
    assert _card(r.text, "spend").startswith("$3.00")


async def test_a_name_with_a_carriage_return_is_no_link(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await insert(db, cost(chicago(2026, 12, 19), 3.0, repo="two\rlines"))
    html = await _get(client, "/breakdowns", range="7d")
    table = html.split('class="rows breakdown-rows"')[1].split("</ul>")[0]
    [row] = table.split('<li class="row">')[1:]
    assert "$3.00" in row and "href=" not in row


@pytest.mark.parametrize("path", ["/breakdowns", "/report/2026-12"])
async def test_the_figures_are_added_up_off_the_event_loop(
    client: httpx.AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    await insert(db, cost(chicago(2026, 12, 19), 3.0, repo="luxpm"))
    ran_on = set()
    whole = history.breakdown

    def breakdown(
        facts: HistoryFacts,
        period: Period,
        filters: history.Filters,
        by: HistoryDimension,
        then_by: HistoryDimension | None = None,
    ) -> list[BreakdownLine]:
        ran_on.add(threading.get_ident())
        return whole(facts, period, filters, by, then_by)

    monkeypatch.setattr(history, "breakdown", breakdown)
    assert _card(await _get(client, path), "spend").startswith("$3.00")
    assert ran_on and threading.get_ident() not in ran_on


# ── 4. A month over DST, every figure against its rows ───────────────────────────────────────


def _compact(n: int) -> str:
    return str(n) if n < 1000 else f"{n / 1000:.{1 if n < 99_950 else 0}f}k"


def _change(percent: float) -> str:
    return f"{'▲' if percent > 0 else '▼'} {abs(percent):,.0f}%"


@pytest.mark.parametrize("then", [None, "model"], ids=["one", "pair"])
async def test_control_march_is_its_rows(
    client: httpx.AsyncClient, db: AsyncSession, clock: Clock, then: str | None
) -> None:
    """March 2027 (spring forward on the 14th) against February: the report's cards, tops and
    busiest days, and Breakdowns' rows for the same days, from rows summed here."""
    clock.now = chicago(2027, 4, 9)
    rng = random.Random(11)
    kinds = {
        USD: ("usd", None),
        INPUT: (TOKENS, "input"),
        OUTPUT: (TOKENS, "output"),
        READ: (TOKENS, "cacheRead"),
        WRITE: (TOKENS, "cacheCreation"),
        SESSION: (SESSIONS, None),
        ADDED: (LINES, "added"),
        REMOVED: (LINES, "removed"),
        COMMIT: (COMMITS, None),
    }
    sums: dict[tuple[int, tuple[str, str]], dict[int, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    per_day: dict[date, int] = defaultdict(int)
    rows: list[ClaudeMetric | ClaudeEvent] = []
    start = chicago(2027, 1, 30, 0)
    edges = [
        chicago(2027, 3, 1, 0),
        chicago(2027, 3, 1, 0) - timedelta(seconds=1),
        chicago(2027, 4, 1, 0),
        chicago(2027, 4, 1, 0) - timedelta(seconds=1),
        chicago(2027, 3, 15, 0) - timedelta(seconds=1),
    ]
    instants = [start + timedelta(minutes=rng.randrange(64 * 1440)) for _ in range(900)]
    for at in [*instants, *edges]:
        repo = rng.choice(["luxpm", "luxwx", None])
        model = rng.choice([OPUS, "claude-sonnet-5", None])
        key = (repo or "(none)", model or "(none)")
        day = at.astimezone(ZONE).date()
        month = day.month
        for column, (name, kind) in kinds.items():
            n = rng.randint(1, 900)
            sums[month, key][column] += n
            if column == USD:
                rows.append(cost(at, n / 100, repo=repo, model=model))
                if month == 3:
                    per_day[day] += n
            else:
                rows.append(metric(name, at, n, repo=repo, model=model, kind=kind))
        asked = event("api_request", at, {}, repo=repo)
        asked.model = model
        rows.append(asked)
        sums[month, key][REQUEST] += 1
    await insert(db, *rows)

    def total(month: int, column: int) -> int:
        return sum(cells[column] for (m, _), cells in sums.items() if m == month)

    report = await _get(client, "/report/2027-03")
    cents = total(3, USD)
    assert _exact(report, "spend") == pytest.approx(cents / 100)
    for label, column in (
        ("requests", REQUEST),
        ("sessions", SESSION),
        ("lines added", ADDED),
        ("lines removed", REMOVED),
        ("commits", COMMIT),
    ):
        assert _exact(report, label) == total(3, column), label
    types = (INPUT, OUTPUT, READ, WRITE)
    assert _exact(report, "tokens") == sum(total(3, c) for c in types)
    assert _exact(report, "per session") == pytest.approx(
        cents / 100 / total(3, SESSION)
    )
    prompt = total(3, READ) + total(3, INPUT) + total(3, WRITE)
    assert _exact(report, "cache hit rate") == pytest.approx(
        100 * total(3, READ) / prompt
    )
    before = total(2, USD)
    assert _change((cents - before) / before * 100) in _card(report, "spend")
    best = sorted(per_day, key=lambda d: (-per_day[d], d))[:5]
    assert _bars(report, "busiest days") == [
        (
            f"{d:%a} {d:%b} {d.day}",
            f"${per_day[d] / 100:,.2f}",
            f"{per_day[d] / cents * 100:.0f}%",
        )
        for d in best
    ]
    for d, n in per_day.items():
        assert f"<title>{d:%a} {d:%b} {d.day}: ${n / 100:,.2f}</title>" in report

    params = {"range": "custom", "from": "2027-03-01", "to": "2027-03-31"}
    if then:
        params["then"] = then
    want: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for (month, (repo_name, model_name)), cells in sums.items():
        if month == 3:
            row = f"{repo_name} · {model_name}" if then else repo_name
            for column, n in cells.items():
                want[row][column] += n
    got = dict(_rows(await _get(client, "/breakdowns", **params)))
    assert len(got) == len(want) == (9 if then else 3)
    for row, cells in want.items():
        assert got[row][USD] == f"${cells[USD] / 100:,.2f}"
        for column in (*types, SESSION, REQUEST, ADDED, REMOVED, COMMIT):
            assert got[row][column] == _compact(cells[column]), (row, column)
    if not then:
        assert _bars(report, "top repos") == [
            (row, got[row][USD], f"{want[row][USD] / cents * 100:.0f}%")
            for row in sorted(want, key=lambda r: -want[r][USD])
        ]


# ── 5. What one export or one URL costs ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "names", [100, 50_000, 200_000], ids=["control-100", "50000", "200000"]
)
@pytest.mark.parametrize("path", ["/breakdowns", "/report/2026-12"])
async def test_the_requests_held_for_a_day_are_bounded(
    client: httpx.AsyncClient, db: AsyncSession, path: str, names: int
) -> None:
    """The events of one export (at most 50,000), or four, each its own repo, on a day with one point of
    spend. The page is opened twice: the second time everything is held."""
    at = chicago(2026, 12, 19)
    await insert(db, cost(at, 1.0, repo="luxpm", model=OPUS))
    await db.execute(
        text(
            """
            INSERT INTO claude_event (time, name, repository, attributes, series_key)
            SELECT CAST(:at AS timestamptz), 'api_request', 'r' || n, '{}', md5('e' || n)
            FROM generate_series(1, :names) n
            """
        ),
        {"at": at, "names": names},
    )
    for _ in range(2):  # the second view is served from what is held
        html = await _get(client, path)
        assert _exact(html, "requests") == names
    (counts,) = bd.breakdowns_core_service._held.values()
    assert len(counts.facts) <= history.DAY_FACTS_MAX
    repos = {f.tags[0] for f in counts.facts}
    assert (history.REST_LABEL in repos) is (names > history.DAY_FACTS_MAX)


async def _crowd(db: AsyncSession, at: datetime, metrics: int, requests: int) -> None:
    """Points of a cent and requests, one per name: each a repo of its own, and one of 3,000 values
    in every other dimension, the points and the requests naming none alike."""
    await db.execute(
        text(
            """
            INSERT INTO claude_metric
                (time, name, value, repository, host_name, model, attributes, series_key)
            SELECT CAST(:at AS timestamptz), 'claude_code.cost.usage', 0.01, 'p' || n,
                   'ph' || n % 2957, 'pm' || n % 2953, jsonb_build_object(
                       'user.email', :of || 'u' || n % 2999, 'effort', :of || 'e' || n % 2971,
                       'skill.name', :of || 's' || n % 2969,
                       'mcp_server.name', :of || 'm' || n % 2963), md5('p' || n)
            FROM generate_series(1, :names) n
            """
        ),
        {"at": at, "names": metrics, "of": "p"},
    )
    await db.execute(
        text(
            """
            INSERT INTO claude_event
                (time, name, repository, host_name, model, attributes, series_key)
            SELECT CAST(:at AS timestamptz), 'api_request', 'q' || n, 'qh' || n % 2957,
                   'qm' || n % 2953, jsonb_build_object(
                       'user.email', :of || 'u' || n % 2999, 'effort', :of || 'e' || n % 2971,
                       'skill.name', :of || 's' || n % 2969,
                       'mcp_server.name', :of || 'm' || n % 2963), md5('q' || n)
            FROM generate_series(1, :names) n
            """
        ),
        {"at": at, "names": requests, "of": "q"},
    )


@pytest.mark.parametrize(
    ("metrics", "requests"),
    [(100, 100), (20_000, 100), (100, 20_000), (20_000, 20_000)],
    ids=["control", "points", "requests", "both"],
)
async def test_a_crowded_day_keeps_its_telling_names_and_every_total(
    db: AsyncSession, clock: Clock, metrics: int, requests: int
) -> None:
    """One repo with the day's spend, sessions and a few requests, among names in every dimension
    at once: its row is whole, on both sides, and nothing is lost from the totals."""
    at = chicago(2026, 12, 19)
    asked_for = [
        event("api_request", at, {"query_source": "repl_main_thread"}, repo="luxpm")
        for _ in range(9)
    ]
    for request in asked_for:
        request.model = OPUS
    await insert(
        db,
        cost(at, 50.0, repo="luxpm", model=OPUS, query_source="main"),
        *(metric(SESSIONS, at, 1, repo="luxpm") for _ in range(7)),
        *asked_for,
        event("api_request", at),  # a request with no tag at all
    )
    await _crowd(db, at, metrics, requests)
    day = Period(first=date(2026, 12, 19), last=date(2026, 12, 19))
    read = await history.history_core_service.facts(day, clock.now)
    asked = await bd.breakdowns_core_service.requests(day, clock.now)
    facts, counts = bd.same_names(read, asked)
    assert counts is not None
    crowded = max(metrics, requests) > history.DAY_FACTS_MAX
    assert len(facts.days[day.first]) <= history.DAY_FACTS_MAX
    assert len(counts.facts) <= history.DAY_FACTS_MAX
    total = history.totals(facts, day, {})
    assert total.usd == pytest.approx(50 + metrics / 100) and total.sessions == 7
    assert bd.total_requests(counts.facts, day) == requests + 10
    for n, dimension in enumerate(HistoryDimension):
        points = {f.tags[n] for f in facts.days[day.first]}
        named = {f.tags[n] for f in counts.facts}
        assert ({history.REST_LABEL} <= points | named) is (
            crowded and dimension is not HistoryDimension.SOURCE
        )
        by = {
            row.value: row
            for row in bd.rows(facts, day, day, {}, dimension, None, counts.facts)
        }
        assert sum(r.requests or 0 for r in by.values()) == requests + 10
        assert sum(r.measures.usd or 0 for r in by.values()) == pytest.approx(
            total.usd or 0
        )
        if dimension is HistoryDimension.REPO:
            mine = by["luxpm"]
            assert (mine.measures.usd, mine.measures.sessions, mine.requests) == (
                50.0,
                7,
                9,
            )
        if dimension is HistoryDimension.SOURCE:
            assert by["main"].requests == 9
    main = {HistoryDimension.SOURCE: ("main",), HistoryDimension.MODEL: (OPUS,)}
    assert history.totals(facts, day, main).usd == 50.0


async def test_each_side_of_a_crowded_day_is_named_by_the_others_set() -> None:
    """Two reads of a day at different times keep different names: a name either side folded is
    folded in both."""
    day = date(2026, 12, 19)
    none = "(none)"

    def tags(repo: str) -> tuple[str, ...]:
        return (repo, *[none] * 7)

    def kept(*repos: str) -> tuple[frozenset[str], ...]:
        return (frozenset({*repos, none}), *[frozenset({none})] * 7)

    at = chicago(2026, 12, 19)
    facts = HistoryFacts(
        days={
            day: [
                DayFact(day=day, tags=tags(r), measures=Measures(usd=usd))
                for r, usd in (("a", 1.0), ("b", 2.0), (history.REST_LABEL, 4.0))
            ]
        },
        read_at=at,
        names={day: kept("a", "b")},
    )
    counts = RequestCounts(
        [
            RequestFact(day=day, tags=tags(r), n=n)
            for r, n in (("a", 1), ("c", 2), (history.REST_LABEL, 4))
        ],
        at,
        stale=False,
        names={day: kept("a", "c")},
    )
    mine, theirs = bd.same_names(facts, counts)
    assert {f.tags[0]: f.measures.usd for f in mine.days[day]} == {
        "a": 1.0,
        history.REST_LABEL: 6.0,
    }
    assert theirs is not None
    period = Period(first=day, last=day)
    assert bd.request_counts(theirs.facts, period, {}, HistoryDimension.REPO, None) == {
        ("a", None): 1,
        (history.REST_LABEL, None): 6,
    }


@pytest.mark.parametrize("letter", ["x", "\U0001f600"], ids=["control-ascii", "emoji"])
async def test_a_page_of_filters_is_bounded_in_bytes(
    client: httpx.AsyncClient, db: AsyncSession, letter: str
) -> None:
    """200 rows, each with a link that carries every filter."""
    names = [f"{n:02}" + letter * 10 for n in range(20)]
    await insert(
        db,
        *(
            cost(
                chicago(2026, 12, 19),
                1.0,
                repo=f"r{n}",
                host=names[0],
                model=names[0],
                query_source=names[0],
                effort=names[0],
            )
            for n in range(200)
        ),
    )
    params = [("range", "7d")] + [
        (d, name) for d in ("host", "model", "source", "effort") for name in names
    ]
    r = await client.get("/breakdowns", params=params)
    assert r.status_code == 200 and len(_rows(r.text)) == 200
    assert len(str(r.request.url)) < 60_000
    assert len(r.content) < 2_000_000, f"{len(r.content):,} bytes"
