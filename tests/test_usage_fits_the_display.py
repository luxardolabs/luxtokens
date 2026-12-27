"""Every usage answer reaches the display (firmware/d1001/common/d1001/fetch_*.yaml): each screen
reads its route's answer only with a Content-Length, and refuses one larger than its buffer (the
limit each hands `luxtokens_net::usage_fetch`). The limits are read from the firmware itself, so a
buffer changed there is the one checked here."""

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.routers import usage_router
from app.core.otlp_types import AttributeValue
from app.main import app
from app.models.telemetry_model import ClaudeEvent
from app.schemas.usage_api_schema import INSIGHT_ROWS
from app.services.core import usage_core_service as core
from app.services.core import usage_trends_core_service as api_trends
from app.services.core.history_core_service import day_start, today
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader, claimed_device_key
from tests.store_rows import event, insert
from tests.test_history_core import HistoryReader
from tests.test_trends import NOW as TRENDS_NOW
from tests.test_trends import seeded

__all__ = ["seeded"]  # the Trends history, used as a fixture here

FETCHES = (
    Path(__file__).resolve().parent.parent / "firmware" / "d1001" / "common" / "d1001"
)


def firmware_limits() -> dict[str, int]:
    """Each usage route the firmware reads, and the largest answer it takes (the smallest
    buffer when two screens read one route)."""
    limits: dict[str, int] = {}
    for fetch in sorted(FETCHES.glob("fetch_*.yaml")):
        text = fetch.read_text()
        route = re.search(r"/api/v1/usage/([a-z]+)", text)
        cap = re.search(r"usage_fetch\([^,]+,[^,]+\),\s*(\d+),", text)
        if route and cap:
            name, size = route.group(1), int(cap.group(1))
            limits[name] = min(size, limits.get(name, size))
    return limits


LIMITS = firmware_limits()


def test_the_firmware_limits_are_read() -> None:
    """Control: the parse finds every usage screen's limit."""
    assert set(LIMITS) == {
        "overview",
        "sessions",
        "requests",
        "breakdown",
        "hosts",
        "today",
        "trends",
        "insights",
    }
    assert all(size >= 8192 for size in LIMITS.values()), LIMITS


@pytest.fixture
async def board(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, db: AsyncSession
) -> AsyncIterator[httpx.AsyncClient]:
    """The live board read at NOW from the seeded rows, by a claimed display's key."""
    monkeypatch.setattr(core, "utc_now", lambda: NOW)
    seed(reader)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        yield c
    await core.usage_core_service.close()


def fits(answer: httpx.Response, route: str) -> None:
    assert answer.status_code == 200, (route, answer.text)
    declared = answer.headers.get("Content-Length")
    assert declared is not None, f"{route}: no Content-Length; the display reads none"
    assert int(declared) == len(answer.content), route
    assert 0 < len(answer.content) <= LIMITS[route], (route, len(answer.content))


@pytest.mark.parametrize(
    ("route", "params"),
    [
        ("overview", {}),
        ("sessions", {}),
        ("requests", {"limit": "100"}),  # the most the route answers
        ("breakdown", {"by": "repo"}),
        ("breakdown", {"by": "user"}),
        ("hosts", {"span": "24h"}),
        ("today", {}),
    ],
)
async def test_each_live_answer_fits_its_screen(
    board: httpx.AsyncClient, route: str, params: dict[str, str]
) -> None:
    fits(await board.get(f"/api/v1/usage/{route}", params=params), route)


async def test_the_trends_answer_fits_its_screen(
    seeded: HistoryReader, monkeypatch: pytest.MonkeyPatch, db: AsyncSession
) -> None:
    monkeypatch.setattr(api_trends, "utc_now", lambda: TRENDS_NOW)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        # The longest range and the widest stack the display asks for.
        answer = await c.get(
            "/api/v1/usage/trends", params={"range": "all", "stack": "repo"}
        )
    fits(answer, "trends")


def _long(kind: str, i: int) -> str:
    """A name at its longest: a tool or MCP name is at most 64 characters."""
    return (f"mcp__{kind}-server-with-a-long-name__{kind}_tool_{i:02d}_" + "x" * 64)[
        :64
    ]


async def test_the_insights_answer_fits_its_screen(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The largest last day INSIGHTS reads: every list full, each name at its longest, every
    hook and tool past its threshold, so each alert line is there too. Read at a noon: the
    alerts are of today's runs, and just after midnight the runs here would be yesterday's."""
    now = day_start(today(datetime.now(UTC)) - timedelta(days=1)) + timedelta(hours=12)
    monkeypatch.setattr(usage_router, "utc_now", lambda: now)

    def ev(
        name: str, minutes_ago: float, attrs: dict[str, AttributeValue]
    ) -> ClaudeEvent:
        return event(
            name,
            now - timedelta(minutes=minutes_ago),
            attrs,
            session="s1",
            host="host10.example.net",
            repo="a-repository-with-a-long-name-for-its-alert-line",
        )

    rows: list[ClaudeEvent] = []
    for i in range(INSIGHT_ROWS + 2):
        hook = f"PreToolUse:{_long('hook', i)}"
        tool = _long("tool", i)
        for r in range(10):
            rows.append(
                ev(
                    "hook_execution_complete",
                    30 + r,
                    {"hook_name": hook, "total_duration_ms": 45_000},
                )
            )
            rows.append(
                ev(
                    "tool_result",
                    20 + r,
                    {"tool_name": tool, "success": "false", "duration_ms": 3000},
                )
            )
        rows.append(
            ev(
                "subagent_completed",
                18,
                {
                    "agent_type": _long("agent", i),
                    "total_tokens": 1000,
                    "duration_ms": 60_000,
                },
            )
        )
        rows.append(ev("skill_activated", 17, {"skill.name": _long("skill", i)}))
        rows.append(ev("compaction", 16, {"trigger": "auto", "success": "true"}))
        rows.append(
            ev(
                "api_error",
                14,
                {"status_code": 500, "error": "Internal server error. " * 8},
            )
        )
    await insert(db, *rows)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        answer = await c.get("/api/v1/usage/insights")
    data = answer.json()["data"]
    lists = ("hooks", "tools", "agent_types", "skills")
    assert [len(data[k]) for k in lists] == [INSIGHT_ROWS] * 4, "every list full"
    assert data["alerts"], "the findings' lines are in it"
    fits(answer, "insights")
