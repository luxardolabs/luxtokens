"""Today's latency per model, tool activity, hook time per session and code output per repo:
read once per day read beside the cache figures, each section blanked alone when its query fails.
Each case has a control."""

from collections.abc import AsyncIterator, Mapping

import httpx
import pytest
from influxdb_client.client.exceptions import InfluxDBError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import Row
from app.services.core import insights_core_service as insights
from app.services.core import usage_core_service as core
from app.services.views.dashboard_view_service import TOOLS_SHOWN
from tests.canned_rows import seed
from tests.conftest import (
    FakeReader,
    answer_once,
    signed_in_client,
    snapshot_with,
    use_reader,
)
from tests.markup import elements

OPUS = "claude-opus-5-5"
HAIKU = "claude-haiku-5-5"
LINES = "claude_code.lines_of_code.count"
COMMITS = "claude_code.commit.count"


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


def _timing(model: str, ttft: float, took: float) -> Row:
    """One request's row from Q_CACHE's latency yield."""
    return {"result": core.LATENCY_YIELD, "model": model, "ttft": ttft, "took": took}


def _cache_row(read: int) -> Row:
    return {
        "result": "cache",
        "model": OPUS,
        "tier": "short",
        "input": 0,
        "read": read,
        "w5": 0,
        "w1": 0,
    }


# --- latency ------------------------------------------------------------------------------


async def test_latency_is_the_typical_and_worst_time_per_model(
    reader: FakeReader,
) -> None:
    # 20 opus requests, first token at 100..2000 ms, whole request at 1..20 s.
    opus = [_timing(OPUS, 100.0 * i, 1000.0 * i) for i in range(1, 21)]
    snap = await snapshot_with(
        reader, {core.Q_CACHE: answer_once([*opus, _timing(HAIKU, 300.0, 900.0)])}
    )
    assert snap.latency is not None
    first, second = snap.latency
    assert (first.model, first.requests) == (OPUS, 20)  # the busiest model first
    assert first.ttft_ms is not None and first.took_ms is not None
    # Nearest rank: p50 of 20 is the 10th, p95 the 19th.
    assert (first.ttft_ms.p50, first.ttft_ms.p95) == (1000, 1900)
    assert (first.took_ms.p50, first.took_ms.p95) == (10000, 19000)
    assert second.model == HAIKU and second.ttft_ms is not None
    assert (second.ttft_ms.p50, second.ttft_ms.p95) == (300, 300)


async def test_latency_rows_never_count_as_cache_rows(reader: FakeReader) -> None:
    snap = await snapshot_with(
        reader,
        {core.Q_CACHE: answer_once([_cache_row(5), _timing(HAIKU, 500.0, 900.0)])},
    )
    # A haiku timing row read as a cache row would add a haiku row with 0 read.
    assert snap.cache is not None and [(c.model, c.read) for c in snap.cache] == [
        (OPUS, 5)
    ]


async def test_an_unreported_time_is_left_out_never_counted_as_zero(
    reader: FakeReader,
) -> None:
    # Q_CACHE sends -1 for a time the request did not report; a dirty value is no time either.
    rows = [
        _timing(OPUS, 800.0, 4000.0),
        _timing(OPUS, -1.0, 2000.0),
        {"result": core.LATENCY_YIELD, "model": OPUS, "ttft": "fast", "took": None},
    ]
    snap = await snapshot_with(reader, {core.Q_CACHE: answer_once(rows)})
    assert snap.latency is not None
    (opus,) = snap.latency
    assert opus.ttft_ms is not None and opus.ttft_ms.p50 == 800  # never 0 or -1
    assert opus.took_ms is not None and (opus.took_ms.p50, opus.took_ms.p95) == (
        2000,
        4000,
    )
    assert opus.requests == 2


async def test_control_a_model_with_no_time_at_all_shows_dashes(
    reader: FakeReader,
) -> None:
    snap = await snapshot_with(
        reader, {core.Q_CACHE: answer_once([_timing(HAIKU, -1.0, -1.0)])}
    )
    assert snap.latency is not None
    (haiku,) = snap.latency
    assert (haiku.requests, haiku.ttft_ms, haiku.took_ms) == (0, None, None)


# --- tools --------------------------------------------------------------------------------


def _tool(name: str, **counts: int) -> Row:
    base = {"decided": 0, "rejected": 0, "ran": 0, "failed": 0, "ms": 0, "slowest": 0}
    return {"tool": name, **base, **counts}


async def test_each_tools_slices_add_up_and_its_slowest_run_is_the_slowest_of_them(
    reader: FakeReader,
) -> None:
    def slices(params: Mapping[str, object]) -> list[Row]:
        # Every slice of the day answers the same: two slices, so everything doubles.
        return [
            _tool(
                "Bash", decided=10, rejected=1, ran=9, failed=3, ms=9000, slowest=4000
            ),
            _tool("Read", decided=50, ran=50, ms=1000, slowest=90),
        ]

    reader.answer(core.Q_TOOLS, [])
    snap = await snapshot_with(reader, {core.Q_TOOLS: slices})
    assert snap.tools is not None
    bash, read = snap.tools  # the most run time first
    assert (bash.tool, bash.decided, bash.rejected, bash.ran, bash.failed) == (
        "Bash",
        20,
        2,
        18,
        6,
    )
    assert (bash.ms, bash.slowest_ms) == (
        18000,
        4000,
    )  # the slowest is a max, not a sum
    assert (read.tool, read.ms) == ("Read", 2000)


async def test_a_dirty_tool_count_shows_as_unknown_never_a_smaller_figure(
    reader: FakeReader,
) -> None:
    rows = [_tool("Bash", ran=4, ms=800, slowest=300)]
    dirty = [{**_tool("Bash"), "ran": "many", "slowest": float("nan")}]
    snap = await snapshot_with(reader, {core.Q_TOOLS: answer_once([*rows, *dirty])})
    assert snap.tools is not None
    (bash,) = snap.tools
    assert (bash.ran, bash.slowest_ms, bash.ms) == (None, None, 800)


async def test_the_tools_section_shows_rates_and_the_top_tools(
    client: httpx.AsyncClient, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(reader)
    monkeypatch.setattr(insights, "store", reader)
    tools = [
        _tool("Bash", decided=10, rejected=2, ran=8, failed=2, ms=16000, slowest=9000)
    ] + [_tool(f"T{i}", ran=1, ms=10 - i, slowest=10 - i) for i in range(TOOLS_SHOWN)]
    reader.answer(core.Q_TOOLS, answer_once(tools))
    # Today's raw runs: a typical Bash run 1.5 s, a slow one 7 s.
    reader.answer(
        insights.TODAY_TIMINGS,
        [{"name": "tool_result", "item": "Bash", "n": 8, "p50": 1500.0, "p90": 7000.0}],
    )
    r = await client.get("/", params={"detail": "tools"})
    assert '<ul class="rows tools">' in r.text
    # 8 runs, 2 failed (25%), 2 rejected, 1.5s typical, 7.0s slow, 9.0s the slowest on hover.
    # 8 runs is under the failure threshold's minimum, so 25% is not red.
    assert (
        '<span class="clip">Bash</span><span class="num">8</span>'
        '<span class="num dim">2</span><span class="num dim">25%</span>'
        '<span class="num">1.5s</span><span class="num dim" title="slowest 9.0s">7.0s</span>'
    ) in r.text
    shown = [f">T{i}<" in r.text for i in range(TOOLS_SHOWN)]
    assert shown == [True] * (TOOLS_SHOWN - 1) + [False]  # only the top TOOLS_SHOWN


async def test_a_tool_never_run_has_no_rate_and_no_average(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    # Asked about and rejected every time: nothing ran, so nothing to divide by.
    reader.answer(core.Q_TOOLS, answer_once([_tool("Write", decided=3, rejected=3)]))
    r = await client.get("/", params={"detail": "tools"})
    assert (
        '<span class="clip">Write</span><span class="num">0</span>'
        '<span class="num dim">3</span><span class="num dim">–</span>'
        '<span class="num">–</span><span class="num dim" title="slowest 0ms">–</span>'
    ) in r.text


# --- hooks --------------------------------------------------------------------------------


async def test_each_active_session_shows_the_time_its_hooks_took_today(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)  # one active session, "s1"
    reader.answer(
        core.Q_HOOKS,
        answer_once(
            [
                {"session": "s1", "runs": 40, "ms": 61_000},
                {"session": "other", "runs": 10, "ms": 2_000},
            ]
        ),
    )
    r = await client.get("/")
    assert '<span class="num wide">hooks</span>' in r.text
    assert (
        '<span class="num dim wide">1.0m</span><span class="num">$3.00</span>' in r.text
    )
    assert "hooks today 1.1m over 50 runs" in r.text


async def test_control_a_session_with_no_hook_today_shows_zero(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    reader.answer(core.Q_HOOKS, answer_once([{"session": "other", "runs": 1, "ms": 5}]))
    r = await client.get("/")
    assert (
        '<span class="num dim wide">0ms</span><span class="num">$3.00</span>' in r.text
    )


# --- one query failing blanks only its own sections ----------------------------------------


class FailingReader(FakeReader):
    """Fails every slice of one query, as the production InfluxDB does for a row Flux cannot parse."""

    def __init__(self, failing: str) -> None:
        super().__init__()
        self.failing = failing

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux == self.failing:
            raise InfluxDBError(message="runtime error: map: failed to evaluate")
        return await super().query(flux, params)


@pytest.fixture
def failing(monkeypatch: pytest.MonkeyPatch) -> FailingReader:
    fake = FailingReader("")
    use_reader(monkeypatch, fake)
    seed(fake)
    fake.answer(core.Q_CACHE, answer_once([_cache_row(5), _timing(OPUS, 500.0, 900.0)]))
    fake.answer(core.Q_TOOLS, answer_once([_tool("Bash", ran=1, ms=10, slowest=10)]))
    fake.answer(core.Q_HOOKS, answer_once([{"session": "s1", "runs": 1, "ms": 5}]))
    return fake


async def _pages(client: httpx.AsyncClient) -> str:
    """The page under each detail table, one after another: every section, each once."""
    return "".join(
        [(await client.get("/", params={"detail": d})).text for d in DETAILS]
    )


DETAILS = ("cache", "latency", "tools", "code")
UNAVAILABLE = {
    "cache": "cache figures unavailable right now",
    "latency": "speed figures unavailable right now",
    "tools": "tool figures unavailable right now",
    "hooks": "hook figures unavailable right now",
}


@pytest.mark.parametrize(
    ("query", "blank"),
    [
        (core.Q_TOOLS, ("tools",)),
        (core.Q_HOOKS, ("hooks",)),
        (core.Q_CACHE, ("cache", "latency")),
    ],
)
async def test_a_failing_query_blanks_only_the_sections_it_feeds(
    client: httpx.AsyncClient,
    failing: FailingReader,
    query: str,
    blank: tuple[str, ...],
) -> None:
    failing.failing = query
    r = await client.get("/")
    assert r.status_code == 200 and "$12.50" in r.text  # the rest of the page stands
    pages = await _pages(client)
    for section, unavailable in UNAVAILABLE.items():
        assert (unavailable in pages) == (section in blank), section


async def test_control_every_query_answering_shows_every_section(
    client: httpx.AsyncClient, failing: FailingReader
) -> None:
    pages = await _pages(client)
    assert "unavailable right now" not in pages
    for table in ("cache", "latency", "tools", "code"):
        assert f'<ul class="rows {table}">' in pages, table
    assert "hooks today 5ms over 1 runs" in pages


# --- the detail toggle ----------------------------------------------------------------------


@pytest.mark.parametrize("detail", DETAILS)
async def test_the_toggle_shows_one_detail_table_and_keeps_the_breakdown(
    client: httpx.AsyncClient, failing: FailingReader, detail: str
) -> None:
    r = await client.get("/panel", params={"by": "model", "detail": detail})
    assert r.status_code == 200
    shown = [d for d in DETAILS if f'<ul class="rows {d}">' in r.text]
    assert shown == [detail]
    # The refresh keeps every choice (the host span at its 6h default); each detail button keeps
    # the breakdown, and back.
    q = "&amp;span=6h&amp;sort=name"
    assert f'hx-get="/panel?by=model&amp;detail={detail}{q}" hx-trigger' in r.text
    for d in DETAILS:
        assert f'hx-get="/panel?by=model&amp;detail={d}{q}"' in r.text
    assert f'hx-get="/panel?by=repo&amp;detail={detail}{q}"' in r.text
    # The detail shown is the one button of its row that is marked.
    row = [b for b in elements(r.text, "button") if b.attrs["id"].startswith("detail-")]
    assert len(row) == len(DETAILS)
    marked = [b.attrs["hx-get"] for b in row if "on" in b.classes]
    assert marked == [f"/panel?by=model&detail={detail}&span=6h&sort=name"]


async def test_control_no_detail_given_shows_the_cache(
    client: httpx.AsyncClient, failing: FailingReader
) -> None:
    r = await client.get("/panel", params={"by": "repo"})
    assert (
        '<ul class="rows cache">' in r.text and '<ul class="rows tools">' not in r.text
    )


async def test_an_unknown_detail_is_refused(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    r = await client.get("/panel", params={"by": "repo", "detail": "prompts"})
    assert r.status_code == 422


async def test_the_three_day_queries_share_one_bound_on_queries_at_once(
    reader: FakeReader,
) -> None:
    """Each slice of each query is sent once per read."""
    snap = await snapshot_with(reader, {})
    assert snap.latency == [] and snap.tools == [] and snap.hooks is not None
    day = [s for s in reader.sent if s in ("cache", "tools", "hooks")]
    assert sorted(day) == ["cache"] * 2 + ["hooks"] * 2 + ["tools"] * 2  # two slices


# --- code output per repo -----------------------------------------------------------------


def _lines(repo: str | None, added: float, removed: float, commits: float) -> list[Row]:
    tag = {} if repo is None else {"vcs.repository.name": repo}
    return [
        {"_measurement": LINES, "type": "added", "_value": added, **tag},
        {"_measurement": LINES, "type": "removed", "_value": removed, **tag},
        {"_measurement": COMMITS, "_value": commits, **tag},
    ]


async def test_code_output_is_listed_per_repo_and_added_up_in_the_footer(
    reader: FakeReader,
) -> None:
    rows = [
        *_lines("luxpm", 100, 20, 2),
        *_lines("luxtokens", 900, 300, 5),
        *_lines(None, 10, 0, 1),
        {"_measurement": "claude_code.session.count", "_value": 3},
    ]
    snap = await snapshot_with(reader, {core.Q_ACTIVITY: rows})
    assert [(c.repo, c.lines_added, c.lines_removed, c.commits) for c in snap.code] == [
        ("luxtokens", 900, 300, 5),
        ("luxpm", 100, 20, 2),
        ("(none)", 10, 0, 1),
    ]
    a = snap.activity
    assert (a.lines_added, a.lines_removed, a.commits, a.sessions) == (1010, 320, 8, 3)


async def test_a_repo_with_a_dirty_count_shows_it_unknown_and_sorts_last(
    reader: FakeReader,
) -> None:
    rows = [*_lines("good", 5, 1, 1), *_lines("dirty", float("inf"), 2, 1)]
    snap = await snapshot_with(reader, {core.Q_ACTIVITY: rows})
    assert [(c.repo, c.lines_added) for c in snap.code] == [
        ("good", 5),
        ("dirty", None),
    ]
    assert snap.activity.lines_added is None  # the footer total is unknown too


async def test_the_code_section_renders_signed_counts(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    reader.answer(core.Q_ACTIVITY, _lines("luxtokens", 1200, 340, 4))
    r = await client.get("/", params={"detail": "code"})
    assert (
        '<span class="clip">luxtokens</span><span class="num">+1.2k</span>'
        '<span class="num dim">−340</span><span class="num">4</span>'
    ) in r.text
    assert "+1.2k −340 lines · 4 commits" in r.text


async def test_control_an_unknown_line_count_is_a_bare_dash(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    reader.answer(core.Q_ACTIVITY, _lines("luxtokens", float("nan"), 340, 4))
    r = await client.get("/", params={"detail": "code"})
    assert '<span class="num">–</span><span class="num dim">−340</span>' in r.text
    assert "– −340 lines" in r.text and "+–" not in r.text


async def test_the_footer_says_the_sessions_were_started_today(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    reader.answer(
        core.Q_ACTIVITY, [{"_measurement": "claude_code.session.count", "_value": 3}]
    )
    r = await client.get("/")
    assert "3 sessions started today" in r.text
