"""Today (`/`): what one export makes the page hold, the figures of a session that is old, moved or
changed model, and the hosts section on a partial InfluxDB answer."""

import re
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.usage_crud import Row
from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, signed_in_client
from tests.stalls import loop_held
from tests.store_rows import cost, event, insert
from tests.test_adversarial_web_routers_admin_router_panel import (
    send_events,
    send_points,
)

COST = "claude_code.cost.usage"
OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5"
MAIN = "repl_main_thread"
HOST10 = "host10.example.net"
# Noon in Chicago, a Wednesday well after the data floor.
NOON = datetime(2026, 12, 16, 18, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def client(
    db: AsyncSession, hosts: FakeReader
) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


def _rows_of(page: str, kind: str) -> str:
    return page.split(f'<ul class="rows {kind}">')[1].split("</ul>")[0]


# ── 1. One export's cardinality ───────────────────────────────────────────────────────────────────

MANY = 10_000


async def _sessions(client: httpx.AsyncClient, n: int) -> None:
    await send_points(
        client,
        COST,
        [(0.01, {"session.id": f"s{i % n}", "n": i}) for i in range(MANY)],
    )


async def _sources(client: httpx.AsyncClient, n: int) -> None:
    await send_points(
        client,
        COST,
        [(0.01, {"query_source": f"q{i % n}", "n": i}) for i in range(MANY)],
    )


async def _subagents(client: httpx.AsyncClient, n: int) -> None:
    await send_points(client, COST, [(1.0, {"session.id": "s1"})])
    await send_events(
        client,
        [
            (
                "api_request",
                {
                    "session.id": "s1",
                    "model": OPUS,
                    "query_source": "agent:x",
                    "agent_id": f"a{i % n}",
                    "input_tokens": 1000,
                    "n": i,
                },
            )
            for i in range(MANY)
        ],
    )


async def _request_models(client: httpx.AsyncClient, n: int) -> None:
    await send_events(
        client,
        [
            ("api_request", {"model": f"m{i % n}", "input_tokens": 10, "n": i})
            for i in range(MANY)
        ],
    )


async def _slow_hooks(client: httpx.AsyncClient, n: int) -> None:
    await send_events(
        client,
        [
            (
                "hook_execution_complete",
                {"hook_name": f"h{i % n}", "total_duration_ms": 31_000, "n": i},
            )
            for i in range(MANY)
        ],
    )


async def _failing_tools(client: httpx.AsyncClient, n: int) -> None:
    """Each tool failing all of its 20 runs (settings.thresholds.tool_min_runs): its own alert."""
    await send_events(
        client,
        [
            (
                "tool_result",
                {"tool_name": f"t{i // 20 % n}", "success": "false", "n": i},
            )
            for i in range(2 * MANY)
        ],
    )


SENDERS = {
    "sessions": _sessions,
    "sources": _sources,
    "subagents": _subagents,
    "models": _request_models,
    "hooks": _slow_hooks,
    "tools": _failing_tools,
}


@pytest.mark.parametrize("distinct", [1, MANY], ids=["control-one", "distinct"])
@pytest.mark.parametrize("what", list(SENDERS))
async def test_one_export_does_not_make_an_unbounded_page(
    client: httpx.AsyncClient, what: str, distinct: int
) -> None:
    await SENDERS[what](client, distinct)
    began = time.monotonic()
    async with loop_held() as held:
        page = await client.get("/", timeout=120)
    took = time.monotonic() - began
    rows = page.text.count("<li")
    said = (
        f"{what}: {took:.1f} s, stalled {held.longest:.1f} s, "
        f"{len(page.content):,} bytes, {rows:,} list rows"
    )
    assert page.status_code == 200
    assert held.longest < 1.0 and len(page.content) < 1_000_000, said


@pytest.mark.parametrize("agents", [5_000, 20_000], ids=["5k", "20k"])
async def test_the_board_read_of_many_subagents_does_not_hold_the_app(
    client: httpx.AsyncClient, agents: int
) -> None:
    """The read alone (no page): one export may carry 50,000 entries."""
    await send_points(client, COST, [(1.0, {"session.id": "s1"})])
    await send_events(
        client,
        [
            (
                "api_request",
                {"session.id": "s1", "query_source": "agent:x", "agent_id": f"a{i}"},
            )
            for i in range(agents)
        ],
    )
    async with loop_held() as held:
        await core.usage_core_service.read_now()
    assert held.longest < 1.0, f"{agents:,} agents: stalled {held.longest:.1f} s"


# ── 2. A session's row ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("hours", [20, 30], ids=["control-20h", "30h"])
async def test_a_sessions_cost_so_far_counts_all_it_cost(
    db: AsyncSession, hosts: FakeReader, hours: int
) -> None:
    """docs/user-guide/today.md: "what the session has cost so far"."""
    await insert(
        db,
        cost(NOON - timedelta(hours=hours), 40.0, session="s1", host="h", repo="r"),
        cost(NOON - timedelta(minutes=1), 2.0, session="s1", host="h", repo="r"),
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOON)
    assert [s.usd for s in snap.active] == [42.0]


@pytest.mark.parametrize(
    ("old", "new"),
    [(("zeta", "zzz"), ("alpha", "aaa")), (("alpha", "aaa"), ("zeta", "zzz"))],
    ids=["control-new-sorts-first", "old-sorts-first"],
)
async def test_an_active_session_shows_where_it_is_now(
    db: AsyncSession, hosts: FakeReader, old: tuple[str, str], new: tuple[str, str]
) -> None:
    await insert(
        db,
        cost(NOON - timedelta(hours=3), 1.0, session="s1", host=old[0], repo=old[1]),
        cost(NOON - timedelta(minutes=1), 1.0, session="s1", host=new[0], repo=new[1]),
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOON)
    assert [(s.host, s.repo) for s in snap.active] == [new]


@pytest.mark.parametrize("before", [OPUS, SONNET], ids=["control-same", "switched"])
async def test_the_strips_line_has_the_color_of_its_row(
    client: httpx.AsyncClient, db: AsyncSession, before: str
) -> None:
    now = datetime.now(UTC)

    def asked(minutes: float, model: str) -> object:
        return event(
            "api_request",
            now - timedelta(minutes=minutes),
            {"model": model, "query_source": MAIN, "input_tokens": 90_000},
            session="s1",
        )

    await insert(
        db,
        cost(now - timedelta(minutes=1), 1.0, session="s1", host="h", repo="r"),
        asked(50, before),
        *(asked(m, OPUS) for m in (4, 3, 2, 1)),
    )
    page = (await client.get("/")).text
    row = re.findall(r'class="model m-(\d)"', _rows_of(page, "active"))
    line = re.findall(r'class="agent m-(\d)', page)
    assert row == ["1"]
    assert line == row


# ── 3. The hosts, on partial answers ──────────────────────────────────────────────────────────────


def _host_rows(cpu_ago: float, swap_ago: float) -> tuple[list[Row], ...]:
    """host10 sending its memory a minute ago, its CPU and swap last at the times given."""
    now = datetime.now(UTC)

    def row(measurement: str, field: str, ago: float, value: object) -> Row:
        return {
            "host": HOST10,
            "_measurement": measurement,
            "_field": field,
            "_time": now - timedelta(minutes=ago),
            "_value": value,
        }

    return (
        [row("cpu", "usage_user", cpu_ago, 97.0)],
        [
            row("mem", "used_percent", 1, 30.0),
            row("swap", "used_percent", swap_ago, 61.0),
        ],
        [
            row("mem", "used", 1, 30 * 2**30),
            row("mem", "total", 1, 100 * 2**30),
            row("system", "n_cpus", 1, 32),
            row("cpu", "usage_user", cpu_ago, 97.0),
        ],
    )


def _answer(hosts: FakeReader, rows: tuple[list[Row], ...]) -> None:
    queries = (core.Q_HOST_CPU, core.Q_HOST_MEM, core.Q_HOST_NOW)
    for query, found in zip(queries, rows, strict=True):
        hosts.answer(query, found)


async def test_control_a_hosts_figures_of_a_minute_ago_are_shown(
    client: httpx.AsyncClient, hosts: FakeReader
) -> None:
    _answer(hosts, _host_rows(1, 1))
    page = (await client.get("/")).text
    assert "processor 97% " in page and "on disk 61%" in page


async def test_a_processor_figure_hours_old_is_not_shown_as_now(
    client: httpx.AsyncClient, hosts: FakeReader
) -> None:
    _answer(hosts, _host_rows(180, 1))
    page = (await client.get("/")).text
    assert "memory 30% " in page
    assert "processor 97% " not in page


async def test_a_swap_figure_hours_old_is_not_shown_as_now(
    client: httpx.AsyncClient, hosts: FakeReader
) -> None:
    _answer(hosts, _host_rows(1, 180))
    page = (await client.get("/")).text
    assert "memory 30% " in page
    assert "on disk 61%" not in page


@pytest.mark.parametrize(
    "bad",
    [float("nan"), float("inf"), 1e300, 10**400, "x", None, True, -5.0],
    ids=str,
)
async def test_a_dirty_host_value_leaves_the_page_up(
    client: httpx.AsyncClient, hosts: FakeReader, bad: object
) -> None:
    rows = _host_rows(1, 1)
    for found in rows:
        for r in found:
            r["_value"] = bad
    _answer(hosts, rows)
    page = await client.get("/")
    assert page.status_code == 200
    assert "nan" not in _host_section(page.text) and "inf" not in _host_section(
        page.text
    )


def _host_section(page: str) -> str:
    return page.split('data-host="host10"')[1].split('data-host="')[0].lower()


async def test_a_host_row_with_no_time_costs_the_hosts_only(
    client: httpx.AsyncClient, hosts: FakeReader
) -> None:
    await send_points(client, COST, [(3.75, {"model": OPUS})])
    rows = _host_rows(1, 1)
    del rows[2][0]["_time"]
    _answer(hosts, rows)
    page = await client.get("/")
    assert page.status_code == 200
    assert '<span class="stat-value">$3.75</span>' in page.text
    assert 'live-word">stale<' in page.text


# ── 4. The calendar windows ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("now", "day", "week", "month"),
    [
        # Clocks go forward on 2027-03-14: midnight is still CST, the next one CDT.
        (
            "2027-03-14T18:00",
            "2027-03-14T06:00",
            "2027-03-08T06:00",
            "2027-03-01T06:00",
        ),
        (
            "2027-03-15T12:00",
            "2027-03-15T05:00",
            "2027-03-15T05:00",
            "2027-03-01T06:00",
        ),
        # And back on 2027-11-07, a 25-hour day.
        (
            "2027-11-08T05:30",
            "2027-11-07T05:00",
            "2027-11-01T05:00",
            "2027-11-01T05:00",
        ),
        (
            "2027-11-08T06:30",
            "2027-11-08T06:00",
            "2027-11-08T06:00",
            "2027-11-01T05:00",
        ),
    ],
)
async def test_the_windows_start_at_chicago_midnights(
    db: AsyncSession, hosts: FakeReader, now: str, day: str, week: str, month: str
) -> None:
    def at(text: str) -> datetime:
        return datetime.fromisoformat(text).replace(tzinfo=UTC)

    starts = [at(day), at(week), at(month)]
    second = timedelta(seconds=1)
    points = sorted({t for s in starts for t in (s, s - second)})
    await insert(db, *(cost(t, 2.0**i) for i, t in enumerate(points)))
    snap, _ = await core.usage_core_service.snapshot(
        BreakdownDimension.REPO, now=at(now)
    )
    expected = [sum(2.0**i for i, t in enumerate(points) if t >= s) for s in starts]
    assert [snap.spend.today, snap.spend.week, snap.spend.month] == expected
