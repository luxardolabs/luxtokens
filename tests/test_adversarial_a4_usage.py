"""Attacks on the usage reads and the OTLP intake, the fourth audit: each answer's figures against
sums taken from the rows themselves, the names it shows, odd exports, and the keys it refuses."""

import gzip
import json
import random
import time
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.routers import usage_router
from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device
from app.models.enum_model import (
    BreakdownDimension,
    RangePreset,
    StackBy,
    TrendGroup,
)
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric
from app.schemas.history_schema import HistoryChoice
from app.services.core import history_core_service as history
from app.services.core import usage_core_service as core
from app.services.core import usage_trends_core_service as trends_api
from app.services.core.device_core_service import DeviceCoreService
from app.services.core.usage_order_core_service import (
    NAME_BYTES,
    NAME_SHOWN,
    shown_name,
)
from tests.conftest import FakeReader, claimed_device_key
from tests.store_rows import COST, LINES, cost, event, insert, metric

ZONE = ZoneInfo("America/Chicago")
API = "/api/v1/usage"
METRICS = "/api/v1/otlp/v1/metrics"
LOGS = "/api/v1/otlp/v1/logs"
READS = (
    "overview",
    "sessions",
    "insights",
    "requests",
    "breakdown",
    "hosts",
    "today",
    "trends",
)


def chicago(
    year: int, month: int, day: int, hour: int = 12, minute: int = 0
) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=ZONE).astimezone(UTC)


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


async def read(client: httpx.AsyncClient, key: str, route: str, **params: str) -> dict:
    answer = await client.get(
        f"{API}/{route}", params=params, headers={"Authorization": f"Bearer {key}"}
    )
    assert answer.status_code == 200, answer.text[:300]
    data: dict = answer.json()["data"]
    return data


# ── 1. "The last day" of /insights ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("hours", [2, 46], ids=["control-2h", "46h"])
async def test_insights_count_the_last_day_alone(
    client: httpx.AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    hours: int,
) -> None:
    """docs/API.md: "over the last day"; the display titles it "last day". Read at 23:30 Chicago:
    one Read run an hour ago, and 50 failed ones `hours` ago, with 5 compactions."""
    now = chicago(2026, 12, 22, 23, 30)
    monkeypatch.setattr(usage_router, "utc_now", lambda: now)
    key = await claimed_device_key(client, db)
    then = now - timedelta(hours=hours)
    await insert(
        db,
        event(
            "tool_result",
            now - timedelta(hours=1),
            {"tool_name": "Read", "success": "true", "duration_ms": 10},
        ),
        *(
            event(
                "tool_result",
                then + timedelta(seconds=i),
                {"tool_name": "Read", "success": "false", "duration_ms": 10},
            )
            for i in range(50)
        ),
        *(
            event("compaction", then + timedelta(seconds=i), {"trigger": "auto"})
            for i in range(5)
        ),
    )
    data = await read(client, key, "insights")
    inside = hours <= 24
    tool = next(t for t in data["tools"] if t["name"] == "Read")
    assert (tool["runs"], tool["failed"], tool["hot"], data["compactions"]) == (
        (51, 50, True, 5) if inside else (1, 0, False, 0)
    )


# ── 2. Two answers for one figure ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["added", None], ids=["control-typed", "untyped"])
async def test_overview_and_trends_count_the_same_lines(
    client: httpx.AsyncClient, db: AsyncSession, kind: str | None
) -> None:
    key = await claimed_device_key(client, db)
    at = datetime.now(UTC) - timedelta(seconds=30)
    await insert(db, metric(LINES, at, 40.0, kind=kind))
    live = (await read(client, key, "overview"))["activity"]["lines_added"]
    kept = (await read(client, key, "trends", range="7d"))["cards"]["lines_added"]
    assert live == 40
    assert kept["value"] == live


@pytest.mark.parametrize("ahead", [-10, 10], ids=["control-past", "10-min-ahead"])
async def test_overview_and_trends_spend_the_same_when_a_clock_is_ahead(
    client: httpx.AsyncClient, db: AsyncSession, ahead: int
) -> None:
    """A machine whose clock runs 10 minutes fast: its points are dated after the read."""
    key = await claimed_device_key(client, db)
    at = datetime.now(UTC) + timedelta(minutes=ahead)
    await insert(db, cost(at, 5.0, model="claude-opus-5-5"))
    live = (await read(client, key, "overview"))["spend"]["month"]
    kept = (await read(client, key, "trends", range="mtd"))["cards"]["spend"]["value"]
    assert kept == live


# ── 3. The names an answer shows ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "repo", ["my-tools", "claude-tools"], ids=["control", "claude-"]
)
async def test_a_repo_is_named_whole_in_the_trends_series(
    client: httpx.AsyncClient, db: AsyncSession, repo: str
) -> None:
    key = await claimed_device_key(client, db)
    at = datetime.now(UTC) - timedelta(minutes=1)
    await insert(db, cost(at, 5.0, repo=repo), cost(at, 3.0, repo="tools"))
    data = await read(client, key, "trends", range="7d", stack="repo")
    assert [s["label"] for s in data["series"]] == [repo, "tools"]


@pytest.mark.parametrize("length", [60, 90], ids=["control-60", "90"])
async def test_two_long_repos_that_start_alike_are_told_apart(
    client: httpx.AsyncClient, db: AsyncSession, length: int
) -> None:
    key = await claimed_device_key(client, db)
    at = datetime.now(UTC) - timedelta(seconds=30)
    names = ["r" * length + end for end in ("-api", "-web")]
    await insert(db, *(cost(at, 5.0, repo=name) for name in names))
    rows = (await read(client, key, "breakdown"))["rows"]
    assert len(rows) == 2
    assert len({r["label"] for r in rows}) == 2, [r["label"] for r in rows]


@pytest.mark.parametrize(
    "name", ["r" * 80, "r" * 81, "é" * 90, "x" * 70 + "\x01" * 30, "\U0001f600" * 60]
)
def test_a_cut_name_keeps_its_start_and_end_inside_the_two_limits(name: str) -> None:
    said = shown_name(name)
    if name == "r" * 80:
        assert said == name
        return
    start, _, end = said.partition("…")
    assert name.startswith(start) and name.endswith(end) and start and end
    assert len(said) <= NAME_SHOWN
    assert len(json.dumps(said, ensure_ascii=False).encode()) - 2 <= NAME_BYTES


# ── 4. Parts against totals, many values, one of them named as the rest is ──────────────────────


async def test_every_list_adds_up_to_its_total(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    key = await claimed_device_key(client, db)
    rng = random.Random(4)
    now = datetime.now(UTC)
    values = ["other", "others", "(none)", "x" * 300, "x" * 301, "…0", None]
    values += [f"v{i}" for i in range(70)]
    rows, events = [], []
    for i in range(1500):
        at = now - timedelta(seconds=rng.uniform(20, 6 * 3600 - 600))
        pick = rng.choice(values)
        rows.append(
            cost(
                at,
                rng.randint(1, 400) / 4,
                repo=pick,
                host=pick,
                model=pick,
                session=pick,
                **{"query_source": pick} if pick else {},
            )
        )
        if i % 3 == 0:
            events.append(
                event(
                    "api_request",
                    at,
                    {
                        **({"model": pick} if pick else {}),
                        "input_tokens": rng.randint(1, 99),
                        "cache_read_tokens": rng.randint(1, 99),
                        "duration_ms": 5,
                    },
                )
            )
    await insert(db, *rows, *events)
    data = await read(client, key, "overview")
    midnight = datetime.now(ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    spent = sum(r.value for r in rows if r.time >= midnight)
    assert data["spend"]["today"] == spent
    assert sum(s["usd"] for s in data["share"]) == spent
    series = data["spark"]["models"]
    assert len({m["model"] for m in series}) == len(series) == 5
    assert sum(sum(m["usd"]) for m in series) == sum(r.value for r in rows)
    for by in ("repo", "host", "model"):
        found = (await read(client, key, "breakdown", by=by))["rows"]
        assert sum(r["usd"] for r in found) == spent
        seen = {r.repository for r in rows if r.time >= midnight}
        merged = found[-1]["merged"]
        # A tag spelled "(none)" and a missing one are two rows of one name.
        assert merged == 0 or len(found) - 1 + merged == len(seen)
    today = await read(client, key, "today")
    asked = [e for e in events if e.time >= midnight]
    assert sum(r["requests"] for r in today["latency"]) == len(asked)
    for field, name in (("input", "input_tokens"), ("read", "cache_read_tokens")):
        total = sum(int(str(e.attributes[name])) for e in asked)
        assert sum(c[field] for c in today["cache"]) == total
        assert today["cache_total"][field] == total
    trends = await read(client, key, "trends", range="7d", stack="repo")
    for bar in trends["bars"]:
        assert sum(bar["parts"].values()) == bar["total"]
        assert set(bar["parts"]) <= {s["key"] for s in trends["series"]}
    active = {
        r.session_id
        for r in rows
        if r.session_id and r.time >= now - timedelta(minutes=4)
    }
    if active:
        sessions = await read(client, key, "sessions")
        assert len(sessions["sessions"]) + sessions["more"] >= len(active)


# ── 5. Chicago days, weeks and months over both DST changes ─────────────────────────────────────


@pytest.mark.parametrize(
    "now",
    [
        chicago(2027, 2, 10, 15),
        chicago(2027, 3, 14, 23, 30),
        chicago(2027, 3, 15, 0, 5),
        chicago(2027, 11, 7, 23, 59),
        chicago(2027, 11, 8, 0, 1),
    ],
    ids=["control", "spring-day", "spring-after", "autumn-day", "autumn-after"],
)
async def test_windows_and_bars_are_the_rows_own_sums(
    db: AsyncSession, hosts: FakeReader, now: datetime
) -> None:
    rng = random.Random(7)
    span = int(timedelta(days=45).total_seconds())
    rows = [
        cost(now - timedelta(seconds=rng.randint(1, span)), rng.randint(1, 80) / 8)
        for _ in range(1500)
    ]
    # Every hour's edge of the last two days, a microsecond either side.
    edge = now.replace(minute=0, second=0, microsecond=0)
    for h in range(48):
        for off in (-1, 0):
            at = edge - timedelta(hours=h) + timedelta(microseconds=off)
            if at < now:  # a read's range is start <= time < stop
                rows.append(cost(at, 0.125))
    await insert(db, *rows)
    today = now.astimezone(ZONE).date()

    def spent(keep: Callable[[datetime], bool]) -> float:
        return sum(r.value for r in rows if keep(r.time.astimezone(ZONE)))

    snap, stale = await core.UsageCoreService().snapshot(BreakdownDimension.REPO, now)
    assert not stale
    monday = today - timedelta(days=today.weekday())
    assert snap.spend.today == spent(lambda t: t.date() == today)
    assert snap.spend.week == spent(lambda t: t.date() >= monday)
    assert snap.spend.month == spent(lambda t: t.date() >= today.replace(day=1))
    starts: dict[TrendGroup, Callable[[date], date]] = {
        TrendGroup.DAY: lambda d: d,
        TrendGroup.WEEK: lambda d: d - timedelta(days=d.weekday()),
        TrendGroup.MONTH: lambda d: d.replace(day=1),
    }
    first = today - timedelta(days=29)
    for group, start in starts.items():
        answer = await trends_api.UsageTrendsCoreService.trends(
            HistoryChoice(range=RangePreset.D30, group=group, stack=StackBy.PARTS), now
        )
        assert answer.cards.spend.value == spent(lambda t: t.date() >= first)
        for bar in answer.bars:
            want = spent(
                lambda t, b=bar, s=start: t.date() >= first and s(t.date()) == b.start
            )
            assert bar.total == want, bar.start
        assert answer.hour_week is not None
        for day in range(7):
            for hour in range(24):
                want = spent(
                    lambda t, d=day, h=hour: (
                        t.date() >= first and (t.weekday(), t.hour) == (d, h)
                    )
                )
                assert answer.hour_week.values[day][hour] == want, (day, hour)


# ── 6. The intake ───────────────────────────────────────────────────────────────────────────────


def _json_export(points: list[dict[str, object]], temporality: object = 1) -> dict:
    return {
        "resourceMetrics": [
            {
                "resource": {"attributes": []},
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": COST,
                                "unit": "USD",
                                "sum": {
                                    "aggregationTemporality": temporality,
                                    "isMonotonic": True,
                                    "dataPoints": points,
                                },
                            }
                        ]
                    }
                ],
            }
        ]
    }


async def _send(
    client: httpx.AsyncClient, path: str, document: dict, *, zipped: bool
) -> httpx.Response:
    body = json.dumps(document).encode()
    headers = {
        "Authorization": f"Bearer {settings.otlp.token.get_secret_value()}",
        "Content-Type": "application/json; charset=utf-8",
    }
    if zipped:
        body, headers["Content-Encoding"] = gzip.compress(body), "gzip"
    return await client.post(path, content=body, headers=headers)


async def test_a_retry_in_another_shape_is_stored_once_and_the_rest_reported(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    at = time.time_ns() - 30_000_000_000
    late = at - 9 * 86_400 * 1_000_000_000

    def point(when: int, **value: object) -> dict[str, object]:
        return {
            "attributes": [{"key": "model", "value": {"stringValue": "m"}}],
            "startTimeUnixNano": str(max(when - 60_000_000_000, 0)),
            "timeUnixNano": str(when),
            **value,
        }

    good = [point(at, asDouble=1.5), point(late, asInt="2")]
    bad = [
        point(at + 1000, asDouble="NaN"),
        point(at + 2000),
        point(at + 3000, asDouble=1e16),
        point(at + 5 * 86_400 * 1_000_000_000, asDouble=1.0),
        point(1, asDouble=1.0),
    ]
    for zipped, points in ((False, good + bad), (True, bad + good[::-1]), (True, good)):
        answer = await _send(client, METRICS, _json_export(points), zipped=zipped)
        assert answer.status_code == 200, answer.text
        partial = answer.json().get("partialSuccess", {})
        assert int(partial.get("rejectedDataPoints", 0)) == len(points) - 2
    stored = select(func.count(), func.sum(ClaudeMetric.value))
    assert tuple((await db.execute(stored)).one()) == (2, 3.5)
    cumulative = await _send(client, METRICS, _json_export(good, 2), zipped=False)
    assert cumulative.json()["partialSuccess"]["rejectedDataPoints"] == "2"
    assert tuple((await db.execute(stored)).one()) == (2, 3.5)


async def test_a_json_log_with_hex_ids_is_stored(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    record = {
        "timeUnixNano": str(time.time_ns() - 30_000_000_000),
        "severityNumber": 9,
        "traceId": "5b8efff798038103d269b633813fc60c",
        "spanId": "eee19b7ec3c1b174",
        "body": {"stringValue": "claude_code.api_request"},
        "attributes": [{"key": "event.name", "value": {"stringValue": "api_request"}}],
    }
    document = {"resourceLogs": [{"scopeLogs": [{"logRecords": [record, record]}]}]}
    answer = await _send(client, LOGS, document, zipped=True)
    assert (answer.status_code, answer.json()) == (200, {})
    assert await db.scalar(select(func.count()).select_from(ClaudeEvent)) == 1


# ── 7. The keys each read refuses ───────────────────────────────────────────────────────────────


async def test_a_pending_disabled_or_deleted_display_reads_nothing(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    key = await claimed_device_key(client, db)
    device = (await db.execute(select(Device))).scalars().one()
    device_id: uuid.UUID = device.id
    again = await client.post(
        "/api/v1/devices/register",
        json={
            "mac_address": "70:B8:F6:0D:7E:57",
            "hardware_model": "d1001",
            "firmware_version": "test",
        },
    )
    pending = again.json()["data"]["api_key"]

    async def answers(sent: str) -> set[int]:
        limiter.reset()
        return {
            (
                await client.get(
                    f"{API}/{r}", headers={"Authorization": f"Bearer {sent}"}
                )
            ).status_code
            for r in READS
        }

    assert await answers(key) == {200}
    assert await answers(pending) == {403}
    service = DeviceCoreService(db)
    await service.set_enabled(device_id, enabled=False)
    await db.flush()
    assert await answers(key) == {403}
    await service.delete(device_id)
    await db.flush()
    assert await answers(key) == {401}
    assert await answers(pending) == {401}
