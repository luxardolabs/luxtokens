"""Today's 30 s refresh (`/panel`): what it says when a read of its own fails or hangs, how many
reads many open tabs make, a refresh that gets no answer, and a section that comes back."""

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import BreakdownDimension, HostSpan
from app.schemas.usage_schema import Kept, UsageSnapshot
from app.services.core import insights_core_service as insights
from app.services.core import kept_read_core_service as kept_read
from app.services.core.host_pins_core_service import HostPinsCoreService
from app.services.core.insights_core_service import InsightsCoreService
from app.services.core.kept_read_core_service import KeptReadCoreService
from app.services.core.usage_api_core_service import UsageApiCoreService
from app.services.core.usage_core_service import usage_core_service
from app.services.core.usage_store_core_service import StoreRead
from tests.conftest import FakeReader, signed_in_client, store_down
from tests.test_adversarial_web_routers_admin_router_panel import (
    send_events,
    send_points,
)

JS = Path(__file__).resolve().parents[1] / "app" / "static" / "js"
COST = "claude_code.cost.usage"
HTMX = {"HX-Request": "true"}
# Noon in Chicago, a Wednesday.
NOON = datetime(2026, 12, 16, 18, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def client(
    db: AsyncSession, hosts: FakeReader
) -> AsyncIterator[httpx.AsyncClient]:
    InsightsCoreService.forget()
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c
    InsightsCoreService.forget()


class Reads:
    """The insights' store: the real one, or (`fail`) one whose named reads fail after `hang` s."""

    def __init__(self, fail: tuple[StoreRead, ...] = (), hang: float = 0.0) -> None:
        self.real = insights.store
        self.fail, self.hang = fail, hang
        self.failed: list[str] = []

    async def query(
        self, read: StoreRead, params: Mapping[str, object] | None = None
    ) -> list[dict[str, object]]:
        if read in self.fail:
            await asyncio.sleep(self.hang)
            self.failed.append(read.name)
            raise store_down()
        return await self.real.query(read, params)


class Empty:
    """A store that answers no rows after a moment, and counts each read."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def query(
        self, read: StoreRead, params: Mapping[str, object] | None = None
    ) -> list[dict[str, object]]:
        self.sent.append(read.name)
        await asyncio.sleep(0.02)
        return []


async def _busy_day(client: httpx.AsyncClient) -> None:
    """An active session, and a tool that failed all of its 25 runs."""
    await send_points(client, COST, [(3.75, {"session.id": "s1"})])
    await send_events(
        client,
        [
            ("tool_result", {"tool_name": "Bash", "success": "false", "n": i})
            for i in range(25)
        ]
        + [
            (
                "api_request",
                {
                    "session.id": "s1",
                    "query_source": "repl_main_thread",
                    "input_tokens": 9000,
                },
            )
        ],
    )


# ── 1. A read of the refresh's own fails ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("failing", [False, True], ids=["control-read", "read-fails"])
async def test_a_failed_checks_read_does_not_look_like_all_clear(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, failing: bool
) -> None:
    await _busy_day(client)
    first = (await client.get("/")).text
    assert "Bash fails often" in first
    InsightsCoreService.forget()  # a minute later: what is held is past its time
    monkeypatch.setattr(
        insights, "store", Reads((insights.TODAY_TIMINGS,) if failing else ())
    )
    panel = (await client.get("/panel", headers=HTMX)).text
    assert "$3.75" in panel
    assert ("Bash fails often" in panel) is not failing
    assert ("alerts unavailable right now" in panel) is failing


@pytest.mark.parametrize("failing", [False, True], ids=["control-read", "read-fails"])
async def test_a_failed_context_read_says_so(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, failing: bool
) -> None:
    await _busy_day(client)
    monkeypatch.setattr(
        insights, "store", Reads((insights.TODAY_CONTEXT_SERIES,) if failing else ())
    )
    panel = (await client.get("/panel", headers=HTMX)).text
    assert ("context chart unavailable right now" in panel) is failing
    assert ('class="context-chart' in panel) is not failing


def _two_minutes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The panels from here on are of two minutes later: what is held is past its time."""
    whole = usage_core_service.snapshot

    async def later(
        breakdown_by: BreakdownDimension, *, span: HostSpan
    ) -> tuple[UsageSnapshot, bool]:
        snap, stale = await whole(breakdown_by, span=span)
        read_at = snap.read_at + timedelta(minutes=2)
        return snap.model_copy(update={"read_at": read_at}), stale

    monkeypatch.setattr(usage_core_service, "snapshot", later)


async def test_a_failed_read_keeps_the_last_good_figures_and_says_of_when(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _busy_day(client)
    first = (await client.get("/")).text
    assert "as of" not in first and "unavailable right now" not in first
    _two_minutes_on(monkeypatch)
    store = Reads((insights.TODAY_CONTEXT_SERIES, insights.TODAY_TIMINGS))
    monkeypatch.setattr(insights, "store", store)
    panel = (await client.get("/panel", headers=HTMX)).text
    assert "Bash fails often" in panel and 'class="context-chart' in panel
    assert "past a limit today · as of <span" in panel
    assert "context, last hour as of <span" in panel
    assert "unavailable right now" not in panel


async def test_no_alert_on_checks_that_are_kept_is_said_too(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "needs a look" not in (await client.get("/")).text
    _two_minutes_on(monkeypatch)
    monkeypatch.setattr(insights, "store", Reads((insights.TODAY_TIMINGS,)))
    panel = (await client.get("/panel", headers=HTMX)).text
    assert "nothing was past a limit then" in panel


async def test_a_context_older_than_the_charts_hour_is_not_drawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(insights, "store", Empty())
    assert await InsightsCoreService.live_context({"s1"}, NOON) is not None
    monkeypatch.setattr(insights, "store", Reads((insights.TODAY_CONTEXT_SERIES,)))
    later = NOON + timedelta(minutes=59)
    held = await InsightsCoreService.live_context({"s1"}, later)
    assert held is not None and held.read_at == NOON
    assert (
        await InsightsCoreService.live_context({"s1"}, NOON + timedelta(hours=1))
        is None
    )


@pytest.mark.parametrize("failing", [False, True], ids=["control-read", "read-fails"])
async def test_a_display_is_told_when_the_checks_are_kept(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, failing: bool
) -> None:
    await InsightsCoreService.today(NOON)
    if failing:
        monkeypatch.setattr(insights, "store", Reads((insights.TODAY_TIMINGS,)))
    answer = await UsageApiCoreService.insights(NOON + timedelta(minutes=2))
    assert answer.stale is failing


# ── 2. Many tabs, and a store that hangs ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("at_once", [False, True], ids=["control-in-turn", "at-once"])
async def test_todays_checks_are_read_once_a_minute_however_many_tabs(
    monkeypatch: pytest.MonkeyPatch, at_once: bool
) -> None:
    InsightsCoreService.forget()
    store = Empty()
    monkeypatch.setattr(insights, "store", store)
    if at_once:
        await asyncio.gather(*(InsightsCoreService.today(NOON) for _ in range(12)))
    else:
        for _ in range(12):
            await InsightsCoreService.today(NOON)
    InsightsCoreService.forget()
    # Each of its reads once.
    assert store.sent and len(store.sent) == len(set(store.sent)), store.sent


async def test_a_failure_is_held_a_moment_then_read_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    down = Reads((insights.TODAY_TIMINGS,))
    monkeypatch.setattr(insights, "store", down)
    for _ in range(3):
        assert await InsightsCoreService.today(NOON) is None
    assert len(down.failed) == 1
    monkeypatch.setattr(kept_read, "KEPT_RETRY_S", 0.0)
    monkeypatch.setattr(insights, "store", Empty())
    checks = await InsightsCoreService.today(NOON)
    assert checks is not None and checks.read_at == NOON


async def test_a_slow_read_runs_on_past_its_callers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kept_read, "KEPT_WAIT_S", 0.01)
    kept: KeptReadCoreService[str, int] = KeptReadCoreService(timedelta(minutes=1))
    answered = asyncio.Event()

    async def read() -> int:
        await answered.wait()
        return 7

    assert await kept.get("k", NOON, read) is None
    answered.set()
    await asyncio.sleep(0.05)
    assert await kept.get("k", NOON, read) == Kept(NOON, 7)


async def test_stopping_the_shared_reads_leaves_none_running() -> None:
    kept: KeptReadCoreService[str, int] = KeptReadCoreService(timedelta(minutes=1))
    begun = asyncio.Event()

    async def never() -> int:
        begun.set()
        await asyncio.Event().wait()
        return 0

    waiting = asyncio.create_task(kept.get("k", NOON, never))
    await begun.wait()
    await kept.stop()
    assert await waiting is None and not kept._running


HANG_S = 2.0


@pytest.mark.parametrize("hang", [0.0, HANG_S], ids=["control-fails-at-once", "hangs"])
async def test_a_hanging_store_does_not_hold_figures_already_read(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, hang: float
) -> None:
    """The board is held in memory; the refresh's own reads then hang until the driver's timeout
    (HANG_S here, DATABASE__COMMAND_TIMEOUT, 60 s, in the app), on every refresh."""
    await _busy_day(client)
    await client.get("/")
    InsightsCoreService.forget()
    store = Reads((insights.TODAY_CONTEXT_SERIES, insights.TODAY_TIMINGS), hang)
    monkeypatch.setattr(insights, "store", store)
    took = []
    for _ in range(2):
        began = time.monotonic()
        panel = await client.get("/panel", headers=HTMX)
        took.append(time.monotonic() - began)
        assert "$3.75" in panel.text
    # One read's wait, not one after the other.
    assert max(took) < 1.8 * HANG_S, (
        f"each refresh waited {[round(t / HANG_S, 1) for t in took]} timeouts: {store.failed}"
    )


# ── 3. A refresh that gets no answer ──────────────────────────────────────────────────────────────


async def test_a_refresh_with_no_answer_does_not_leave_live_on_the_page(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """htmx swaps nothing on a 5xx or a lost connection (its default), so only a script of ours
    can take "live" off the figures it leaves up."""
    await _busy_day(client)
    assert 'live-word">live<' in (await client.get("/")).text

    async def broken(*_: object) -> None:
        # The pins are read beside it, on the one connection every read of a test shares: it
        # fails once they are in, so none is left running under the next request.
        await HostPinsCoreService.pinned()
        raise RuntimeError("broken")

    monkeypatch.setattr(InsightsCoreService, "today", broken)
    answer = await client.get("/panel", headers=HTMX)
    assert answer.status_code == 500 and 'id="panel"' not in answer.text
    assert (
        '{code:"[45]..",swap:false,error:true}'
        in (JS / "vendor" / "htmx.min.js").read_text()
    )
    script = (JS / "live.js").read_text()
    for name in ("htmx:sendError", "htmx:responseError", "htmx:timeout"):
        assert f'"{name}"' in script, name
    assert 'live.classList.replace("ok", "stale");' in script
    # The word it rewrites is the element the panel draws it in.
    assert 'live.querySelector(".live-word").textContent = "stale";' in script
    page = (await client.get("/trends")).text
    assert "/static/js/live.js" in page


async def test_the_panels_requests_end_and_a_click_outruns_a_refresh(
    client: httpx.AsyncClient,
) -> None:
    """The panel's requests time out, a toggle's click replaces a refresh in flight, and every
    button that a refresh redraws has an id of its own, by which htmx keeps the focus on it."""
    await _busy_day(client)
    tags = Tags()
    tags.feed((await client.get("/panel", headers=HTMX)).text)
    root = next(a for _, a in tags.seen if a.get("id") == "panel")
    assert json.loads(root["hx-request"] or "") == {"timeout": 20000}
    buttons = [a for t, a in tags.seen if t == "button"]
    clicks = [a for a in buttons if "hx-get" in a]
    assert clicks and {a.get("hx-sync") for a in clicks} == {"#panel:replace"}
    named = [a for a in buttons if "data-alert-unsnooze" not in a]
    ids = [a.get("id") or "" for a in named]
    assert all(ids) and len(set(ids)) == len(ids), ids
    # Settling puts the server's attributes back on them: the script sets its own again after it.
    assert "htmx:afterSettle" in (JS / "section-order.js").read_text()


# ── 4. A section that comes back ──────────────────────────────────────────────────────────────────

SHOWN = ["share", "active", "by", "detail", "requests"]


def _merged(order: list[str], every: list[str]) -> list[str]:
    """section-order.js `merged`, line for line."""
    out = list(order)
    for i, key in enumerate(every):
        if key not in out:
            before = next((k for k in reversed(every[:i]) if k in out), None)
            out.insert(0 if before is None else out.index(before) + 1, key)
    return out


def _moved(stored: list[str], shown: list[str], key: str, step: int) -> list[str]:
    """section-order.js `move`: the order it stores."""
    shown = list(shown)
    i = shown.index(key)
    shown[i], shown[i + step] = shown[i + step], shown[i]
    return _merged(shown, stored)


def test_the_script_orders_sections_as_the_tests_here_do() -> None:
    script = (JS / "section-order.js").read_text()
    for line in (
        "all.forEach((key, i) => {",
        "const before = all.slice(0, i).reverse().find((k) => out.includes(k));",
        "out.splice(before === undefined ? 0 : out.indexOf(before) + 1, 0, key);",
        "[shown[i], shown[j]] = [shown[j], shown[i]];",
        "writeOrder(page, merged(shown, readOrder(page)));",
        "const rank = new Map(merged(order, keys).map((key, i) => [key, i]));",
    ):
        assert line in script, line


@pytest.mark.parametrize(
    "alerts_shown", [True, False], ids=["control-shown", "none-today"]
)
@pytest.mark.parametrize("stored", [[], ["alerts", *SHOWN]], ids=["new", "had-order"])
def test_a_move_on_a_quiet_day_keeps_the_alerts_first(
    stored: list[str], alerts_shown: bool
) -> None:
    """A section not drawn at a move keeps its place for when it comes back. The reader moves
    "today by" up; later a tool starts failing."""
    page = ["alerts", *SHOWN]
    after = _moved(stored, page if alerts_shown else SHOWN, "by", -1)
    assert _merged(after, page) == [
        "alerts",
        "share",
        "by",
        "active",
        "detail",
        "requests",
    ]


def test_a_hidden_section_between_others_comes_back_after_the_one_before_it() -> None:
    stored = ["requests", "alerts", "hosts", *SHOWN[:-1]]
    after = _moved(stored, ["requests", *SHOWN[:-1]], "active", -1)
    assert after == ["requests", "alerts", "hosts", "active", "share", "by", "detail"]


# ── 5. Held ───────────────────────────────────────────────────────────────────────────────────────


class Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.seen.append((tag, dict(attrs)))


async def test_held_hostile_names_in_alerts_stay_text_and_marks_parse(
    client: httpx.AsyncClient,
) -> None:
    bad = "x'y'\\\"><img src=x onerror=alert(1) hx-get=/logout>{{7*7}}"
    await send_events(
        client,
        [
            ("tool_result", {"tool_name": bad, "success": "false", "n": i})
            for i in range(25)
        ]
        + [
            (
                "hook_execution_complete",
                {
                    "hook_name": bad,
                    "total_duration_ms": 31_000,
                    "vcs.repository.name": bad,
                },
            )
        ],
    )
    page, panel = (
        (await client.get("/")).text,
        (await client.get("/panel", headers=HTMX)).text,
    )
    for html in (page, panel):
        tags = Tags()
        tags.feed(html)
        assert not [t for t, a in tags.seen if t == "img" or "onerror" in a]
        assert {a["hx-get"] for _, a in tags.seen if "hx-get" in a} <= {
            h
            for _, a in tags.seen
            if (h := a.get("hx-get")) and h.startswith("/panel?")
        }
        marks = [a["data-alert-mark"] for _, a in tags.seen if "data-alert-mark" in a]
        assert len(marks) == 2 and all(json.loads(m or "") for m in marks)
        # htmx looks each id up in a quoted selector.
        ids = [a["id"] or "" for _, a in tags.seen if "id" in a]
        assert not [i for i in ids if re.search(r"[\s'\"\\<>]", i)], ids
    # The refresh is the page's own panel, but for the time it was read at.
    clock = re.compile(r'<span class="(live|clock)[^<]*(<span[^<]*)?')
    drawn = page[page.index('<div id="panel"') :]
    assert clock.sub("", panel).split("<footer")[0].strip() in clock.sub("", drawn)


@pytest.mark.parametrize(
    "midnight",
    [
        datetime(2026, 12, 17, 6, tzinfo=UTC),
        datetime(2027, 3, 15, 5, tzinfo=UTC),
        datetime(2027, 11, 8, 6, tzinfo=UTC),
    ],
    ids=["plain", "after-23h-day", "after-25h-day"],
)
async def test_held_a_tab_open_over_midnight_starts_the_checks_again(
    monkeypatch: pytest.MonkeyPatch, midnight: datetime
) -> None:
    InsightsCoreService.forget()
    asked: list[object] = []

    class Store(Empty):
        async def query(
            self, read: StoreRead, params: Mapping[str, object] | None = None
        ) -> list[dict[str, object]]:
            asked.append((params or {})["start"])
            return []

    monkeypatch.setattr(insights, "store", Store())
    await InsightsCoreService.today(midnight - timedelta(seconds=5))
    before = list(asked)
    asked.clear()
    await InsightsCoreService.today(midnight + timedelta(seconds=5))
    InsightsCoreService.forget()
    assert before and midnight not in before
    assert len(asked) == len(before) and set(asked) == {midnight}
