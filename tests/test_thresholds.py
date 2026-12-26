"""Timings as typical (p50) and slow (p90) runs, what turns a figure red (settings.thresholds),
and the errors Claude Code reported: read from the raw events, marked on Insights, and said on
Today and Insights as an alert each (what, when, what to do, a link), in one line each for the
display."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.otlp_types import AttributeValue
from app.models.enum_model import AlertTone, ErrorKind, InsightRange
from app.models.telemetry_model import ClaudeEvent
from app.schemas.insights_schema import (
    ErrorLine,
    HookLine,
    RepoTime,
    Tally,
    ToolUse,
)
from app.services.core import insights_core_service as insights
from app.services.core import thresholds_core_service as thresholds
from app.services.views.insights_view_service import alert_rows
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client
from tests.store_rows import event, insert

NOW = datetime.now(UTC).replace(microsecond=0)
# A hook run past the slow-run time, today.
STALLED = NOW - timedelta(minutes=3)


def _ev(name: str, minutes_ago: float, **attrs: AttributeValue) -> ClaudeEvent:
    return event(
        name,
        NOW - timedelta(minutes=minutes_ago),
        attrs,
        session="s1",
        host="host10.example.net",
        repo="luxtokens",
    )


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


@pytest.fixture
def today_reader(reader: FakeReader, monkeypatch: pytest.MonkeyPatch) -> FakeReader:
    """The fake answers Today's checks too (Insights' reads), not only the board's."""
    monkeypatch.setattr(insights, "store", reader)
    seed(reader)
    return reader


def _hook(
    name: str,
    p90_ms: float | None,
    slow_runs: int = 0,
    runs: int = 1000,
    last_run: datetime | None = None,
    last_slow: datetime | None = None,
    total_ms: float = 1000.0,
    repos: tuple[tuple[str, float], ...] = (),
) -> HookLine:
    return HookLine(
        hook=name,
        runs=runs,
        scripts=runs * 10,
        total_ms=total_ms,
        p50_ms=100.0,
        p90_ms=p90_ms,
        slowest_ms=None,
        slow_runs=slow_runs,
        last_run=last_run,
        last_slow=last_slow,
        blocked=0,
        errors=0,
        repos=[RepoTime(repo=r, total_ms=ms) for r, ms in repos],
    )


def _errors(limited: int, others: int) -> list[ErrorLine]:
    return [
        ErrorLine(
            kind=ErrorKind.API_ERROR,
            http_status=429,
            message="",
            count=limited,
            last=NOW,
        ),
        ErrorLine(
            kind=ErrorKind.API_REFUSAL,
            http_status=None,
            message="",
            count=others,
            last=NOW,
        ),
    ]


async def _seed(db: AsyncSession) -> None:
    await insert(
        db,
        # Nine quick Bash hook runs and one of 45 s: past the slow-run time.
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
        # A rate limit twice, an error naming an account, a refusal.
        _ev("api_error", 20, status_code=429, error="Rate limited. Try again later."),
        _ev("api_error", 19, status_code="429", error="Rate limited. Try again later."),
        _ev("api_error", 18, error="This session belongs to someone@example.com"),
        _ev("api_refusal", 17, has_category="true"),
        # Two MCP tries, one failed: 50%.
        _ev("mcp_server_connection", 16, transport_type="stdio", status="failed"),
        _ev("mcp_server_connection", 15, transport_type="stdio", status="connected"),
    )


async def test_a_hook_run_past_the_slow_time_is_counted_and_its_hook_is_red(
    db: AsyncSession,
) -> None:
    await _seed(db)
    found = await insights.InsightsCoreService.read(InsightRange.DAY, NOW)
    [hook] = found.hooks
    assert (hook.hook, hook.runs, hook.slow_runs, hook.slowest_ms) == (
        "PreToolUse:Bash",
        10,
        1,
        45_000.0,
    )
    # The typical run is the quick one: an average (4.6 s) would describe no run at all.
    assert hook.p50_ms == 100.0
    assert thresholds.hook_hot(hook)
    # The last run (30 min ago) and the last slow one (the 45 s run, 50 min ago).
    assert hook.last_run == NOW - timedelta(minutes=30)
    assert hook.last_slow == NOW - timedelta(minutes=50)


async def test_the_errors_claude_reported_are_read_per_kind_status_and_message(
    db: AsyncSession,
) -> None:
    await _seed(db)
    found = await insights.InsightsCoreService.read(InsightRange.DAY, NOW)
    said = [(e.kind, e.http_status, e.message, e.count) for e in found.errors]
    assert said == [
        (ErrorKind.API_ERROR, 429, "Rate limited. Try again later.", 2),
        (ErrorKind.API_ERROR, None, "This session belongs to [email]", 1),
        (ErrorKind.API_REFUSAL, None, "", 1),
    ]


def test_a_hook_is_red_past_its_slow_run_or_with_a_run_past_the_slow_time() -> None:
    limit = settings.thresholds.hook_p90_s * 1000
    assert not thresholds.hook_hot(_hook("quick", limit))
    assert thresholds.hook_hot(_hook("slow", limit + 1))
    assert thresholds.hook_hot(_hook("one long run", 10.0, slow_runs=1))
    assert not thresholds.hook_hot(_hook("unknown", None))
    # A slow hook run a few times costs minutes: not flagged, unless one run stalled.
    least = settings.thresholds.hook_min_runs
    assert not thresholds.hook_hot(_hook("rare", limit * 5, runs=least - 1))
    assert thresholds.hook_hot(_hook("rare", limit + 1, runs=least))
    assert thresholds.hook_hot(_hook("rare stall", 10.0, slow_runs=1, runs=1))


def test_a_tool_fails_too_often_only_over_enough_runs() -> None:
    least = settings.thresholds.tool_min_runs
    share = settings.thresholds.tool_failure_percent
    failed = int(least * share / 100) + 1
    assert thresholds.failure_hot(least, failed)
    assert not thresholds.failure_hot(least - 1, least - 1)  # too few runs to judge
    assert not thresholds.failure_hot(least, 0)
    assert not thresholds.failure_hot(None, None)


def test_mcp_fails_too_often_over_all_its_tries() -> None:
    assert thresholds.mcp_hot(
        [
            Tally(item="stdio", count=10, failures=1),
            Tally(item="web", count=10, failures=1),
        ]
    )
    assert not thresholds.mcp_hot([Tally(item="stdio", count=100, failures=5)])
    assert not thresholds.mcp_hot([])


def _tool(name: str, runs: int, failed: int, last: datetime | None = None) -> ToolUse:
    return ToolUse(
        tool=name,
        runs=runs,
        failed=failed,
        total_ms=1000.0,
        p50_ms=None,
        p90_ms=None,
        slowest_ms=None,
        last_failed=last,
    )


def test_each_thing_past_a_threshold_is_one_line() -> None:
    limits = settings.thresholds
    found = thresholds.findings(
        [
            _hook(
                "PreToolUse:Bash",
                3500.0,
                slow_runs=3,
                runs=12_526,
                total_ms=7_200_000.0,
                repos=(("luxwx", 5_000_000.0), ("luxarch", 2_200_000.0)),
            ),
            _hook("Stop", 10.0),
            _hook("PreToolUse:Monitor", 5600.0, runs=37),
        ],
        [_tool("Bash", 40, 4), _tool("Read", 40, 0)],
        [Tally(item="stdio", count=10, failures=3)],
        _errors(limits.rate_limits_per_day, limits.errors_per_day),
    )
    assert [a.line for a in found] == [
        "hooks: 2.0 h waiting, most PreToolUse:Bash (luxwx)",
        "tool Bash: 4 of 40 runs failed",
        "MCP: 3 of 10 connections failed",
        f"rate limited {limits.rate_limits_per_day} times",
        f"{limits.errors_per_day} other errors from Claude",
    ]
    assert thresholds.findings([], [], [], []) == []


def test_the_hooks_past_a_threshold_are_one_alert_led_by_the_time_they_held_the_agents() -> (
    None
):
    stalled, ran = NOW - timedelta(minutes=50), NOW - timedelta(minutes=2)
    [found] = thresholds.findings(
        [
            _hook(
                "PreToolUse:Bash",
                7500.0,
                slow_runs=2,
                runs=7411,
                last_run=ran,
                last_slow=stalled,
                total_ms=31_000_000.0,
                repos=(("luxarch", 19_000_000.0), ("luxwx", 12_000_000.0)),
            ),
            _hook(
                "PostToolUse:Bash",
                12_900.0,
                slow_runs=312,
                runs=7147,
                last_run=ran,
                last_slow=ran,
                total_ms=46_700_000.0,
                repos=(
                    ("luxwx", 15_000_000.0),
                    ("luxarch", 14_000_000.0),
                    ("bb-boutique", 6_000_000.0),
                    ("luxtaste", 3_000_000.0),
                ),
            ),
            _hook("Stop", 10.0),  # quick: not in it
        ],
        [],
        [],
        [],
    )
    assert (found.title, found.section, found.last) == (
        "Hooks hold your agents",
        "hooks",
        ran,
    )
    # Led by the time held, then the repos it was spent in, the most first.
    assert found.detail == "21.6 h of waiting, most in luxarch, luxwx, bb-boutique"
    # Each hook ranked by its time: hooks per event, its slow run, its stalls, its repos.
    assert found.items == [
        "PostToolUse:Bash: 13.0 h over 7,147 runs · 10 hooks each · 1 in 10 take 12.9 s or"
        " more · 312 over 30 s · in luxwx 4.2 h, luxarch 3.9 h, bb-boutique 1.7 h",
        "PreToolUse:Bash: 8.6 h over 7,411 runs · 10 hooks each · 1 in 10 take 7.5 s or"
        " more · 2 over 30 s · in luxarch 5.3 h, luxwx 3.3 h",
    ]
    # Once, pointing at the repos' hook settings; a stall says what it is.
    assert ".claude/settings.json" in found.advice
    assert "hangs or waits on the network" in found.advice


def test_a_length_of_time_reads_in_hours_minutes_or_seconds() -> None:
    assert thresholds.spent(46_700_000.0) == "13.0 h"
    assert thresholds.spent(2_520_000.0) == "42 min"
    assert thresholds.spent(8_300.0) == "8.3 s"


def test_rate_limits_and_errors_are_alerts_only_past_their_threshold_a_day() -> None:
    limits = settings.thresholds
    below = _errors(limits.rate_limits_per_day - 1, limits.errors_per_day - 1)
    assert thresholds.findings([], [], [], below) == []
    at = _errors(limits.rate_limits_per_day, limits.errors_per_day)
    assert [a.title for a in thresholds.findings([], [], [], at)] == [
        "Rate limited",
        "Errors from Claude",
    ]
    # Over a week, a day's threshold seven times over.
    assert thresholds.findings([], [], [], at, days=7) == []
    week = _errors(limits.rate_limits_per_day * 7, limits.errors_per_day * 7)
    assert len(thresholds.findings([], [], [], week, days=7)) == 2


def test_each_alert_says_when_and_what_to_do_and_where_insights_shows_it() -> None:
    stalled, ran = NOW - timedelta(minutes=50), NOW - timedelta(minutes=2)
    found = thresholds.findings(
        [
            _hook(
                "PreToolUse:Bash", 10.0, slow_runs=1, last_run=ran, last_slow=stalled
            ),
            _hook("Stop", 4000.0, runs=500, last_run=stalled),
        ],
        [_tool("Bash", 40, 4, ran)],
        [Tally(item="stdio", count=10, failures=3)],
        [
            ErrorLine(
                kind=ErrorKind.API_ERROR,
                http_status=429,
                message="",
                count=settings.thresholds.rate_limits_per_day,
                last=ran,
            )
        ],
    )
    said = [(a.tone, a.title, a.last, a.section) for a in found]
    assert said == [
        # A stall is timed by its last slow run, a slow hook by its last run: the latest of them.
        (AlertTone.LOOK, "Hooks hold your agents", stalled, "hooks"),
        (AlertTone.FAILING, "Bash fails often", ran, "tools"),
        # A try with no time known.
        (AlertTone.FAILING, "MCP servers fail to connect", None, "mcp"),
        (AlertTone.LOOK, "Rate limited", ran, "errors"),
    ]
    assert all(a.advice and a.detail for a in found)


async def test_insights_marks_what_is_past_a_threshold_and_lists_the_errors(
    db: AsyncSession, admin_client: httpx.AsyncClient
) -> None:
    await _seed(db)
    html = (await admin_client.get("/insights")).text
    look = html.split("<h2>needs a look</h2>")[1].split("</section>")[0]
    assert '<ul class="alert-list"' in look
    assert "Hooks hold your agents" in look and "1 over 30 s" in look
    # The repo the hook's time was spent in.
    assert "in luxtokens 45.9 s" in look
    assert "1 of 2 connections failed" in look
    # Each alert links to its section below.
    assert 'href="#hooks"' in look and 'id="hooks"' in html
    assert 'href="#mcp"' in look and 'id="mcp"' in html
    assert '<span class="clip hot">PreToolUse:Bash</span>' in html
    assert "failing often · " in html
    assert "API error 429: Rate limited. Try again later." in html
    assert "someone@example.com" not in html


async def test_today_says_what_is_past_a_threshold_in_one_line_each(
    client: httpx.AsyncClient, today_reader: FakeReader
) -> None:
    reader = today_reader
    reader.answer(
        insights.TODAY_TIMINGS,
        [
            {
                "name": "hook_execution_complete",
                "item": "PreToolUse:Bash",
                "n": 900,
                "hooks_run": 8100,
                "duration_ms_sum": 900000,
                "p50": 90.0,
                "p90": 4400.0,
                "slow": 2,
                "last": NOW - timedelta(minutes=1),
                "last_slow": STALLED,
            }
        ],
    )
    reader.answer(
        insights.TODAY_HOOK_REPOS,
        [
            {"item": "PreToolUse:Bash", "repo": "luxarch", "duration_ms_sum": 180000},
            {"item": "PreToolUse:Bash", "repo": "luxwx", "duration_ms_sum": 720000},
        ],
    )
    limited = settings.thresholds.rate_limits_per_day
    reader.answer(
        insights.TODAY_ERRORS,
        [
            {
                "name": "api_error",
                "status": "429",
                "message": "",
                "n": limited,
                "_time": NOW,
            }
        ],
    )
    html = (await client.get("/")).text
    # Its own section under the header's chart: the header (title, figures, chart) is untouched.
    header = html.split('<figure class="spark">')[0]
    assert "alert" not in header
    look = html.split("<h2>needs a look</h2>")[1].split("</section>")[0]
    assert "past a limit today" in html.split("<h2>needs a look</h2>")[1][:200]
    assert '<span class="alert-title">Hooks hold your agents</span>' in look
    assert "15 min of waiting, most in luxwx" in look
    assert (
        "<li>PreToolUse:Bash: 15 min over 900 runs · 9 hooks each · 1 in 10 take 4.4 s or"
        " more · 2 over 30 s · in luxwx 12 min, luxarch 3 min</li>"
    ) in look
    # When: the last stalled run, in the display zone; what to do; where to look.
    at = STALLED.astimezone(ZoneInfo(settings.default_timezone))
    assert f'last <span class="clock-12">{at:%-I:%M %p}</span>' in look
    assert "hangs or waits on the network" in look
    assert 'href="/insights?range=today#hooks"' in look
    assert '<span class="alert-title">Rate limited</span>' in look
    assert 'href="/insights?range=today#errors"' in look


async def test_today_shows_no_alert_line_when_nothing_is_past(
    client: httpx.AsyncClient, today_reader: FakeReader
) -> None:
    html = (await client.get("/")).text
    assert 'class="alert-list"' not in html and "needs a look" not in html


async def test_today_shows_no_alert_line_when_its_checks_cannot_be_read(
    client: httpx.AsyncClient, today_reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unread(_now: datetime) -> None:
        return None

    monkeypatch.setattr(insights.InsightsCoreService, "today", staticmethod(unread))
    r = await client.get("/")
    assert r.status_code == 200 and 'class="alert-list"' not in r.text


async def test_a_range_s_raw_figures_are_read_once_in_five_minutes(
    today_reader: FakeReader,
) -> None:
    """Over 30 days the raw events take seconds to read: a page load inside TIMINGS_TTL reuses
    the figures and the repos beside them, one after it reads both again."""
    read = insights.InsightsCoreService.read
    await read(InsightRange.MONTH, NOW)
    await read(InsightRange.MONTH, NOW + timedelta(minutes=4))
    assert today_reader.sent.count("timings") == 1
    await read(InsightRange.WEEK, NOW + timedelta(minutes=4))  # another range: its own
    await read(InsightRange.MONTH, NOW + insights.TIMINGS_TTL)
    assert today_reader.sent.count("timings") == 3
    assert today_reader.sent.count("hook repos") == 3


async def test_today_s_raw_figures_are_read_once_a_minute(
    today_reader: FakeReader,
) -> None:
    """As often as Today's own checks: an alert's link opens a page that has it."""
    read = insights.InsightsCoreService.read
    noon = NOW.replace(hour=18, minute=0, second=0)
    await read(InsightRange.TODAY, noon)
    await read(InsightRange.TODAY, noon + timedelta(seconds=59))
    assert today_reader.sent.count("timings") == 1
    await read(InsightRange.TODAY, noon + insights.TODAY_TTL)
    assert today_reader.sent.count("timings") == 2


def test_a_run_of_alerts_with_the_same_advice_says_it_once_under_the_last() -> None:
    found = thresholds.findings(
        [],
        [_tool("Bash", 40, 4, NOW), _tool("Edit", 40, 4, NOW)],
        [],
        [],
    )
    rows = alert_rows(found, lambda section: f"#{section}")
    assert [bool(r.advice) for r in rows] == [False, True]
    assert rows[1].advice == found[1].advice


def test_several_hooks_past_a_threshold_are_one_row_with_their_lines() -> None:
    found = thresholds.findings(
        [
            _hook("PostToolUse:Bash", 10.0, slow_runs=2, total_ms=2000.0),
            _hook("PreToolUse:Bash", 10.0, slow_runs=1),
            _hook("Stop", 4000.0, runs=500),
        ],
        [],
        [],
        [],
    )
    [row] = alert_rows(found, lambda section: f"#{section}")
    assert row.title == "Hooks hold your agents" and row.advice
    # The most time first; a tie by name.
    assert [i.split(" · ")[0] for i in row.items] == [
        "PostToolUse:Bash: 2.0 s over 1,000 runs",
        "PreToolUse:Bash: 1.0 s over 1,000 runs",
        "Stop: 1.0 s over 500 runs",
    ]
