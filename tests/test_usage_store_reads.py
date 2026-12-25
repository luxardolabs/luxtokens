"""The usage reads of the store (usage_crud through usage_core_service's StoreReads): each answers
exactly the rows the page's parsers read, from rows inserted in the test's database.

Ranges are [start, stop): a point at `start` is in, one at `stop` is out. A missing or empty tag is
None (shown "(none)"). Event numbers are JSON numbers or strings that spell one; anything else is
absent."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.otlp_types import AttributeValue
from app.crud.usage_crud import window_ends
from app.models.enum_model import BreakdownDimension
from app.models.telemetry_model import ClaudeEvent
from app.services.core import usage_core_service as core
from app.services.core.usage_store_core_service import StoreRead, store
from tests.conftest import NOW, FakeReader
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

START = datetime(2026, 11, 20, 21, 0, tzinfo=UTC)
OPUS = "claude-opus-5-5"
HAIKU = "claude-haiku-5-5"


def _at(minutes: float) -> datetime:
    return START + timedelta(minutes=minutes)


async def _read(
    read: StoreRead, start: datetime = START, stop: datetime = NOW, **extra: object
) -> list[dict[str, object]]:
    return await store.query(read, {"start": start, "stop": stop, **extra})


def _event(name: str, minutes: float, **attrs: AttributeValue) -> ClaudeEvent:
    return event(name, _at(minutes), attrs)


# --- metric sums ------------------------------------------------------------------------------


async def test_a_total_is_the_sum_of_the_range_start_in_stop_out(
    db: AsyncSession,
) -> None:
    assert await _read(core.Q_TOTAL) == []  # no point: no row (a total of 0)
    await insert(
        db,
        cost(START, 1.25),
        cost(_at(30), 2.5),
        cost(NOW - timedelta(microseconds=1), 0.25),
        cost(START - timedelta(microseconds=1), 100.0),
        cost(NOW, 100.0),
        metric(TOKENS, _at(1), 1000.0, kind="input"),
    )
    assert await _read(core.Q_TOTAL) == [{"_value": 4.0}]


@pytest.mark.parametrize("dirty", [float("inf"), float("-inf"), float("nan"), 1.7e308])
async def test_a_point_that_is_no_figure_makes_its_sum_unknown(
    db: AsyncSession, dirty: float
) -> None:
    await insert(db, cost(_at(1), 1.0), cost(_at(2), dirty), cost(_at(3), dirty))
    (row,) = await _read(core.Q_TOTAL)
    value = row["_value"]
    assert isinstance(value, float) and value != value  # NaN


async def test_sums_group_by_column_and_attribute_tags_and_none_merges_empty(
    db: AsyncSession,
) -> None:
    await insert(
        db,
        cost(_at(1), 1.0, query_source="repl_main_thread", repo="luxpm"),
        cost(_at(2), 2.0, query_source="repl_main_thread", repo=""),
        cost(_at(3), 4.0, query_source="", repo="luxpm"),
        cost(_at(4), 8.0),
    )
    assert await _read(core.Q_SHARE) == [
        {"query_source": "repl_main_thread", "_value": 3.0},
        {"query_source": None, "_value": 12.0},
    ]
    assert await _read(core.Q_BREAKDOWN, tag="vcs.repository.name") == [
        {"vcs.repository.name": "luxpm", "_value": 5.0},
        {"vcs.repository.name": None, "_value": 10.0},
    ]


async def test_session_costs_keep_each_host_and_repo_combination(
    db: AsyncSession,
) -> None:
    await insert(
        db,
        cost(_at(1), 1.0, session="s1", host="host10"),
        cost(_at(2), 2.0, session="s1", host="host10", repo="luxpm"),
        cost(_at(3), 0.5, session="s1", host="host10", repo="luxpm"),
        cost(_at(4), 9.0, session="s2", host="host11"),
        cost(_at(5), 0.25),
    )
    keys = ("session.id", "host.name", "vcs.repository.name", "_value")
    assert [
        tuple(r[k] for k in keys)
        for r in await _read(core.Q_SESSION_COST, since=_at(1))
    ] == [
        ("s1", "host10", "luxpm", 2.5),
        ("s1", "host10", None, 1.0),
        ("s2", "host11", None, 9.0),
    ]


async def test_an_active_sessions_cost_reaches_back_before_it_was_active(
    db: AsyncSession,
) -> None:
    """`since` says which sessions are read, never how far back their cost is summed; each host
    and repo comes with when the session last sent from there."""
    await insert(
        db,
        cost(_at(1), 1.0, session="s1", host="host10"),
        cost(_at(9), 2.0, session="s1", host="host11"),
        cost(_at(2), 5.0, session="over", host="host10"),
        cost(_at(9), 0.5, session=""),
    )
    rows = await _read(core.Q_SESSION_COST, since=_at(5))
    keys = ("session.id", "host.name", "_value", "_time")
    assert [tuple(r[k] for k in keys) for r in rows] == [
        ("s1", "host10", 1.0, _at(1)),
        ("s1", "host11", 2.0, _at(9)),
    ]


async def test_tokens_and_activity_are_summed_by_type_and_repo(
    db: AsyncSession,
) -> None:
    await insert(
        db,
        metric(TOKENS, _at(1), 10.0, kind="input"),
        metric(TOKENS, _at(2), 5.0, kind="input"),
        metric(TOKENS, _at(2), 7.0, kind="output"),
        metric(LINES, _at(1), 3.0, kind="added", repo="luxpm"),
        metric(LINES, _at(2), 4.0, kind="added", repo="luxpm"),
        metric(LINES, _at(2), 1.0, kind="removed", repo="luxpm"),
        metric(LINES, _at(2), 6.0, kind="added"),
        metric(COMMITS, _at(3), 2.0, repo="luxpm"),
        metric(SESSIONS, _at(3), 1.0),
        cost(_at(3), 99.0),  # not activity
    )
    assert await _read(core.Q_TOKENS) == [
        {"type": "input", "_value": 15.0},
        {"type": "output", "_value": 7.0},
    ]
    keys = ("_measurement", "type", "vcs.repository.name", "_value")
    assert [tuple(r[k] for k in keys) for r in await _read(core.Q_ACTIVITY)] == [
        (COMMITS, None, "luxpm", 2.0),
        (LINES, "added", "luxpm", 7.0),
        (LINES, "added", None, 6.0),
        (LINES, "removed", "luxpm", 1.0),
        (SESSIONS, None, None, 1.0),
    ]


# --- the spend chart --------------------------------------------------------------------------


def test_windows_end_at_each_boundary_inside_the_range_then_at_its_stop() -> None:
    five = timedelta(minutes=5)
    start = datetime(2026, 11, 20, 20, 38, 30, tzinfo=UTC)
    stop = datetime(2026, 11, 20, 21, 2, 10, tzinfo=UTC)
    assert window_ends(start, stop, five) == [
        datetime(2026, 11, 20, 20, 40, tzinfo=UTC),
        datetime(2026, 11, 20, 20, 45, tzinfo=UTC),
        datetime(2026, 11, 20, 20, 50, tzinfo=UTC),
        datetime(2026, 11, 20, 20, 55, tzinfo=UTC),
        datetime(2026, 11, 20, 21, 0, tzinfo=UTC),
        stop,
    ]
    # A start on a boundary opens a whole window; a stop on one closes the last.
    assert window_ends(START, START + 2 * five, five) == [
        START + five,
        START + 2 * five,
    ]
    assert window_ends(START, START, five) == []


async def test_the_spark_sums_each_window_per_model_and_keeps_empty_ones(
    db: AsyncSession,
) -> None:
    stop = _at(17)  # 21:17: the last window is 21:15 to 21:17
    await insert(
        db,
        cost(START, 1.0, model=OPUS),  # on a boundary: the window that starts there
        cost(_at(4.99), 2.0, model=OPUS),
        cost(_at(5), 4.0, model=OPUS),
        cost(_at(16), 8.0, model=OPUS),
        cost(_at(12), 0.5),  # no model
        cost(_at(13), 0.25, model=""),  # empty: the same series
        cost(stop, 100.0, model=HAIKU),  # at the stop: out, and no haiku series at all
    )
    rows = await _read(core.Q_SPARK, stop=stop)
    ends = [_at(5), _at(10), _at(15), stop]
    untagged = [None, None, 0.75, None]
    opus = [3.0, 4.0, None, 8.0]
    assert rows == [
        *(
            {"_time": t, "model": None, "_value": v}
            for t, v in zip(ends, untagged, strict=True)
        ),
        *(
            {"_time": t, "model": OPUS, "_value": v}
            for t, v in zip(ends, opus, strict=True)
        ),
    ]


# --- sessions, the ticker, the agents ---------------------------------------------------------


async def test_a_session_is_seen_at_its_newest_point_inside_the_window(
    db: AsyncSession,
) -> None:
    window = NOW - core.ACTIVE_WINDOW
    await insert(
        db,
        cost(window, 1.0, session="edge"),  # exactly at the window's start: seen
        cost(window - timedelta(microseconds=1), 1.0, session="gone"),
        cost(window + timedelta(minutes=1), 1.0, session="s1"),
        cost(window + timedelta(minutes=3), 1.0, session="s1"),
        cost(window + timedelta(minutes=2), 1.0),
    )
    rows = await _read(core.Q_SESSION_SEEN, start=window)
    assert sorted(rows, key=lambda r: str(r["session.id"])) == [
        {"session.id": None, "_time": window + timedelta(minutes=2)},
        {"session.id": "edge", "_time": window},
        {"session.id": "s1", "_time": window + timedelta(minutes=3)},
    ]


async def test_the_requests_are_the_newest_api_requests_with_their_attributes(
    db: AsyncSession,
) -> None:
    attrs: dict[str, AttributeValue] = {
        "model": OPUS,
        "cost_usd": 0.06,
        "output_tokens": 555,
        "agent.name": "Explore",
    }
    await insert(
        db,
        event("api_request", _at(1), {"output_tokens": 1}, host="host10", repo="luxpm"),
        event("api_request", _at(3), attrs, host="", repo=None),
        event("api_request", _at(2), {"output_tokens": 2}),
        _event("tool_result", 4, tool_name="Bash"),
    )
    rows = await _read(core.Q_REQUESTS, limit=2)
    assert [(r["_time"], r["host.name"], r["vcs.repository.name"]) for r in rows] == [
        (_at(3), None, None),
        (_at(2), None, None),
    ]
    assert json.loads(str(rows[0]["_value"])) == attrs  # types kept
    rows = await _read(core.Q_REQUESTS, limit=5)
    assert [(r["host.name"], r["vcs.repository.name"]) for r in rows][-1] == (
        "host10",
        "luxpm",
    )


async def test_contexts_are_each_agents_latest_request(
    db: AsyncSession,
) -> None:
    await insert(
        db,
        event(
            "api_request", _at(2), {"query_source": "repl_main_thread"}, session="s1"
        ),
        event(
            "api_request",
            _at(3),
            {
                "query_source": "agent:x",
                "agent_id": "a1",
                "input_tokens": "7",
                "model": "m" * 1100,  # no name is this long
                "tools": ["never read"] * 100,
            },
            session="s1",
        ),
        event(
            "api_request",
            _at(1),
            {"query_source": "agent:x", "agent_id": "a1"},
            session="s1",
        ),
        event("api_request", _at(1), {"query_source": "agent:x"}, session=""),
        event("api_request", _at(4), {"query_source": "compact"}, session="s1"),
        event(
            "api_request",
            START - timedelta(seconds=1),
            {"query_source": "agent:y"},
            session="s1",
        ),
        event("user_prompt", _at(1), {}, session="s1"),
    )
    rows = await _read(core.Q_CONTEXTS)
    assert [
        (r["_time"], r["session.id"], json.loads(str(r["_value"]))) for r in rows
    ] == [
        (_at(2), "s1", {"query_source": "repl_main_thread"}),
        (
            _at(3),
            "s1",
            {
                "query_source": "agent:x",
                "agent_id": "a1",
                "input_tokens": "7",
                "model": "",
            },
        ),
    ]


# --- today's event figures --------------------------------------------------------------------


def _cache(model: str, tier: str, **counts: int) -> dict[str, object]:
    return {
        "result": "cache",
        "model": model,
        "tier": tier,
        "input": counts.get("input", 0),
        "read": counts.get("read", 0),
        "w5": counts.get("w5", 0),
        "w1": counts.get("w1", 0),
    }


async def test_the_cache_read_sums_tokens_per_model_and_tier(
    db: AsyncSession,
) -> None:
    def req(minutes: float, **attrs: AttributeValue) -> ClaudeEvent:
        return _event("api_request", minutes, **attrs)

    await insert(
        db,
        # Exactly long_prompt tokens: short. Fractions are dropped from each count.
        req(
            1,
            model=OPUS,
            input_tokens=60,
            cache_read_tokens=40.9,
            ttft_ms=100,
            duration_ms=900,
        ),
        # A count spelled as a string is a number; a word is absent (0); so is a bool.
        req(
            2,
            model=OPUS,
            input_tokens="70",
            cache_read_tokens="fast",
            cache_creation_5m_tokens=True,
        ),
        # Over long_prompt: long.
        req(3, model=OPUS, input_tokens=1, cache_creation_1h_tokens=100, ttft_ms="250"),
        # No model: "" (shown "(none)"). No times: -1 (not reported).
        req(4, input_tokens=5),
        # A count past MAX_COUNT or a negative one: left out of the sums, still timed.
        req(5, model=HAIKU, input_tokens=10**16, ttft_ms=50),
        req(6, model=HAIKU, cache_read_tokens=-1, ttft_ms=60),
        req(7, model=HAIKU, input_tokens=1, cache_read_tokens=10),
        # A time past MAX_MS: the request is not timed (its tokens still count).
        req(8, model=HAIKU, input_tokens=2, duration_ms=10**10),
        # Outside the range, or another event: never read.
        event(
            "api_request",
            START - timedelta(seconds=1),
            {"model": OPUS, "input_tokens": 999},
        ),
        _event("tool_result", 1, model=OPUS, input_tokens=999),
    )
    rows = await _read(core.Q_CACHE, long_prompt=100)
    assert [r for r in rows if r["result"] == "cache"] == [
        _cache("", "short", input=5),
        _cache(HAIKU, "short", input=3, read=10),
        _cache(OPUS, "long", input=1, w1=100),
        _cache(OPUS, "short", input=130, read=40),
    ]
    latency = [r for r in rows if r["result"] == "latency"]
    assert sorted((str(r["model"]), r["ttft"], r["took"]) for r in latency) == sorted(
        [
            (OPUS, 100.0, 900.0),
            (OPUS, -1.0, -1.0),
            (OPUS, 250.0, -1.0),
            ("", -1.0, -1.0),
            (HAIKU, 50.0, -1.0),
            (HAIKU, 60.0, -1.0),
            (HAIKU, -1.0, -1.0),
        ]
    )


async def test_a_number_too_big_for_a_float_is_left_out_without_failing(
    db: AsyncSession,
) -> None:
    huge = 10**400  # a JSON number jsonb keeps, past float8's range
    await insert(
        db,
        _event("api_request", 1, model=OPUS, input_tokens=huge, ttft_ms=huge),
        _event("api_request", 2, model=OPUS, input_tokens="1e999"),
        _event("api_request", 3, model=OPUS, input_tokens=4),
        _event("tool_result", 1, tool_name="Bash", duration_ms=huge),
        event(
            "hook_execution_complete", _at(1), {"total_duration_ms": huge}, session="s1"
        ),
    )
    rows = await _read(core.Q_CACHE, long_prompt=100)
    assert [r for r in rows if r["result"] == "cache"] == [
        _cache(OPUS, "short", input=4)
    ]
    assert await _read(core.Q_TOOLS) == []
    assert await _read(core.Q_HOOKS) == []


def _tool(tool: str, **counts: int) -> dict[str, object]:
    fields = ("decided", "rejected", "ran", "failed", "ms", "slowest")
    return {"tool": tool, **{f: counts.get(f, 0) for f in fields}}


async def test_tools_count_decisions_rejections_runs_failures_and_time(
    db: AsyncSession,
) -> None:
    await insert(
        db,
        _event("tool_decision", 1, tool_name="Bash", decision="accept"),
        _event("tool_decision", 2, tool_name="Bash", decision="reject"),
        _event("tool_decision", 3, tool_name="Bash"),  # no decision: not a rejection
        _event("tool_result", 4, tool_name="Bash", success="true", duration_ms=120.7),
        _event("tool_result", 5, tool_name="Bash", success=False, duration_ms="300"),
        _event("tool_result", 6, tool_name="Bash", success="false", duration_ms="slow"),
        _event("tool_result", 7, tool_name="Bash", duration_ms=-5),  # left out
        _event("tool_result", 8, tool_name="Bash", duration_ms=10**10),  # left out
        _event("tool_result", 9, duration_ms=40),  # no tool name: ""
        # A decision's duration is not run time.
        _event("tool_decision", 10, tool_name="Read", decision="accept", duration_ms=9),
    )
    assert await _read(core.Q_TOOLS) == [
        _tool("", ran=1, ms=40, slowest=40),
        _tool("Bash", decided=3, rejected=1, ran=3, failed=2, ms=420, slowest=300),
        _tool("Read", decided=1),
    ]


async def test_hooks_count_runs_and_time_per_session(db: AsyncSession) -> None:
    def hook(minutes: float, session: str | None, **attrs: AttributeValue) -> object:
        return event("hook_execution_complete", _at(minutes), attrs, session=session)

    await insert(
        db,
        hook(1, "s1", total_duration_ms=100),
        hook(2, "s1", total_duration_ms="50.9"),
        hook(3, "s1"),  # no duration: a run of 0 ms
        hook(4, "s2", total_duration_ms=-1),  # left out
        hook(5, None, total_duration_ms=7),
        hook(6, "", total_duration_ms=8),
    )
    assert await _read(core.Q_HOOKS) == [
        {"session": "", "runs": 2, "ms": 15},
        {"session": "s1", "runs": 3, "ms": 150},
    ]


async def test_todays_event_figures_reach_the_snapshot(
    db: AsyncSession, hosts: FakeReader
) -> None:
    """Today from the floor (20:38) to 22:00 is read in two slices; their rows add up."""
    await insert(
        db,
        _event(
            "api_request",
            -20,
            model=OPUS,
            input_tokens=100,
            cache_read_tokens=900,
            ttft_ms=200,
            duration_ms=1000,
        ),
        _event(
            "api_request",
            50,
            model=OPUS,
            input_tokens=50,
            cache_read_tokens=150_000,
            ttft_ms=400,
            duration_ms=3000,
        ),
        _event("tool_result", -20, tool_name="Bash", duration_ms=500, success="true"),
        _event("tool_result", 50, tool_name="Bash", duration_ms=700, success="false"),
        event(
            "hook_execution_complete", _at(-20), {"total_duration_ms": 30}, session="s1"
        ),
        event(
            "hook_execution_complete", _at(50), {"total_duration_ms": 12}, session="s1"
        ),
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    assert snap.cache is not None and snap.latency is not None
    (opus,) = snap.cache
    assert (opus.model, opus.input, opus.read, opus.write_5m, opus.write_1h) == (
        OPUS,
        150,
        150_900,
        0,
        0,
    )
    # 900 read in a short prompt, 150,000 in a long one: opus has one price for both.
    assert opus.saved_usd == pytest.approx(150_900 * (4.00 - 0.20) / 1_000_000)
    (lat,) = snap.latency
    assert lat.requests == 2
    assert lat.ttft_ms is not None and (lat.ttft_ms.p50, lat.ttft_ms.p95) == (200, 400)
    assert snap.tools is not None
    (bash,) = snap.tools
    assert (bash.ran, bash.failed, bash.ms, bash.slowest_ms) == (2, 1, 1200, 700)
    assert snap.hooks is not None
    assert (snap.hooks.runs, snap.hooks.ms, snap.hooks.by_session) == (
        2,
        42,
        {"s1": 42},
    )
