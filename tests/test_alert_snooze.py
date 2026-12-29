"""Snoozing a "needs a look" alert (snooze.js, macros/ui.html alert_list): each alert names
itself (`key`) and says when each part of its problem last happened (`mark`), so a snoozed alert
comes back on a new failure, stall or slower slow run, and on nothing else; the page
carries the snooze button, the "show N snoozed" line and the script."""

import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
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
from tests.markup import element, elements
from tests.test_thresholds import _hook, _tool

NOW = datetime.now(UTC).replace(microsecond=0)
STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


def still_snoozed(kept: str, mark: str) -> bool:
    """snooze.js's rule (stillSnoozed): each part of the mark was snoozed, and is no newer."""
    script = (STATIC / "js" / "snooze.js").read_text()
    assert (
        "Object.entries(mark).every(([part, at]) => part in kept && at <= kept[part])"
        in script
    )
    assert (
        "row.hidden = key in snoozed && stillSnoozed(snoozed[key], markOf(row));"
        in script
    )
    before = json.loads(kept)
    return all(p in before and at <= before[p] for p, at in json.loads(mark).items())


LATER = NOW + timedelta(minutes=1)


def _marks(
    *,
    p90_ms: float = 4400.0,
    stalls: int = 1,
    stalled: datetime = NOW,
    hook_runs: int = 900,
    tool: tuple[int, int, datetime] = (40, 4, NOW),
    mcp: tuple[int, int, datetime] = (10, 3, NOW),
    limited: tuple[int, datetime] = (20, NOW),
) -> dict[str, str]:
    """Each alert's mark, for one hook, one tool, MCP and the rate limits."""
    found = thresholds.findings(
        [
            _hook(
                "PreToolUse:Bash",
                p90_ms,
                slow_runs=stalls,
                runs=hook_runs,
                last_run=NOW,
                last_slow=stalled,
            )
        ],
        [_tool("Bash", *tool)],
        [Tally(item="stdio", count=mcp[0], failures=mcp[1], last_failed=mcp[2])],
        [
            ErrorLine(
                kind=ErrorKind.API_ERROR,
                http_status=429,
                message="",
                count=limited[0],
                last=limited[1],
            )
        ],
    )
    return {a.title: a.mark for a in found}


HOOKS, BASH = "Hooks hold your agents", "Bash fails often"
SERVERS, LIMITED = "MCP servers fail to connect", "Rate limited"


@pytest.mark.parametrize(
    ("news", "title"),
    [
        (lambda: _marks(stalls=2, stalled=LATER), HOOKS),
        (lambda: _marks(p90_ms=6100.0), HOOKS),
        (lambda: _marks(tool=(41, 5, LATER)), BASH),
        (lambda: _marks(mcp=(11, 4, LATER)), SERVERS),
        (lambda: _marks(limited=(21, LATER)), LIMITED),
    ],
    ids=["a-stall", "a-slower-hook", "a-failed-run", "a-failed-connection", "a-limit"],
)
def test_a_snoozed_alert_comes_back_when_its_problem_happens_again(
    news: Callable[[], dict[str, str]], title: str
) -> None:
    snoozed, now = _marks(), news()
    assert set(snoozed) == {HOOKS, BASH, SERVERS, LIMITED}
    back = {t for t in now if not still_snoozed(snoozed[t], now[t])}
    assert back == {title}


def test_a_snoozed_alert_stays_hidden_while_nothing_new_happens() -> None:
    snoozed = _marks()
    for now in (
        # More runs, tries and requests, the same failures.
        _marks(hook_runs=1900, tool=(60, 4, NOW), mcp=(20, 3, NOW)),
        # Older failures left the range: fewer of them, the last the same.
        _marks(tool=(30, 3, NOW), mcp=(9, 2, NOW), limited=(19, NOW)),
        # The hook got faster.
        _marks(p90_ms=4300.0),
    ):
        assert all(still_snoozed(snoozed[t], now[t]) for t in now)


def test_each_row_carries_its_key_its_mark_and_its_advice() -> None:
    found = thresholds.findings(
        [],
        [_tool("Bash", 40, 4, NOW), _tool("Edit", 40, 4, NOW)],
        [],
        [],
    )
    rows = alert_rows(found, lambda section: f"#{section}")
    assert [r.key for r in rows] == [a.title for a in found]
    assert [r.mark for r in rows] == [a.mark for a in found]
    # The run says its advice once, under the last; the first keeps it for when that is snoozed.
    assert rows[0].advice == "" and rows[0].said == rows[1].advice != ""


def test_a_new_stall_in_any_hook_brings_the_hooks_alert_back() -> None:
    def mark(post_stalled: datetime) -> str:
        [found] = thresholds.findings(
            [
                _hook("PostToolUse:Bash", 10.0, slow_runs=1, last_slow=post_stalled),
                _hook("PreToolUse:Bash", 10.0, slow_runs=1, last_slow=NOW),
            ],
            [],
            [],
            [],
        )
        return found.mark

    before = NOW - timedelta(hours=1)
    assert still_snoozed(mark(before), mark(before))
    assert not still_snoozed(mark(before), mark(before + timedelta(minutes=1)))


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
    assert 'data-alert-key="Rate limited" data-alert-mark="{&#34;failed&#34;:' in look
    snooze = element(look, "button", data_alert_snooze="")
    assert snooze.text.strip() == "snooze"
    assert snooze.attrs["title"] == "Hide it until it happens again"
    assert elements(look, "button", data_alert_unsnooze="")
    assert '<p class="alert-snoozed" data-alert-snoozed hidden>' in look
    assert "/static/js/snooze.js" in html


def test_the_script_and_the_stylesheet_hide_a_snoozed_row() -> None:
    script = (STATIC / "js" / "snooze.js").read_text()
    assert '"luxtokens.snoozed-alerts"' in script
    assert "htmx:afterSwap" in script and "localStorage" in script
    # .alert is display: contents, which the hidden attribute alone does not hide.
    css = (STATIC / "css" / "input.css").read_text()
    assert ".alert[hidden] { display: none; }" in css
