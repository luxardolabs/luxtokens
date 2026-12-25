"""What a display's answers and the live reads hold: the answers a display holds with every list full of
hostile names, the caps on agents, and what the live reads cost on rows an export can store."""

import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.crud import usage_crud
from app.main import app
from app.models.telemetry_model import ClaudeMetric
from app.services.core import history_core_service as history
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, claimed_device_key
from tests.store_rows import cost, event, insert
from tests.test_adversarial_a3_usage import LOGS, METRICS, logs, metric, read, send
from tests.test_usage_fits_the_display import LIMITS

HOSTILE = "\U0001f600"  # four bytes as the answer writes it


def named(kind: str, i: int, hostile: bool) -> str:
    """A name the answer writes in its 120 bytes at most, or (control) a plain one."""
    # 116 bytes of emoji, the number, then more than fits: cut to 122 bytes.
    return f"{HOSTILE * 28}{i:04d}{kind * 60}" if hostile else f"{kind}{i:06d}"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    limiter.reset()
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())


@pytest.fixture
async def client(hosts: FakeReader) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c
    await core.usage_core_service.close()


# ── Every list full at once ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("hostile", [False, True], ids=["control", "hostile"])
async def test_a_full_sessions_answer_fits_its_display(
    client: httpx.AsyncClient, db: AsyncSession, hostile: bool
) -> None:
    """32 sessions, 48 subagents, 48 strips and 900 points: each list within its own cap."""
    key = await claimed_device_key(client, db)
    now = datetime.now(UTC)
    tokens = 999_999_999_999_999 if hostile else 150_000
    rows = []
    for s in range(32):
        tags = {
            "session": named("s", s, hostile),
            "host": named("h", s, hostile),
            "repo": named("r", s, hostile),
        }
        rows.append(cost(now - timedelta(seconds=20), 12345678.123456789 + s, **tags))
        took = {"hook_name": "Stop", "total_duration_ms": 987_654_321}
        rows.append(
            event("hook_execution_complete", now - timedelta(seconds=9), took, **tags)
        )
        agents = [("repl_main_thread", "")]
        agents += [("agent:x", f"{s}-{a}") for a in range(3 if s < 16 else 0)]
        for source, agent in agents:
            # 900 points in all, the most the answer sends.
            for minute in range(36 if s < 2 and not agent else 18):
                attrs = {
                    "query_source": source,
                    "agent_id": agent,
                    "agent.name": named("a", s, hostile),
                    "model": named("m", s, hostile),
                    "input_tokens": tokens,
                }
                at = now - timedelta(seconds=30 + 60 * minute)
                rows.append(event("api_request", at, attrs, **tags))
    await insert(db, *rows)
    answer = await read(client, key, "sessions")
    data = answer.json()["data"]["sessions"]
    assert len(data) == 32
    assert sum(len(s["subagents"]) for s in data) == 48
    assert sum(len(s["context"]) for s in data) == 48
    assert sum(len(c["points"]) for s in data for c in s["context"]) == 900
    assert len(answer.content) <= LIMITS["sessions"], len(answer.content)


@pytest.mark.parametrize("hostile", [False, True], ids=["control", "hostile"])
async def test_a_full_trends_answer_fits_its_display(
    client: httpx.AsyncClient, db: AsyncSession, hostile: bool
) -> None:
    """Twelve filter values of every dimension, each as long as a filter may be."""
    key = await claimed_device_key(client, db)
    at = datetime.now(UTC) - timedelta(seconds=30)

    def value(kind: str, i: int) -> str:
        return ("\x01" * 196 if hostile else "") + f"{kind}{i:03d}"  # 200 at most

    each: list[dict[str, str | list[str]]] = [
        {
            tag: value(tag[0], i)
            for tag in (
                "vcs.repository.name",
                "host.name",
                "model",
                "skill.name",
                "mcp_server.name",
                "effort",
                "query_source",
                "user.email",
            )
        }
        for i in range(14)
    ]
    # Two models too long to filter by (one export in all): each names its part of the bar.
    long = ("\x01" * 500 if hostile else "") + "z"
    each += [{"model": long + str(i)} for i in range(2) for _ in range(5)]
    assert await send(client, METRICS, metric(at, each)) == 200
    # The month cards' query (big_cards.h, MONTH_QUERY), whose buffer is the smaller.
    answer = await read(
        client, key, "trends", range="30d", measure="usd", group="day", stack="parts"
    )
    data = answer.json()["data"]
    # A value too long to answer whole is left out: a display sends one back as its filter.
    offered = data["filter_values"].values()
    if hostile:
        assert {v for values in offered for v in values} <= {"(none)"}
    else:
        assert [len(values) for values in offered] == [12] * 8
    # Each part of a bar is found by its series' key.
    assert {k for b in data["bars"] for k in b["parts"]} <= {
        s["key"] for s in data["series"]
    }
    assert len(answer.content) <= LIMITS["trends"], len(answer.content)


@pytest.mark.parametrize("hostile", [False, True], ids=["control", "hostile"])
@pytest.mark.parametrize("route", ["overview", "requests", "breakdown", "today"])
async def test_each_other_full_answer_fits_its_display(
    client: httpx.AsyncClient, db: AsyncSession, route: str, hostile: bool
) -> None:
    key = await claimed_device_key(client, db)
    now = datetime.now(UTC) - timedelta(seconds=30)
    points: list[dict[str, str | list[str]]] = []
    events: list[dict[str, str | list[str]]] = []
    for i in range(110):
        tags: dict[str, str | list[str]] = {
            "vcs.repository.name": named("r", i, hostile),
            "host.name": named("h", i, hostile),
            "model": named("m", i, hostile),
            "query_source": named("q", i, hostile),
            "session.id": named("s", i, hostile),
        }
        points.append(tags)
        big = "999999999999" if hostile else "99"
        events.append(
            {
                **tags,
                "event.name": "api_request",
                "input_tokens": big,
                "cache_read_tokens": big,
                "cache_creation_tokens": big,
                "output_tokens": big,
                "cost_usd": "0.123456789012",
                "duration_ms": "99999999",
                "ttft_ms": "99999999",
            }
        )
        events.append(
            {
                **tags,
                "event.name": "tool_result",
                "tool_name": named("t", i, hostile),
                "duration_ms": "99999999",
            }
        )
    assert await send(client, METRICS, metric(now, points)) == 200
    assert (
        await send(
            client, METRICS, metric(now, points, name="claude_code.lines_of_code.count")
        )
        == 200
    )
    assert await send(client, LOGS, logs(now, events)) == 200
    params = {"limit": "21"} if route == "requests" else {}  # REQUESTS_MAX
    answer = await read(client, key, route, **params)
    assert len(answer.content) <= LIMITS[route]


# ── The caps ────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("flood", [1500, 2100], ids=["control", "2100"])
async def test_one_export_of_subagents_leaves_another_session_its_context(
    client: httpx.AsyncClient, db: AsyncSession, flood: int
) -> None:
    """The context read takes AGENTS_READ agents of every session together, main agents first."""
    key = await claimed_device_key(client, db)
    now = datetime.now(UTC)
    tags = {"session": "real", "host": "h", "repo": "r"}
    await insert(
        db,
        cost(now - timedelta(seconds=60), 5.0, **tags),
        event(
            "api_request",
            now - timedelta(seconds=60),
            {"query_source": "repl_main_thread", "model": "m", "input_tokens": 1000},
            **tags,
        ),
    )
    each: list[dict[str, str | list[str]]] = [
        {
            "event.name": "api_request",
            "session.id": "other",
            "query_source": "agent:x",
            "agent_id": str(i),
        }
        for i in range(flood)
    ]
    assert await send(client, LOGS, logs(now - timedelta(seconds=10), each)) == 200
    found = (await read(client, key, "sessions")).json()["data"]["sessions"]
    real = next(s for s in found if s["session_id"] == "real")
    assert (real["context_tokens"], real["model"]) == (1000, "m")


# ── What a read costs ───────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("size", [10, 1_000_000], ids=["control", "1MB"])
async def test_large_request_events_do_not_slow_the_board_s_reads(
    client: httpx.AsyncClient, db: AsyncSession, size: int
) -> None:
    """Three exports of 31 requests sharing one resource attribute, each within the 32 MB."""
    note = "".join(chr(33 + (i * i * 7919 + i // 7) % 90) for i in range(size))
    for n in range(3):
        each: list[dict[str, str | list[str]]] = [
            {
                "event.name": "api_request",
                "session.id": "s",
                "query_source": "agent:x",
                "agent_id": f"{n}-{i}",
            }
            for i in range(31)
        ]
        at = datetime.now(UTC) - timedelta(seconds=30 + n)
        assert await send(client, LOGS, logs(at, each, {"note": note})) == 200
    now = datetime.now(UTC)
    began = time.monotonic()
    await usage_crud.latest_events(
        db, "api_request", now - timedelta(hours=1), now, 100
    )
    requests = time.monotonic() - began
    began = time.monotonic()
    await usage_crud.agents_latest(db, now - timedelta(minutes=15), now, 2000)
    agents = time.monotonic() - began
    assert max(requests, agents) < 1.0, (requests, agents)


@pytest.mark.parametrize("per_day", [10, 10_000], ids=["control", "10000"])
async def test_the_session_costs_read_is_quick_over_compressed_days(
    db: AsyncSession, per_day: int
) -> None:
    now = datetime.now(UTC)
    await db.execute(
        text(
            "INSERT INTO claude_metric (time, start_time, name, unit, value, session_id,"
            " host_name, repository, model, type, attributes, series_key)"
            " SELECT CAST(:now AS timestamptz) - g * (interval '1 day' / :n), NULL,"
            " 'claude_code.cost.usage', 'USD', 0.001, 's' || (g / 500), 'h', 'r', 'm',"
            ' NULL, \'{"query_source": "repl_main_thread"}\'::jsonb, md5(g::text)'
            " FROM generate_series(1, 30 * :n) g"
        ),
        {"now": now, "n": per_day},
    )
    await db.execute(
        text(
            "SELECT compress_chunk(c, if_not_compressed => true) FROM"
            " show_chunks('claude_metric', older_than => now() - interval '7 days') c"
        )
    )
    await db.execute(text("ANALYZE claude_metric"))
    began = time.monotonic()
    rows = await usage_crud.session_costs(
        db, now - timedelta(minutes=5), now - timedelta(days=30), now
    )
    took = time.monotonic() - began
    assert [r["session.id"] for r in rows] == ["s0"] or per_day == 10
    assert took < 0.5, took


# ── What a retry is stored as ───────────────────────────────────────────────────────────────────


async def _stored_names(
    client: httpx.AsyncClient, db: AsyncSession, *names: str
) -> list[str]:
    for name in names:
        body = metric(datetime.now(UTC) - timedelta(seconds=30), [{}], name=name)
        assert await send(client, METRICS, body) == 200
    return list(await db.scalars(select(ClaudeMetric.name)))


@pytest.mark.parametrize("length", [1, 128, 511, 512])
async def test_an_ordinary_name_is_stored_as_sent_and_a_retry_once(
    client: httpx.AsyncClient, db: AsyncSession, length: int
) -> None:
    at = datetime.now(UTC) - timedelta(seconds=30)
    body = metric(at, [{}], name="n" * length)
    for _ in range(2):
        assert await send(client, METRICS, body) == 200
    assert list(await db.scalars(select(ClaudeMetric.name))) == ["n" * length]


async def test_two_long_names_that_start_alike_stay_two(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    names = await _stored_names(client, db, *("n" * 600 + end for end in "ab"))
    assert len(set(names)) == 2
    assert max(len(n.encode()) for n in names) <= 512
