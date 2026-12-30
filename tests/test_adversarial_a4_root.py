"""Today (`/`): its figures against sums taken from the rows themselves, the sections that must
agree with each other on one page, how hosts are named, hostile tags, and an empty or first-day
store."""

import random
import re
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache_prices import CACHE_PRICES, LONG_PROMPT
from app.core.config import settings
from app.models.enum_model import BreakdownDimension
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric
from app.services.core import usage_core_service as core
from app.services.core.usage_order_core_service import host_names
from tests.conftest import FakeReader, signed_in_client
from tests.store_rows import (
    COMMITS,
    COST,
    LINES,
    SESSIONS,
    TOKENS,
    cost,
    event,
    insert,
    metric,
)
from tests.test_adversarial_web_routers_admin_router_panel import (
    send_events,
    send_points,
)

ZONE = ZoneInfo("America/Chicago")
OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5"
HAIKU = "claude-haiku-5-5"
MAIN = "repl_main_thread"
NOON = datetime(2026, 12, 16, 18, 0, tzinfo=UTC)
REPO = BreakdownDimension.REPO
CSS = Path("app/static/css/input.css").read_text()


def chicago(
    year: int, month: int, day: int, hour: int = 0, minute: int = 0
) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=ZONE).astimezone(UTC)


@pytest.fixture
async def client(
    db: AsyncSession, hosts: FakeReader
) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


def _section(page: str, title: str) -> str:
    """The page from a section's heading to the next one."""
    return re.split(rf"<h2[^>]*>\s*{title}\s*</h2>", page)[1].split("<h2")[0]


# ── 1. The day's event figures beside the live ones ──────────────────────────────────────────────


@pytest.mark.parametrize("opened_before", [False, True], ids=["control", "open-page"])
async def test_a_page_never_says_no_request_beside_a_request(
    client: httpx.AsyncClient, opened_before: bool
) -> None:
    """A page open on an empty day (a new install, or just after midnight), then the first
    session works: its request is listed and its spend counted, so "no request yet today", no
    hook time and "0 runs" are false."""
    if opened_before:
        assert "no request yet today" in (await client.get("/")).text
    await send_points(client, COST, [(3.0, {"session.id": "s1"})])
    asked = {"session.id": "s1", "model": OPUS, "query_source": MAIN}
    await send_events(
        client,
        [
            ("api_request", {**asked, "input_tokens": 9000, "duration_ms": 900}),
            (
                "hook_execution_complete",
                {"session.id": "s1", "hook_name": "h", "total_duration_ms": 45_000},
            ),
        ],
    )
    await core.usage_core_service.read_now()
    page = (await client.get("/")).text
    assert '<span class="stat-value">$3.00</span>' in page
    assert '<ul class="rows ticker">' in page
    row = page.split('<ul class="rows active">')[1].split("</ul>")[0]
    said = (
        "no request yet today" in page,
        "45.0s" in row,
        re.findall(r"hooks today[^<]*", page),
    )
    assert said == (False, True, ["hooks today 45.0s over 1 runs"]), said


@pytest.mark.parametrize("began_after", [False, True], ids=["before", "after"])
async def test_a_session_newer_than_the_hook_figures_has_no_hook_time_yet(
    db: AsyncSession, hosts: FakeReader, began_after: bool
) -> None:
    """The day's hooks were read at noon. A session they could not hold shows "–", never 0; one
    already running then, with no hook, shows 0."""
    await insert(
        db,
        event("api_request", NOON - timedelta(hours=1), {"model": OPUS}, session="s0"),
        cost(NOON - timedelta(minutes=1), 1.0, session="old"),
        cost(NOON + timedelta(minutes=1), 1.0, session="new" if began_after else "old"),
    )
    service = core.UsageCoreService()
    await service.snapshot(REPO, NOON)
    snap, _ = await service.snapshot(REPO, NOON + timedelta(minutes=2))
    shown = {s.session_id: s.hook_ms for s in snap.active}
    assert shown == ({"old": 0, "new": None} if began_after else {"old": 0})


async def test_the_empty_day_is_read_again_once_a_day(reader: FakeReader) -> None:
    """A listed request the day's reads never count makes one more day read, not one a refresh."""
    service = core.usage_core_service
    reader.answer(core.Q_REQUESTS, [{"_time": NOON, "_value": "{}"}])
    for n in range(4):
        await service.snapshot(REPO, NOON + timedelta(seconds=15 * n))
    slices = len(core.day_slices(core.windows_for(NOON, ZONE).today, NOON))
    assert slices < len(reader.params_of(core.Q_CACHE)) <= 2 * (slices + 1)


# ── 2. Parts and totals of one page ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("sources", [4, 6], ids=["control-4", "6"])
async def test_every_part_of_main_vs_subagent_has_a_color(
    client: httpx.AsyncClient, sources: int
) -> None:
    names = [MAIN, "agent:builtin:Explore", "agent:builtin:Plan", "auxiliary"]
    names += ["agent:custom:reviewer", "compact"]
    await send_points(
        client, COST, [(1.0, {"query_source": n}) for n in names[:sources]]
    )
    share = _section((await client.get("/")).text, "main vs subagent")
    drawn = re.findall(r'class="seg (seg-\d+)"', share)
    # The four largest by rank, every part after them in the fifth color.
    ranks = [f"seg-{min(rank, 5)}" for rank in range(1, sources + 1)]
    assert drawn == ranks == re.findall(r'class="key (seg-\d+)"', share)
    for part in ranks:
        assert f"\n.{part} {{ background: var(--" in CSS, part
        assert f"\n.key.{part}::before {{ background: var(--" in CSS, part


@pytest.mark.parametrize("model", [OPUS, "claude-opus-9"], ids=["control", "unpriced"])
async def test_a_saving_nobody_knows_is_not_zero(
    client: httpx.AsyncClient, model: str
) -> None:
    """docs/reference/figures.md: "A model the release does not know shows –", and "–" is a
    figure that is not known, as opposed to zero."""
    await send_events(
        client,
        [
            (
                "api_request",
                {"model": model, "input_tokens": 10, "cache_read_tokens": 90_000_000},
            )
        ],
    )
    page = (await client.get("/")).text
    aside = re.findall(r"from cache · (\S+) saved", page)
    assert aside == (["$342.00"] if model == OPUS else ["–"])


# ── 3. Where a session is now ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("before", [OPUS, SONNET], ids=["control", "switched"])
async def test_the_strip_is_its_rows_color_after_a_switch_inside_a_minute(
    client: httpx.AsyncClient, db: AsyncSession, before: str
) -> None:
    minute = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=1)

    def asked(second: int, model: str) -> ClaudeEvent:
        return event(
            "api_request",
            minute + timedelta(seconds=second),
            {"model": model, "query_source": MAIN, "input_tokens": 90_000},
            session="s1",
        )

    await insert(
        db,
        cost(minute, 1.0, session="s1", host="h", repo="r"),
        asked(10, before),
        asked(40, OPUS),
    )
    page = (await client.get("/")).text
    rows = page.split('<ul class="rows active">')[1].split("</ul>")[0]
    row = re.findall(r'class="model m-(\d)"', rows)
    assert row == ["1"]
    assert re.findall(r'class="agent m-(\d)', page) == row


# ── 4. Hosts ─────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "names", [["pi.lan", "nas.lan"], ["pi.lan", "pi.office"]], ids=["control", "alike"]
)
async def test_two_machines_are_told_apart(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, names: list[str]
) -> None:
    monkeypatch.setattr(settings, "metric_hosts", names)
    page = (await client.get("/")).text
    shown = re.findall(r'data-host-toggle="([^"]*)"', page)
    assert sorted(shown) == (names if "pi.office" in names else ["nas", "pi"])
    assert sorted(re.findall(r'data-host="([^"]*)"', page)) == sorted(shown)


@pytest.mark.parametrize(
    ("hosts_seen", "shown"),
    [
        (["host10.example.net", "host11.example.net"], ["host10", "host11"]),
        (["pi.lan", "pi.office", "nas.lan"], ["pi.lan", "pi.office", "nas"]),
        (["192.168.1.5", "192.168.1.6"], ["192.168.1.5", "192.168.1.6"]),
        (["10.0.0.7"], ["10.0.0.7"]),
        # One machine, named with its domain by one sender and without by another.
        (["pi", "pi.lan"], ["pi", "pi"]),
        (["(none)", ""], ["(none)", ""]),
    ],
)
def test_a_host_is_named_by_its_first_label_unless_two_share_it(
    hosts_seen: list[str], shown: list[str]
) -> None:
    names = host_names(hosts_seen)
    assert [names[h] for h in hosts_seen] == shown


async def test_a_host_has_one_name_in_every_section(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "metric_hosts", ["pi.lan", "pi.office"])
    await send_points(
        client, COST, [(1.0, {"session.id": "s1", "host.name": "pi.lan"})]
    )
    await send_events(client, [("api_request", {"model": OPUS, "host.name": "pi.lan"})])
    page = (await client.get("/")).text
    assert "<span>pi.lan</span>" in _section(page, "active now")
    assert '<span class="dim wide">pi.lan</span>' in _section(page, "last requests")


# ── 5. A zone whose clocks go back over midnight ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("zone", "now", "midnight"),
    [
        # 2027-10-31: 01:00 (+00) goes back to 00:00 (-01).
        ("Atlantic/Azores", "2027-10-31T12:00", "2027-10-31T00:00"),
        ("Atlantic/Azores", "2027-10-31T01:30", "2027-10-31T00:00"),
        ("America/Chicago", "2027-11-07T07:30", "2027-11-07T05:00"),
    ],
    ids=["control-later", "second-00:30", "control-chicago-second-01:30"],
)
def test_today_starts_at_the_first_midnight(zone: str, now: str, midnight: str) -> None:
    at = datetime.fromisoformat(now).replace(tzinfo=UTC)
    start = core.windows_for(at, ZoneInfo(zone)).today
    assert start == datetime.fromisoformat(midnight).replace(tzinfo=UTC)


# ── 6. Every figure against the rows ─────────────────────────────────────────────────────────────

NAMES = [None, "", "(none)", "a", "<b>x</b>", "'; --", "é" * 40, "other", "\\", "%s"]
KINDS: dict[str, list[str | None]] = {
    TOKENS: ["input", "output", "cacheRead", "cacheCreation", "odd", None],
    LINES: ["added", "removed", None],
}


def _by(
    rows: Iterable[ClaudeMetric], key: Callable[[ClaudeMetric], object]
) -> dict[object, float]:
    out: dict[object, float] = defaultdict(float)
    for r in rows:
        out[key(r) or "(none)"] += r.value
    return dict(out)


def _of(e: ClaudeEvent, key: str) -> int:
    return int(str(e.attributes[key]))


def _saved(e: ClaudeEvent) -> float:
    """What caching saved on one request: all of it as plain input, less what it cost."""
    plain, read = _of(e, "input_tokens"), _of(e, "cache_read_tokens")
    w5, w1 = _of(e, "cache_creation_5m_tokens"), _of(e, "cache_creation_1h_tokens")
    prompt = plain + read + w5 + w1
    price = CACHE_PRICES[str(e.attributes["model"])][int(prompt > LONG_PROMPT)]
    paid = plain * price.input + read * price.read
    paid += w5 * price.write_5m + w1 * price.write_1h
    return (prompt * price.input - paid) / 1e6


def _some_metric(rng: random.Random, at: datetime) -> ClaudeMetric:
    name = rng.choice([COST, COST, TOKENS, LINES, COMMITS, SESSIONS])
    return metric(
        name,
        at,
        rng.randint(1, 80) / (8 if name == COST else 1),
        session=rng.choice(["s1", "s2", "", None]),
        host=rng.choice(NAMES),
        repo=rng.choice(NAMES),
        model=rng.choice([OPUS, SONNET, None, "x"]),
        kind=rng.choice(KINDS.get(name, [None])),
        **{
            "query_source": rng.choice(["main", "subagent", ""]),
            "skill.name": rng.choice(["sk", "", "(none)"]),
            "user.email": rng.choice(["", "a@b.c"]),
            "user.id": rng.choice(["", "u1"]),
        },
    )


def _some_events(rng: random.Random, at: datetime) -> list[ClaudeEvent]:
    return [
        event(
            "api_request",
            at,
            {
                "model": rng.choice([OPUS, HAIKU, SONNET]),
                "input_tokens": str(rng.randint(0, 90_000)),
                "cache_read_tokens": rng.randint(0, 90_000),
                "cache_creation_5m_tokens": rng.randint(0, 9000),
                "cache_creation_1h_tokens": rng.randint(0, 9000),
                "duration_ms": 10,
            },
        ),
        event(
            "hook_execution_complete",
            at,
            {"total_duration_ms": rng.randint(0, 900)},
            session=rng.choice(["s1", "s2", None]),
        ),
        event(
            "tool_result",
            at,
            {
                "tool_name": rng.choice(["Bash", "Read"]),
                "success": rng.choice(["true", "false"]),
                "duration_ms": rng.randint(0, 900),
            },
        ),
    ]


@pytest.mark.parametrize(
    "now",
    [
        chicago(2027, 2, 1, 0, 40),
        chicago(2027, 3, 14, 23, 30),
        chicago(2027, 3, 15, 0, 5),
        chicago(2027, 11, 7, 23, 59),
        chicago(2027, 11, 1, 9, 0),
    ],
    ids=["first-of-month", "spring-day", "monday", "autumn-day", "monday-the-first"],
)
async def test_every_figure_is_the_rows_own(
    db: AsyncSession, hosts: FakeReader, now: datetime
) -> None:
    rng = random.Random(now.isoformat())
    today = now.astimezone(ZONE).date()
    midnight = chicago(today.year, today.month, today.day)
    times = [midnight - timedelta(microseconds=1), midnight]
    times += [now - timedelta(minutes=rng.uniform(0.01, 2600)) for _ in range(500)]
    metrics = [_some_metric(rng, at) for at in times]
    events = [e for at in times for e in _some_events(rng, at)]
    await insert(db, *metrics, *events)

    day = [m for m in metrics if m.time >= midnight]
    spent = [m for m in day if m.name == COST]
    service = core.UsageCoreService()
    snap, _ = await service.snapshot(REPO, now)
    tags: dict[BreakdownDimension, Callable[[ClaudeMetric], object]] = {
        BreakdownDimension.REPO: lambda m: m.repository,
        BreakdownDimension.HOST: lambda m: m.host_name,
        BreakdownDimension.MODEL: lambda m: m.model,
        BreakdownDimension.SKILL: lambda m: m.attributes["skill.name"],
        BreakdownDimension.USER: lambda m: (
            m.attributes["user.email"] or m.attributes["user.id"]
        ),
    }
    for by, tag in tags.items():
        view, stale = await service.snapshot(by, now)
        assert not stale
        shown: dict[object, float] = defaultdict(float)
        for b in view.breakdown:
            shown[b.label] += b.usd or 0
        assert dict(shown) == _by(spent, tag), by

    monday = today - timedelta(days=today.weekday())
    costs = [m for m in metrics if m.name == COST]

    def since(first: object) -> float:
        return sum(
            m.value for m in costs if str(m.time.astimezone(ZONE).date()) >= str(first)
        )

    assert snap.spend.today == since(today)
    assert snap.spend.week == since(monday)
    assert snap.spend.month == since(today.replace(day=1))
    hour, six = now - timedelta(hours=1), now - timedelta(hours=6)
    assert snap.rate_hour == sum(m.value for m in costs if m.time >= hour)
    assert sum(p.usd or 0 for p in snap.spark) == sum(
        m.value for m in costs if m.time >= six
    )
    assert {s.source: s.usd for s in snap.share} == _by(
        spent, lambda m: m.attributes["query_source"]
    )
    types = _by([m for m in day if m.name == TOKENS], lambda m: m.type)
    assert snap.tokens.input == types.pop("input", 0)
    assert snap.tokens.output == types.pop("output", 0)
    assert snap.tokens.cache_read == types.pop("cacheRead", 0)
    assert snap.tokens.cache_creation == types.pop("cacheCreation", 0)
    assert snap.tokens.other == sum(types.values())
    named = _by(day, lambda m: m.name)
    assert snap.activity.commits == named.get(COMMITS, 0)
    assert snap.activity.sessions == named.get(SESSIONS, 0)
    lines = [m for m in day if m.name == LINES]
    removed = sum(m.value for m in lines if m.type == "removed")
    assert snap.activity.lines_removed == removed
    assert snap.activity.lines_added == sum(m.value for m in lines) - removed
    assert sum(c.lines_removed or 0 for c in snap.code) == removed
    live = {m.session_id for m in costs if m.time >= now - timedelta(minutes=5)}
    assert {s.session_id: s.usd for s in snap.active} == {
        s: sum(m.value for m in costs if m.session_id == s) for s in live if s
    }

    # Events: each request priced at its own rate, hooks and tools counted.
    today_events = [e for e in events if e.time >= midnight]
    saved: dict[str, float] = defaultdict(float)
    for e in today_events:
        if e.name == "api_request":
            saved[str(e.attributes["model"])] += _saved(e)
    assert snap.cache is not None and snap.hooks is not None and snap.tools is not None
    assert {c.model: c.saved_usd for c in snap.cache} == pytest.approx(dict(saved))
    hooks = [e for e in today_events if e.name == "hook_execution_complete"]
    assert snap.hooks.runs == len(hooks)
    assert snap.hooks.ms == sum(_of(e, "total_duration_ms") for e in hooks)
    runs = [e for e in today_events if e.name == "tool_result"]
    assert sum(t.ran or 0 for t in snap.tools) == len(runs)
    failed = sum(e.attributes["success"] == "false" for e in runs)
    assert sum(t.failed or 0 for t in snap.tools) == failed


# ── 7. A new install ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("detail", ["cache", "latency", "tools", "code"])
@pytest.mark.parametrize("points", [0, 1], ids=["empty", "one-point"])
async def test_a_new_store_has_a_whole_page(
    client: httpx.AsyncClient, points: int, detail: str
) -> None:
    if points:
        await send_points(client, COST, [(0.25, {})])
    page = await client.get("/", params={"detail": detail})
    assert page.status_code == 200
    panel = page.text.split('id="panel"')[1]
    assert 'live-word">live<' in panel
    assert not re.search(r"\b(None|nan|inf)\b", panel)
    assert panel.count(f'<span class="stat-value">${points * 0.25:.2f}</span>') == 3
