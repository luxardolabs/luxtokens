"""Snoozing a "needs a look" alert (snooze.js, macros/ui.html alert_list): each alert names
itself (`key`) and the figure whose change is a new problem (`mark`), so a snoozed alert comes back
on a new failure, stall or slower slow run, never because only the runs counted grew; the page
carries the snooze button, the "show N snoozed" line and the script."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import ErrorKind
from app.schemas.insights_schema import ErrorLine, Tally
from app.services.core import insights_core_service as insights
from app.services.core import thresholds_core_service as thresholds
from app.services.views.insights_view_service import alert_rows
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client
from tests.test_thresholds import _hook

NOW = datetime.now(UTC).replace(microsecond=0)
STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


def _marks(**changes: float) -> dict[str, str]:
    """Each alert's mark, for one hook, one tool, MCP and the errors, with `changes`."""
    c = {
        "hook_p90_ms": 4400.0,
        "hook_slow_runs": 1,
        "hook_runs": 900,
        "tool_failed": 4,
        "tool_runs": 40,
        "mcp_failures": 3,
        "mcp_tries": 10,
        "limited": 20,
    } | changes
    found = thresholds.findings(
        [
            _hook(
                "PreToolUse:Bash",
                c["hook_p90_ms"],
                slow_runs=int(c["hook_slow_runs"]),
                runs=int(c["hook_runs"]),
            )
        ],
        [("Bash", int(c["tool_runs"]), int(c["tool_failed"]), NOW)],
        [
            Tally(
                item="stdio", count=int(c["mcp_tries"]), failures=int(c["mcp_failures"])
            )
        ],
        [
            ErrorLine(
                kind=ErrorKind.API_ERROR,
                http_status=429,
                message="",
                count=int(c["limited"]),
                last=NOW,
            )
        ],
    )
    return {a.title: a.mark for a in found}


def test_a_mark_moves_on_a_new_problem_and_not_on_more_runs() -> None:
    base = _marks()
    assert set(base) == {
        "Hooks hold your agents",
        "Bash fails often",
        "MCP servers fail to connect",
        "Rate limited",
    }
    # More runs, tries and requests, the same failures: nothing comes back.
    assert _marks(hook_runs=1900, tool_runs=60, mcp_tries=20) == base
    # A new stall, a slower slow run, a failure more, another rate limit: each comes back.
    changes: list[tuple[dict[str, float], str]] = [
        ({"hook_slow_runs": 2}, "Hooks hold your agents"),
        ({"hook_p90_ms": 6100.0}, "Hooks hold your agents"),
        ({"tool_failed": 5}, "Bash fails often"),
        ({"mcp_failures": 4}, "MCP servers fail to connect"),
        ({"limited": 21}, "Rate limited"),
    ]
    for change, title in changes:
        moved = _marks(**change)
        assert moved[title] != base[title], change
        assert {k: v for k, v in moved.items() if k != title} == {
            k: v for k, v in base.items() if k != title
        }, change


def test_each_row_carries_its_key_its_mark_and_its_advice() -> None:
    found = thresholds.findings(
        [],
        [("Bash", 40, 4, NOW), ("Edit", 40, 4, NOW)],
        [],
        [],
    )
    rows = alert_rows(found, lambda section: f"#{section}")
    assert [r.key for r in rows] == [a.title for a in found]
    assert [r.mark for r in rows] == [a.mark for a in found]
    # The run says its advice once, under the last; the first keeps it for when that is snoozed.
    assert rows[0].advice == "" and rows[0].said == rows[1].advice != ""


def test_a_new_stall_in_any_hook_brings_the_hooks_alert_back() -> None:
    def mark(post_stalls: int) -> str:
        [found] = thresholds.findings(
            [
                _hook("PostToolUse:Bash", 10.0, slow_runs=post_stalls),
                _hook("PreToolUse:Bash", 10.0, slow_runs=1),
            ],
            [],
            [],
            [],
        )
        return found.mark

    assert mark(2) == mark(2) and mark(2) != mark(3)


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


async def test_today_draws_the_snooze_controls(
    client: httpx.AsyncClient, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(insights, "store", reader)
    seed(reader)
    reader.answer(
        insights.TODAY_ERRORS,
        [{"name": "api_error", "status": "429", "message": "", "n": 20, "_time": NOW}],
    )
    html = (await client.get("/")).text
    look = html.split("<h2>needs a look</h2>")[1].split("</section>")[0]
    assert 'data-alert-key="Rate limited" data-alert-mark="20"' in look
    assert (
        'data-alert-snooze title="Hide it until its numbers change">snooze</button>'
        in look
    )
    assert '<p class="alert-snoozed" data-alert-snoozed hidden>' in look
    assert "/static/js/snooze.js" in html


def test_the_script_and_the_stylesheet_hide_a_snoozed_row() -> None:
    script = (STATIC / "js" / "snooze.js").read_text()
    assert '"luxtokens.snoozed-alerts"' in script
    assert "htmx:afterSwap" in script and "localStorage" in script
    # .alert is display: contents, which the hidden attribute alone does not hide.
    css = (STATIC / "css" / "input.css").read_text()
    assert ".alert[hidden] { display: none; }" in css
