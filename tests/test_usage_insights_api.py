"""GET /api/v1/usage/insights: the last day of the agents' work for a display's INSIGHTS page, as
the web's Insights shows it, with what is past a threshold; and the page a playlist can carry."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.routers import usage_router
from app.core.otlp_types import AttributeValue
from app.main import app
from app.models.enum_model import DevicePage
from app.models.telemetry_model import ClaudeEvent
from app.schemas.usage_api_schema import INSIGHT_ROWS
from app.services.core import insights_core_service as insights
from app.services.core.device_core_service import DEFAULT_PAGE_SECONDS
from app.services.core.history_core_service import day_start, today
from app.services.core.insights_core_service import InsightsUnavailableError
from tests.conftest import claimed_device_key
from tests.store_rows import event, insert

# Noon two days ago in the display's zone: what an alert counts as today never meets a midnight.
NOW = day_start(today(datetime.now(UTC)) - timedelta(days=2)) + timedelta(hours=12)
ROUTE = "/api/v1/usage/insights"


def _ev(name: str, minutes_ago: float, **attrs: AttributeValue) -> ClaudeEvent:
    return event(
        name,
        NOW - timedelta(minutes=minutes_ago),
        attrs,
        session="s1",
        host="host10.example.net",
        repo="luxtokens",
    )


@pytest.fixture
async def client(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    """A claimed display's key, asking at NOW; the figures are read from the test's database."""
    monkeypatch.setattr(usage_router, "utc_now", lambda: NOW)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        yield c


async def _seed(db: AsyncSession) -> None:
    await insert(
        db,
        # A Bash hook with one stalled run: past the 30 s threshold.
        *(
            _ev(
                "hook_execution_complete",
                30 + i,
                hook_name="PreToolUse:Bash",
                total_duration_ms=100,
            )
            for i in range(9)
        ),
        _ev(
            "hook_execution_complete",
            50,
            hook_name="PreToolUse:Bash",
            total_duration_ms=45_000,
        ),
        _ev("hook_execution_complete", 40, hook_name="Stop", total_duration_ms=20),
        # Tools: Read run most, Bash once (and failed).
        *(
            _ev("tool_result", 20 + i, tool_name="Read", success="true", duration_ms=10)
            for i in range(3)
        ),
        _ev("tool_result", 19, tool_name="Bash", success="false", duration_ms=3000),
        _ev(
            "subagent_completed",
            18,
            agent_type="Explore",
            total_tokens=1000,
            duration_ms=60_000,
        ),
        _ev("skill_activated", 17, **{"skill.name": "release"}),
        _ev("compaction", 16, trigger="auto", success="true"),
        _ev("compaction", 15, trigger="manual", success="true"),
        _ev("api_error", 14, status_code=429, error="Rate limited."),
        # Before the last 24 hours: not read.
        _ev("tool_result", 60 * 24 * 3, tool_name="Old", success="true", duration_ms=1),
    )


async def test_the_last_day_s_figures_and_what_is_past_a_threshold(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await _seed(db)
    answer = await client.get(ROUTE)
    assert answer.status_code == 200, answer.text
    data = answer.json()["data"]
    assert set(data) == {
        "read_at",
        "stale",
        "config_version",
        "hooks",
        "tools",
        "agent_types",
        "skills",
        "compactions",
        "alerts",
    }
    # Hooks, the most time first; the stalled one marked.
    bash, stop = data["hooks"]
    assert (bash["name"], bash["runs"], bash["hot"]) == ("PreToolUse:Bash", 10, True)
    assert bash["p50_ms"] == 100.0 and bash["total_ms"] == 45_900.0
    assert (stop["name"], stop["hot"]) == ("Stop", False)
    # Tools, the most runs first; nothing older than the day.
    assert [(t["name"], t["runs"], t["failed"]) for t in data["tools"]] == [
        ("Read", 3, 0),
        ("Bash", 1, 1),
    ]
    assert data["agent_types"] == [
        {"name": "Explore", "runs": 1, "p50_ms": 60_000.0, "p90_ms": 60_000.0}
    ]
    assert data["skills"] == [{"name": "release", "count": 1}]
    assert data["compactions"] == 2
    # The hooks past a threshold in one line; one rate limit is no alert.
    assert data["alerts"] == ["hooks: 45.9 s waiting, most PreToolUse:Bash (luxtokens)"]


async def test_each_list_sends_eight_rows_at_most(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    await insert(
        db,
        *(
            _ev("tool_result", 10, tool_name=f"T{i}", success="true", duration_ms=1)
            for i in range(INSIGHT_ROWS + 3)
        ),
    )
    data = (await client.get(ROUTE)).json()["data"]
    assert len(data["tools"]) == INSIGHT_ROWS


async def test_an_unreadable_store_answers_503_with_a_retry(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down(*_args: object) -> object:
        raise InsightsUnavailableError("down")

    monkeypatch.setattr(insights.InsightsCoreService, "figures", staticmethod(down))
    answer = await client.get(ROUTE)
    assert answer.status_code == 503 and answer.headers["Retry-After"]


async def test_the_route_needs_a_claimed_display() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        assert (await c.get(ROUTE)).status_code == 401


def test_insights_is_a_page_a_playlist_can_carry() -> None:
    assert DevicePage("insights") is DevicePage.INSIGHTS
    assert DEFAULT_PAGE_SECONDS[DevicePage.INSIGHTS] == 60
