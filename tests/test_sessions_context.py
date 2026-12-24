"""The sessions read carries each active agent's context over the last hour, as web Today's strip
draws it: per minute with a request, its largest context in thousands of tokens, the main agent
first, within a budget that keeps the answer inside the display's read."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.schemas.insights_schema import AgentSeries, ContextPoint
from app.schemas.usage_api_schema import (
    CONTEXT_AGENTS_MAX,
    CONTEXT_POINTS,
    CONTEXT_POINTS_MAX,
    AgentStrip,
    SessionAgent,
    UsageSession,
    UsageSessions,
)
from app.schemas.usage_schema import NONE_LABEL
from app.services.core import usage_core_service as core
from app.services.core.usage_api_core_service import context_start, strips
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader, claimed_device_key
from tests.store_rows import event, insert

START = context_start(NOW)


def _agent(
    session: str, label: str, *minutes_tokens: tuple[float, int], main: bool = False
) -> AgentSeries:
    return AgentSeries(
        session_id=session,
        host="host10.example.net",
        repo="luxtokens",
        main=main,
        label=label,
        model="claude-opus-5-5",
        points=[
            ContextPoint(at=START + timedelta(minutes=m), tokens=t)
            for m, t in minutes_tokens
        ],
    )


def test_the_hour_starts_59_minutes_before_the_read_s_minute() -> None:
    read_at = datetime(2026, 11, 20, 22, 0, 30, tzinfo=UTC)
    assert context_start(read_at) == datetime(2026, 11, 20, 21, 1, tzinfo=UTC)


def test_each_minute_with_a_request_is_its_index_and_largest_context_in_thousands() -> (
    None
):
    series = [
        _agent("s1", "Explore", (5, 40_400), (5.5, 41_600), (30, 90_000)),
        _agent("s1", "main", (0, 300_000), (59, 365_499), (-1, 1), (60, 2), main=True),
    ]
    found = strips(series, START, ["s1"])
    # The main agent first; minutes outside the hour left out; the larger of one minute kept.
    assert found == {
        "s1": [
            AgentStrip(
                label="main",
                main=True,
                model="claude-opus-5-5",
                points=[(0, 300), (59, 365)],
            ),
            AgentStrip(
                label="Explore",
                main=False,
                model="claude-opus-5-5",
                points=[(5, 42), (30, 90)],
            ),
        ]
    }


def test_a_session_sends_its_main_agent_and_its_newest_subagents() -> None:
    subagents = [
        _agent("s1", f"sub{i}", (i, 1000)) for i in range(CONTEXT_AGENTS_MAX + 2)
    ]
    found = strips(
        [*subagents, _agent("s1", "main", (0, 1000), main=True)], START, ["s1"]
    )
    labels = [a.label for a in found["s1"]]
    assert len(labels) == CONTEXT_AGENTS_MAX
    assert labels[0] == "main"
    # The newest subagents: the ones whose latest request came last.
    assert labels[1:] == [f"sub{i}" for i in range(CONTEXT_AGENTS_MAX + 1, 2, -1)]


def test_every_main_agent_comes_before_any_subagent_within_the_budget() -> None:
    full = [(m, 900_000) for m in range(CONTEXT_POINTS)]
    sessions = [f"s{i}" for i in range(40)]
    series = [
        *(_agent(sid, "busy", *full) for sid in sessions),
        *(_agent(sid, "main", *full, main=True) for sid in sessions),
    ]
    found = strips(series, START, sessions)
    sent = [a for kept in found.values() for a in kept]
    assert sum(len(a.points) for a in sent) <= CONTEXT_POINTS_MAX
    assert all(a.main for a in sent)  # the budget went to main agents first
    assert list(found) == sessions[: CONTEXT_POINTS_MAX // CONTEXT_POINTS]


def test_a_session_not_asked_about_is_left_out() -> None:
    found = strips([_agent("gone", "main", (0, 1), main=True)], START, ["s1"])
    assert found == {}


def test_the_largest_answer_fits_well_within_the_display_s_read() -> None:
    """32 sessions (the most the display shows), each full: the strips' budget keeps the whole
    answer under 32 KB."""
    full = [(m, 999_000) for m in range(CONTEXT_POINTS)]
    sessions = [f"{i:02d}" + "a" * 34 for i in range(32)]
    series = [
        _agent(sid, label, *full, main=label == "main")
        for sid in sessions
        for label in ("main", "general-purpose", "Explore", "fork", "web-fetch")
    ]
    found = strips(series, START, sessions)
    answer = UsageSessions(
        read_at=NOW,
        stale=False,
        context_start=START,
        sessions=[
            UsageSession(
                session_id=sid,
                host="host10.example.net",
                repo="a-repository-name-of-some-length",
                model="claude-opus-5-5",
                usd=1234.56,
                last_seen=NOW,
                context_tokens=999_999,
                hook_ms=123_456,
                subagents=[
                    SessionAgent(
                        label="general-purpose",
                        model="claude-opus-5-5",
                        tokens=999_999,
                        at=NOW,
                    )
                    for _ in range(4)
                ],
                context=found.get(sid, []),
            )
            for sid in sessions
        ],
    )
    size = len(answer.model_dump_json().encode())
    assert size <= 32 * 1024, size


@pytest.fixture
async def client(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, db: AsyncSession
) -> AsyncIterator[httpx.AsyncClient]:
    """The board is read at NOW from the seeded rows (session s1 active), by a claimed device's
    key; the agents' context is read from the test's database."""
    monkeypatch.setattr(core, "utc_now", lambda: NOW)
    seed(reader)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        yield c
    await core.usage_core_service.close()


def _request(minutes_ago: float, context: int) -> object:
    return event(
        "api_request",
        NOW - timedelta(minutes=minutes_ago),
        {
            "query_source": "repl_main_thread",
            "model": "claude-opus-5-5",
            "input_tokens": 2,
            "cache_read_tokens": context - 12,
            "cache_creation_tokens": 10,
        },
        session="s1",
        host="host10.example.net",
        repo="luxpm",
    )


async def test_the_sessions_answer_carries_each_agent_s_hour(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await insert(db, _request(30, 200_000), _request(2, 250_000))
    data = (await client.get("/api/v1/usage/sessions")).json()["data"]
    start = datetime.fromisoformat(data["context_start"])
    assert start == context_start(NOW) and data["context_step_seconds"] == 60
    [s1] = data["sessions"]
    [main] = s1["context"]
    assert (main["label"], main["main"], main["model"]) == (
        "main",
        True,
        "claude-opus-5-5",
    )
    minutes = [
        ((NOW - timedelta(minutes=m)) - start) // timedelta(minutes=1) for m in (30, 2)
    ]
    assert main["points"] == [[minutes[0], 200], [minutes[1], 250]]


def test_each_strip_names_its_agent_s_model_and_null_when_unknown() -> None:
    """The display colours a line by its model, a subagent's too when the 5-minute list does not
    name it: each strip carries its agent's model, null for one the store has not named."""
    known = _agent("s1", "general-purpose", (5, 40_000))
    unnamed = _agent("s1", "main", (0, 300_000), main=True).model_copy(
        update={"model": NONE_LABEL}
    )
    found = strips([known, unnamed], START, ["s1"])
    assert [(s.label, s.model) for s in found["s1"]] == [
        ("main", None),
        ("general-purpose", "claude-opus-5-5"),
    ]
