"""Attacks on GET /trends and the history behind it (LUXTOKENS-221): the custom range's days, the
settled days kept in memory, and the figures the stacked chart draws against the store's sums."""

import asyncio
import random
import re
import time
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, date, datetime, timedelta
from html import unescape
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.usage_crud import Row
from app.models.enum_model import HistoryDimension
from app.services.core import history_core_service as history
from app.services.core.usage_store_core_service import StoreRead
from app.services.views import trends_view_service as trends
from tests.conftest import signed_in_client
from tests.store_rows import cost, insert
from tests.test_otlp_ingest import METRICS, PROTOBUF, auth, cost_export

# 14:00 in Chicago (CST) on Thursday 2026-12-03.
NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)
YESTERDAY = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
OPUS = "claude-opus-5-5"


class Clock:
    def __init__(self) -> None:
        self.now = NOW


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """The page's clock, and a history that has read nothing yet (a process just started)."""
    held = Clock()
    monkeypatch.setattr(trends, "utc_now", lambda: held.now)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    return held


@pytest_asyncio.fixture
async def client(db: AsyncSession, clock: Clock) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


def _custom(first: str, last: str, **more: str) -> dict[str, str]:
    return {"range": "custom", "from": first, "to": last, **more}


def _bar(html: str, day: str) -> str:
    """The total a day's bar names in its tooltip."""
    found = re.search(
        rf"<title>{re.escape(day)}: ([^<]*)</title><rect class=\"hit\"", html
    )
    assert found, f"no bar for {day}"
    return found.group(1)


# ── The custom range ─────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "first",
    ["2025-12-01", "1100-01-01-control-day", "0202-12-01", "0001-01-01"],
)
async def test_a_custom_range_from_any_parsable_day_is_a_page(
    client: httpx.AsyncClient, first: str
) -> None:
    if first.endswith("-control-day"):
        # One old day alone: the day before it exists, so there is a period to compare with.
        day = first.removesuffix("-control-day")
        params = _custom(day, day)
    elif first == "0202-12-01":
        # A year typed short (0202 for 2026), the range otherwise as the form sends it.
        params = _custom(first, "2026-12-03")
    else:
        params = _custom(first, first)
    r = await client.get("/trends", params=params)
    assert r.status_code == 200, r.text[:300]


@pytest.mark.parametrize("first", ["2026-11-20", "1900-01-01"])
async def test_a_custom_range_costs_no_more_than_its_days_with_data(
    client: httpx.AsyncClient, db: AsyncSession, first: str
) -> None:
    await insert(db, cost(YESTERDAY, 1.0, repo="luxpm", model=OPUS))
    began = time.perf_counter()
    r = await client.get("/trends", params=_custom(first, "2026-12-03"))
    took = time.perf_counter() - began
    assert r.status_code == 200
    assert len(r.content) < 5_000_000 and took < 5


@pytest.mark.parametrize("first", ["2026-11-20", "1500-01-01"])
async def test_a_custom_range_does_not_stop_the_app_for_others(
    client: httpx.AsyncClient, first: str
) -> None:
    gaps = [0.0]

    async def tick() -> None:
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    ticker = asyncio.create_task(tick())
    # As a link on another site opens it: the session cookie is SameSite=Lax.
    r = await client.get(
        "/trends",
        params=_custom(first, "2026-12-03"),
        headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"},
    )
    await asyncio.sleep(0.05)
    assert r.status_code == 200
    ticker.cancel()
    assert max(gaps) < 2


@pytest.mark.parametrize("count", [1, 20])
async def test_a_long_filter_list_is_not_multiplied_by_every_link(
    client: httpx.AsyncClient, db: AsyncSession, count: int
) -> None:
    await insert(db, cost(YESTERDAY, 1.0, repo="luxpm", model=OPUS))
    dimensions = ("repo", "host", "model", "skill", "mcp", "effort", "source", "user")
    params = [("range", "all")] + [
        (d, f"{n:03}" + "x" * 197) for d in dimensions for n in range(count)
    ]
    r = await client.get("/trends", params=params)
    assert r.status_code == 200 and len(r.content) < 5_000_000


@pytest.mark.parametrize("models", [4, 20_000])
async def test_the_spend_chart_bounds_its_series(
    client: httpx.AsyncClient, db: AsyncSession, models: int
) -> None:
    # One export, as any holder of the intake's token can send it.
    export = cost_export(0.01, at=YESTERDAY, model="m0")
    points = export.resource_metrics[0].scope_metrics[0].metrics[0].sum.data_points
    for n in range(1, models):
        point = points.add()
        point.CopyFrom(points[0])
        next(
            a for a in point.attributes if a.key == "model"
        ).value.string_value = f"m{n}"
    body = export.SerializeToString()
    sent = await client.post(
        METRICS, content=body, headers={**auth(), "Content-Type": PROTOBUF}
    )
    assert sent.status_code == 200 and sent.content == b"", sent.content
    r = await client.get("/trends")
    assert r.status_code == 200 and len(r.content) < 5_000_000


# ── The sign-in in front of the page ─────────────────────────────────────────────────────────


async def test_the_page_needs_the_sign_in(client: httpx.AsyncClient) -> None:
    client.cookies.clear()
    r = await client.get("/trends", params=_custom("0202-12-01", "2026-12-03"))
    assert r.status_code == 303 and "/login" in r.headers["location"]


# ── Settled days ─────────────────────────────────────────────────────────────────────────────


async def _export(client: httpx.AsyncClient, usd: float, at: datetime) -> None:
    r = await client.post(
        METRICS,
        content=cost_export(usd, at=at).SerializeToString(),
        headers={**auth(), "Content-Type": PROTOBUF},
    )
    assert r.status_code == 200 and r.content == b"", r.content


@pytest.mark.parametrize(
    ("case", "at", "viewed_first"),
    [
        ("control: stored before the first view", YESTERDAY, False),
        ("control: a late point of today", NOW - timedelta(hours=3), True),
        ("a late point of yesterday", YESTERDAY, True),
    ],
)
async def test_a_late_export_reaches_the_day_it_belongs_to(
    client: httpx.AsyncClient,
    db: AsyncSession,
    clock: Clock,
    case: str,
    at: datetime,
    viewed_first: bool,
) -> None:
    await insert(db, cost(at - timedelta(hours=1), 1.0, repo="luxpm", model=OPUS))
    label = f"{at:%a} Dec {at.day}"
    if viewed_first:
        r = await client.get("/trends", params={"range": "7d"})
        assert _bar(r.text, label) == "$1.00"
    await _export(client, 41.0, at)
    clock.now = NOW + timedelta(hours=1)
    r = await client.get("/trends", params={"range": "7d"})
    fresh = await history.HistoryCoreService().facts(
        history.Period(first=at.date(), last=at.date()), clock.now
    )
    stored = history.totals(fresh, history.Period(first=at.date(), last=at.date()), {})
    assert stored.usd == 42.0
    assert _bar(r.text, label) == "$42.00", case


# ── The stacked chart against the store's sums ───────────────────────────────────────────────


@pytest.mark.parametrize("name", ["control", "other"])
async def test_a_repo_named_other_is_counted_once(
    client: httpx.AsyncClient, db: AsyncSession, name: str
) -> None:
    usd = {name: 70.0, "b": 6.0, "c": 5.0, "d": 4.0, "e": 3.0, "f": 2.0, "g": 10.0}
    usd["h"] = 1.0
    await insert(
        db, *(cost(YESTERDAY, v, repo=repo, model=OPUS) for repo, v in usd.items())
    )
    r = await client.get("/trends", params={"range": "7d", "stack": "repo"})
    assert sum(usd.values()) == 101.0
    assert _bar(r.text, "Wed Dec 2") == "$101.00"


@pytest.mark.parametrize("stack", ["parts", "repo"])
async def test_a_day_with_an_unknown_sum_is_unknown_however_it_is_stacked(
    client: httpx.AsyncClient, db: AsyncSession, stack: str
) -> None:
    await insert(
        db,
        cost(YESTERDAY, 5.0, repo="luxpm", model=OPUS),
        cost(YESTERDAY, 1e300, repo="broken", model=OPUS),
        # A known bar, so the chart draws.
        cost(NOW - timedelta(minutes=1), 1.0, repo="luxpm", model=OPUS),
    )
    r = await client.get("/trends", params={"range": "7d", "stack": stack})
    assert _bar(r.text, "Wed Dec 2") == "–"


async def test_every_figure_is_the_stores_sum_across_dst(db: AsyncSession) -> None:
    """A differential check: random points over both 2027 clock changes, each day, each hour of
    the week and each filter against the same sums made directly from the points."""
    zone = ZoneInfo("America/Chicago")
    rng = random.Random(221)
    for change in (date(2027, 3, 14), date(2027, 11, 7)):
        start = datetime(change.year, change.month, change.day, tzinfo=UTC)
        points = [
            (
                start + timedelta(minutes=rng.randrange(-4000, 4000)),
                rng.randrange(1, 500) / 4,
                rng.choice(["a", "b", None]),
            )
            for _ in range(400)
        ]
        await insert(db, *(cost(at, usd, repo=repo) for at, usd, repo in points))
        period = history.Period(
            first=change - timedelta(days=5), last=change + timedelta(days=5)
        )
        now = start + timedelta(days=9)
        service = history.HistoryCoreService()
        facts = await service.facts(period, now)
        for chosen in ((), ("a",), ("(none)",), ("b", "(none)")):
            filters = {HistoryDimension.REPO: chosen}
            days: dict[date, float] = {}
            hours: dict[tuple[int, int], float] = {}
            for at, usd, repo in points:
                if chosen and (repo or "(none)") not in chosen:
                    continue
                local = at.astimezone(zone)
                days[local.date()] = days.get(local.date(), 0) + usd
                cell = (local.weekday(), local.hour)
                hours[cell] = hours.get(cell, 0) + usd
            drawn = history.daily(facts, period, filters)
            assert {p.day: p.measures.usd for p in drawn if p.measures.usd} == days
            grid = await service.hourly(period, filters, now)
            assert {(c.weekday, c.hour): c.usd for c in grid.cells} == hours


@pytest.mark.parametrize("fails", [False, True])
async def test_an_old_hour_map_says_it_is_old(
    client: httpx.AsyncClient,
    db: AsyncSession,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    fails: bool,
) -> None:
    await insert(db, cost(NOW - timedelta(hours=1), 5.0, repo="luxpm", model=OPUS))
    assert "Thu 1 PM (13:00): $5.00" in (await client.get("/trends")).text
    await insert(db, cost(NOW - timedelta(hours=1), 3.0, repo="luxpm", model=OPUS))
    clock.now = NOW + timedelta(hours=3)
    if fails:
        query = history.store.query

        async def cut(read: StoreRead, params: Mapping[str, object]) -> list[Row]:
            if read is history.Q_HOURLY_COST:
                raise TimeoutError
            return await query(read, params)

        monkeypatch.setattr(history.store, "query", cut)
    html = (await client.get("/trends")).text
    assert _bar(html, "Thu Dec 3") == "$8.00"  # the bars are current
    current = "Thu 1 PM (13:00): $8.00" in html
    assert current or "stale" in html or "could not be read" in html


# ── A value's own link ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("length", [200, 201])
async def test_a_values_link_filters_to_it(
    client: httpx.AsyncClient, db: AsyncSession, length: int
) -> None:
    name = "r" * length
    await insert(
        db,
        cost(YESTERDAY, 5.0, repo=name, model=OPUS),
        cost(YESTERDAY, 60.0, repo="luxpm", model=OPUS),
    )
    html = (await client.get("/trends", params={"range": "7d"})).text
    links = [unescape(h) for h in re.findall(r'href="([^"]*)"', html)]
    offered = [h for h in links if h.endswith(f"repo={name}")]
    if length > 200:
        # Too long to filter by: not offered as a filter, so no link shows something else.
        assert not offered
        return
    assert _bar((await client.get(offered[0])).text, "Wed Dec 2") == "$5.00"
