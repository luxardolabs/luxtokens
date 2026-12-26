"""/breakdowns and /report against the store: the requests column, a name's link, a period against
one the data covers in part, and what one export or one link can make the page cost."""

import asyncio
import random
import re
import time
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from html import unescape
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
import uvicorn
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.otlp_types import AttributeValue
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric
from app.services.core import breakdowns_core_service as bd
from app.services.core import history_core_service as history
from app.services.views import breakdowns_view_service as bd_view
from app.services.views import report_view_service as report_view
from app.services.views import trends_view_service as trends
from app.web.template_filters import change_pct, usd
from tests.conftest import signed_in_client
from tests.store_rows import cost, event, insert
from tests.test_otlp_ingest import METRICS, PROTOBUF, auth, cost_export

# 14:00 in Chicago (CST) on Thursday 2026-12-03.
NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)
YESTERDAY = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
OPUS = "claude-opus-5-5"
# The rows docs/user-guide/breakdowns.md says the table draws.
TABLE_ROWS = 200


class Clock:
    def __init__(self) -> None:
        self.now = NOW


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """The pages' clock, over a history and request counts that have read nothing yet."""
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


def _table(html: str) -> dict[str, list[str]]:
    """The table's rows by name: the cells after it (spend, change, tokens, input, output, cache
    read, cache write, sessions, requests, ...)."""
    table = html.split('class="rows breakdown-rows"')[1].split("</ul>")[0]
    out = {}
    for row in table.split('<li class="row">')[1:]:
        cells = [unescape(c) for c in re.findall(r">([^<]+)<", row)]
        out[cells[0]] = cells[1:]
    return out


def _spend_card(html: str) -> str:
    found = re.search(r"\$[\d,.]+", html.split('class="cards"')[1])
    assert found
    return found.group(0)


# ── The requests column ──────────────────────────────────────────────────────────────────────


async def _usage_as_claude_code_names_it(db: AsyncSession) -> None:
    """Eight requests. The metrics name the source `main`, `subagent` or `auxiliary`, the
    requests' events `repl_main_thread`, `agent:...` or the auxiliary job's own name."""
    sources = (
        "repl_main_thread",
        "repl_main_thread",
        "repl_main_thread:outputStyle:custom",
        "agent",
        "agent:custom:Explore",
        "compact",
        "agent_summary",
        None,
    )

    def request(source: str | None) -> dict[str, AttributeValue]:
        return {} if source is None else {"query_source": source}

    await insert(
        db,
        cost(YESTERDAY, 5.0, repo="luxpm", query_source="main"),
        cost(YESTERDAY, 2.0, repo="luxpm", query_source="subagent"),
        cost(YESTERDAY, 1.0, repo="luxpm", query_source="auxiliary"),
        cost(YESTERDAY, 0.5, repo="luxpm"),
        *(event("api_request", YESTERDAY, request(s), repo="luxpm") for s in sources),
    )


@pytest.mark.parametrize(
    ("by", "want"),
    [
        ("repo", {"luxpm": "8"}),
        ("source", {"main": "3", "subagent": "2", "auxiliary": "2", "(none)": "1"}),
    ],
    ids=["control-repo", "source"],
)
async def test_each_rows_requests_are_the_stores(
    client: httpx.AsyncClient, db: AsyncSession, by: str, want: dict[str, str]
) -> None:
    await _usage_as_claude_code_names_it(db)
    html = (await client.get("/breakdowns", params={"range": "7d", "by": by})).text
    assert {name: cells[8] for name, cells in _table(html).items()} == want


@pytest.mark.parametrize(
    ("params", "want"),
    [
        ({"repo": "luxpm"}, "8"),
        ({"source": "main"}, "3"),
        ({"source": "subagent"}, "2"),
        ({"source": "auxiliary"}, "2"),
        ({"source": "(none)"}, "1"),
    ],
    ids=["control-repo", "main", "subagent", "auxiliary", "none"],
)
async def test_a_filters_requests_are_the_stores(
    client: httpx.AsyncClient, db: AsyncSession, params: dict[str, str], want: str
) -> None:
    await _usage_as_claude_code_names_it(db)
    html = (await client.get("/breakdowns", params={"range": "7d", **params})).text
    assert [cells[8] for cells in _table(html).values()] == [want]


# ── A name's link ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("length", [200, 201], ids=["control-200", "201"])
@pytest.mark.parametrize("page", ["/breakdowns?range=7d", "/report/2026-12"])
async def test_a_names_link_shows_that_names_spend(
    client: httpx.AsyncClient, db: AsyncSession, page: str, length: int
) -> None:
    name = "r" * length
    await insert(
        db,
        cost(YESTERDAY, 5.0, repo=name, model=OPUS),
        cost(YESTERDAY, 60.0, repo="luxpm", model=OPUS),
    )
    html = (await client.get(page)).text
    assert _spend_card(html) == "$65.00"
    links = [unescape(h) for h in re.findall(r'href="([^"]*)"', html)]
    named = [h for h in links if parse_qs(urlsplit(h).query).get("repo") == [name]]
    if length > 200:  # Drawn, with no link: a filter this long is dropped.
        assert name in html and not named
        return
    opened = (await client.get(named[-1])).text
    assert _spend_card(opened) == "$5.00"


# ── The period before, partly covered ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("today", "page"),
    [
        (date(2027, 1, 31), "/report/2027-01"),
        (date(2026, 12, 31), "/report/2026-12"),
        (date(2026, 12, 31), "/breakdowns?range=mtd"),
    ],
    ids=["control-whole-december", "report", "breakdowns"],
)
async def test_a_steady_spend_is_no_rise_against_a_month_partly_covered(
    client: httpx.AsyncClient, db: AsyncSession, clock: Clock, today: date, page: str
) -> None:
    """$1 a day from Nov 20 2026, the first day with data. November holds 11 days of it."""
    clock.now = datetime(today.year, today.month, today.day, 20, tzinfo=UTC)
    first = datetime(2026, 11, 20, 21, tzinfo=UTC)
    days = (today - date(2026, 11, 20)).days
    await insert(
        db,
        *(
            cost(first + timedelta(days=n, hours=-2 if n else 0), 1.0, repo="luxpm")
            for n in range(days + 1)
        ),
    )
    html = (await client.get(page)).text
    assert _spend_card(html) == "$31.00"
    main = re.sub(r"<[^>]+>", " ", html.split('class="history page"')[1])
    said = "nothing to compare: the data starts Nov 20, 2026" in main
    rise = re.search(r"▲ \d+%", main)
    assert rise is None, f"{rise and rise.group(0)} of a steady spend"
    assert said is (today.month == 12)


# ── What the page costs ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("repos", [4, 20_000], ids=["control-4", "20000"])
async def test_one_export_does_not_make_the_page_unbounded(
    client: httpx.AsyncClient, repos: int
) -> None:
    """One export, as any holder of the intake's token sends it: `repos` repository names over
    four days (each under the history's 5,000 a day)."""
    export = cost_export(0.01, at=YESTERDAY)
    points = export.resource_metrics[0].scope_metrics[0].metrics[0].sum.data_points
    day = 86_400 * 10**9
    for n in range(1, repos):
        point = points.add()
        point.CopyFrom(points[0])
        point.time_unix_nano -= n % 4 * day
        point.start_time_unix_nano -= n % 4 * day
        next(
            a for a in point.attributes if a.key == "vcs.repository.name"
        ).value.string_value = f"r{n}"
    sent = await client.post(
        METRICS,
        content=export.SerializeToString(),
        headers={**auth(), "Content-Type": PROTOBUF},
    )
    assert sent.status_code == 200 and sent.content == b"", sent.content
    r = await client.get("/breakdowns")
    assert r.status_code == 200
    rows = r.text.count('<li class="row">')
    assert rows == min(repos, TABLE_ROWS + 1)
    assert len(r.content) < 1_000_000, f"{len(r.content):,} bytes, {rows:,} rows"


@pytest.mark.parametrize("then", [None, "model"], ids=["one", "pair"])
@pytest.mark.parametrize("sort", ["usd", "name"])
async def test_the_rows_past_the_cap_are_summed_in_one(
    client: httpx.AsyncClient, db: AsyncSession, then: str | None, sort: str
) -> None:
    """203 repos, r000 the largest at $203 down to r202 at $1, each with one request: 200 rows,
    then the three smallest as one row with no link. The shares are of all 203."""
    count = TABLE_ROWS + 3
    for n in range(count):
        repo = f"r{n:03d}"
        asked = event("api_request", YESTERDAY, {}, repo=repo)
        asked.model = OPUS
        await insert(
            db,
            cost(YESTERDAY, float(count - n), repo=repo, model=OPUS),
            asked,
        )
    params = {"range": "7d", "sort": sort} | ({"then": then} if then else {})
    html = (await client.get("/breakdowns", params=params)).text
    table = html.split('class="rows breakdown-rows"')[1].split("</ul>")[0]
    drawn = table.split('<li class="row">')[1:]
    assert len(drawn) == TABLE_ROWS + 1
    assert all("href=" in row for row in drawn[:-1])
    last = re.findall(r">([^<]+)<", drawn[-1])
    assert "href=" not in drawn[-1] and "<svg" not in drawn[-1]
    assert (last[0], last[1], last[9]) == ("3 more", "$6.00", "3")
    share = html.split("share of spend")[1].split("</section>")[0]
    assert "$20,706.00" in _spend_card(html) and "1%" in share


@pytest.mark.parametrize("length", [200, 201], ids=["control-200", "201"])
@pytest.mark.parametrize(
    "path",
    ["/breakdowns?range=7d&by=host&then=repo", "/trends?range=7d&measure=tokens"],
    ids=["pair", "token-table"],
)
async def test_a_name_too_long_to_filter_by_has_no_link(
    client: httpx.AsyncClient, db: AsyncSession, path: str, length: int
) -> None:
    name = "r" * length
    await insert(db, cost(YESTERDAY, 5.0, repo=name, host="host10"))
    html = (await client.get(path)).text
    assert name in html
    links = [unescape(h) for h in re.findall(r'href="([^"]*)"', html)]
    named = [h for h in links if parse_qs(urlsplit(h).query).get("repo") == [name]]
    assert bool(named) is (length == 200)


async def test_one_link_of_thousands_of_filters_does_not_hold_the_app(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The longest link the image's own HTTP server takes (64 KB), over this container's
    loopback: 6,500 repos as filters, against the same length of one repo again and again."""
    from app.main import app

    await insert(db, cost(YESTERDAY, 1.0, repo="luxpm"))
    await client.get("/breakdowns")
    cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_config=None)
    )
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]

    async def processor_seconds(distinct: bool) -> float:
        query = "&".join(f"repo={n if distinct else 0:04x}" for n in range(6_500))
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        before = time.process_time()
        writer.write(
            (
                f"GET /breakdowns?{query} HTTP/1.1\r\nHost: localhost\r\n"
                f"Cookie: {cookie}\r\nConnection: close\r\n\r\n"
            ).encode()
        )
        await writer.drain()
        answer = await reader.read()
        took = time.process_time() - before
        writer.close()
        assert answer.startswith(b"HTTP/1.1 200"), answer[:200]
        return took

    try:
        repeated = min([await processor_seconds(False) for _ in range(3)])
        distinct = min([await processor_seconds(True) for _ in range(3)])
    finally:
        server.should_exit = True
        await serving
    # Each value is compared with those before it, so the distinct ones cost about ten times
    # the repeated one.
    assert distinct < 60 * repeated, f"{distinct:.2f} s against {repeated:.2f} s"


# ── The figures against the store's sums, and odd names ──────────────────────────────────────


async def test_rows_are_the_stores_sums_across_dst(
    client: httpx.AsyncClient, db: AsyncSession, clock: Clock
) -> None:
    """Mar 8-21 2027 (spring forward on the 14th) against Feb 22 - Mar 7, points and requests at
    random instants, each summed here by its Chicago day."""
    clock.now = datetime(2027, 3, 25, 18, tzinfo=UTC)
    chicago = ZoneInfo("America/Chicago")
    rng = random.Random(7)
    spent: dict[tuple[str, bool], int] = {}
    asked: dict[str, int] = {}
    rows: list[ClaudeMetric | ClaudeEvent] = []
    start = datetime(2027, 2, 20, tzinfo=UTC)
    instants = [start + timedelta(minutes=rng.randrange(33 * 1440)) for _ in range(600)]
    instants += [
        datetime(2027, 3, 8, 5, 59, tzinfo=UTC),  # Mar 7, 23:59 CST
        datetime(2027, 3, 8, 6, 0, tzinfo=UTC),  # Mar 8, 00:00 CST
        datetime(2027, 3, 22, 4, 59, tzinfo=UTC),  # Mar 21, 23:59 CDT
        datetime(2027, 3, 22, 5, 0, tzinfo=UTC),  # Mar 22, 00:00 CDT
    ]
    for at in instants:
        repo = rng.choice(["luxpm", "luxwx", None])
        cents = rng.randint(1, 900)
        rows.append(cost(at, cents / 100, repo=repo))
        rows.append(event("api_request", at, {}, repo=repo))
        day, name = at.astimezone(chicago).date(), repo or "(none)"
        if date(2027, 3, 8) <= day <= date(2027, 3, 21):
            spent[name, True] = spent.get((name, True), 0) + cents
            asked[name] = asked.get(name, 0) + 1
        elif date(2027, 2, 22) <= day <= date(2027, 3, 7):
            spent[name, False] = spent.get((name, False), 0) + cents
    await insert(db, *rows)
    html = (
        await client.get(
            "/breakdowns",
            params={"range": "custom", "from": "2027-03-08", "to": "2027-03-21"},
        )
    ).text
    want = {}
    for name in asked:
        now, before = spent[name, True], spent[name, False]
        want[name] = (
            usd(now / 100),
            change_pct((now - before) / before * 100),
            str(asked[name]),
        )
    got = {n: (c[0], c[1], c[8]) for n, c in _table(html).items()}
    assert len(want) == 3 and got == want


@pytest.mark.parametrize(
    "name",
    [
        " ",
        "a&repo=b",
        "a+b c%20",
        "x\ny",
        "\u202eevil",
        "(none)",
        "'\"><svg onload=1>",
        "é",
    ],
)
async def test_an_odd_name_drills_to_itself(
    client: httpx.AsyncClient, db: AsyncSession, name: str
) -> None:
    await insert(
        db, cost(YESTERDAY, 5.0, repo=name), cost(YESTERDAY, 60.0, repo="luxpm")
    )
    html = (await client.get("/breakdowns", params={"range": "7d"})).text
    assert "<svg onload" not in html
    table = html.split('class="rows breakdown-rows"')[1].split("</ul>")[0]
    links = [unescape(h) for h in re.findall(r'class="clip" href="([^"]*)"', table)]
    named = [h for h in links if parse_qs(urlsplit(h).query)["repo"] == [name]]
    assert len(named) == 1
    assert _spend_card((await client.get(named[0])).text) == "$5.00"


@pytest.mark.parametrize(
    "path",
    [
        "/breakdowns?range=custom&from=0001-01-01&to=0001-01-01",
        "/breakdowns?range=custom&from=9999-12-31&to=9999-12-31",
        "/breakdowns?range=custom&from=9999-12-31",
        "/breakdowns?range=custom",
        "/breakdowns?by=user&then=user&sort=requests&repo=%00",
        "/breakdowns?repo=%ff%fe&then=",
        "/report/2026-01",
    ],
)
async def test_an_edge_choice_is_a_page(
    client: httpx.AsyncClient, db: AsyncSession, path: str
) -> None:
    await insert(db, cost(YESTERDAY, 1.0, repo="luxpm"))
    assert (await client.get(path)).status_code == 200
