"""The same bounds from their edges: the display a stranger makes the one to go, figures two tables of a page give for the same tokens, an InfluxDB slower than the wait
for it, filters that are dropped, a long value in the rollup, and a stop while an export decodes.
Each `test_control_*` (or a parameter named control) passes beside the break it bounds."""

import asyncio
import gzip
import io
import json
import os
import re
import signal
import socket
import sys
import time
from collections.abc import AsyncIterator, Iterator, Mapping
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.crud import telemetry_crud, usage_crud
from app.crud.usage_crud import Row
from app.db.database import async_session_maker, get_engine
from app.main import app
from app.models.enum_model import BreakdownDimension, HistoryDimension
from app.scripts import dev_sync
from app.services.core import device_core_service as device_core
from app.services.core import history_core_service as history
from app.services.core import insights_core_service as insights
from app.services.core import token_figures_core_service as token_figures
from app.services.core import usage_core_service as core
from app.services.core import usage_store_core_service as store_core
from app.services.core.device_core_service import DeviceCoreService
from app.services.core.usage_store_core_service import StoreRead
from tests.conftest import FakeReader, claimed_device_key, signed_in_client
from tests.store_rows import TOKENS, cost, insert, metric
from tests.test_adversarial_api_v1_routers_device_router import (
    at_address,
    poll,
    register,
    send_registration,
)
from tests.test_adversarial_api_v1_routers_usage_router import METRICS, noise
from tests.test_adversarial_audit_fixes_r2 import _register_mac
from tests.test_adversarial_event_daily_rebuild_r2 import _event, _materialize
from tests.test_device_clock_flip import _alembic

ROLLUP_TABLE = text(
    "SELECT format('%I.%I', materialization_hypertable_schema, materialization_hypertable_name)"
    " FROM timescaledb_information.continuous_aggregates"
    " WHERE view_name = 'claude_event_daily'"
)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    limiter.reset()
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    yield
    limiter.reset()


@pytest.fixture
async def client(hosts: FakeReader) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c
    await core.usage_core_service.close()


# --- 1. a stranger who takes over the row of a display that is waiting ---


@pytest.mark.parametrize("knows_the_mac", [False, True], ids=["control", "knows-mac"])
async def test_a_stranger_who_registers_a_waiting_display_s_mac_does_not_end_it(
    real_commits: None, monkeypatch: pytest.MonkeyPatch, knows_the_mac: bool
) -> None:
    """The stranger keeps made-up MACs asking, from one address; the display is set up after them.
    The stranger registers the display's own MAC, then made-up ones from a second address, so the
    display's row counts as the first address's, and is its latest."""
    monkeypatch.setattr(device_core, "UNCLAIMED_KEPT", 6)
    async with (
        at_address("192.0.2.10") as desk,
        at_address("192.0.2.66") as stranger,
        at_address("192.0.2.67") as second,
    ):
        for n in range(5):
            await _register_mac(stranger, n)
        held = await register(desk)
        assert (await poll(desk, held)).status_code == 200
        if knows_the_mac:
            await register(stranger)
            assert (await poll(desk, held)).status_code == 200
        for n in range(100, 103):
            await _register_mac(second, n)
        answer = await poll(desk, held)
        assert answer.status_code == 200, "the waiting display's row was deleted"
        async with async_session_maker() as s, s.begin():
            assert await DeviceCoreService(s).claim(held["claim_code"], None)


@pytest.mark.parametrize("knows_the_mac", [False, True], ids=["control", "knows-mac"])
async def test_a_stranger_cannot_keep_a_new_display_from_being_claimed(
    real_commits: None, monkeypatch: pytest.MonkeyPatch, knows_the_mac: bool
) -> None:
    """The same for an hour: one caller with three addresses, each inside its hourly allowance,
    against a display that registers again whenever its key answers 401."""
    monkeypatch.setattr(device_core, "UNCLAIMED_KEPT", 40)
    async with (
        at_address("192.0.2.10") as desk,
        at_address("192.0.2.66") as first,
        at_address("192.0.2.67") as second,
        at_address("192.0.2.68") as third,
    ):
        for n in range(39):
            if n % 10 == 0:
                limiter.reset()  # another hour
            await _register_mac(first, n)
        limiter.reset()
        held, refused, ended = await register(desk), 0, 0
        for n in range(10):
            if knows_the_mac:
                await register(first)
            for sender in (second, third):
                await _register_mac(sender, 100 + 2 * n + (sender is third))
            if (await poll(desk, held)).status_code == 401:
                ended += 1
                again = await send_registration(desk)
                refused = again.status_code
                if refused == 201:
                    held = again.json()["data"]
        async with async_session_maker() as s, s.begin():
            claimed = await DeviceCoreService(s).claim(held["claim_code"], None)
        assert claimed, f"ended {ended} times, then answered {refused}"


@pytest.mark.parametrize("theirs", [3, 5], ids=["control", "past-the-cap"])
async def test_a_display_set_up_after_a_stranger_at_its_address_keeps_its_code(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, theirs: int
) -> None:
    """One NAT, VPN exit or untrusted proxy: the stranger's registrations of the MAC wait first."""
    monkeypatch.setattr(device_core, "WAITING_KEPT", 4)
    async with at_address("192.0.2.10") as shared:
        for _ in range(theirs):
            await register(shared)
        held = await register(shared)
        await register(shared)
        assert (await poll(shared, held)).status_code == 200


@pytest.mark.parametrize("cap", [200, 5], ids=["control", "past-the-cap"])
async def test_registrations_at_once_past_the_cap_are_all_answered(
    real_commits: None, monkeypatch: pytest.MonkeyPatch, cap: int
) -> None:
    """16 callers registering a dozen MACs, each registration dropping others' rows."""
    monkeypatch.setattr(device_core, "UNCLAIMED_KEPT", cap)
    statuses: list[int] = []

    async def caller(n: int) -> None:
        async with at_address(f"192.0.2.{n % 4 + 1}") as c:
            for i in range(8):
                limiter.reset()
                answer = await c.post(
                    "/api/v1/devices/register",
                    json={
                        "mac_address": f"70:B8:F6:0A:00:{(n * 5 + i * 7) % 12:02X}",
                        "hardware_model": "d1001",
                        "firmware_version": "x",
                    },
                )
                statuses.append(answer.status_code)

    await asyncio.gather(*(caller(n) for n in range(16)))
    assert set(statuses) == {201}


# --- 2. the same tokens on two tables ---


@pytest.mark.parametrize("kind", ["output", "thinking"], ids=["control", "new-type"])
async def test_trends_token_table_counts_the_tokens_breakdowns_counts(
    client: httpx.AsyncClient, db: AsyncSession, kind: str
) -> None:
    now = datetime.now(UTC)
    today = history.today(now)
    at = max(now - timedelta(seconds=30), history.day_start(today))
    await insert(
        db,
        metric(TOKENS, at, 1_000_000, kind="input", repo="alpha"),
        metric(TOKENS, at, 6_000_000, kind=kind, repo="alpha"),
        cost(at, 1.0, repo="alpha"),
    )
    period = history.Period(first=today, last=today)
    facts = await history.HistoryCoreService().facts(period, now)
    line = history.breakdown(facts, period, {}, HistoryDimension.REPO)[0]
    assert line.measures.tokens == 7_000_000
    row = token_figures.table(facts, period, {}, HistoryDimension.REPO)[0]
    shown = {}
    async with signed_in_client(db, raise_app_exceptions=False) as web:
        for path in ("/trends?range=7d&measure=tokens", "/breakdowns?range=7d&by=repo"):
            page = (await web.get(path)).text
            rows = re.findall(r'<li class="row"><a class="clip".*?</li>', page, re.S)
            mine = next(r for r in rows if "alpha" in r)
            shown[path] = re.findall(r'<span class="num">([^<]*)</span>', mine)
    assert token_figures.all_tokens(row.totals) == line.measures.tokens
    assert token_figures.per_dollar(row.totals) == 7_000_000


# --- 3. an InfluxDB slower than the wait for it ---


class SlowHosts(FakeReader):
    """InfluxDB answering each host query, correctly, after `after` seconds."""

    after = 0.0

    async def query(
        self, query: str | StoreRead, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        await asyncio.sleep(self.after)
        return await super().query(query, params)


@pytest.mark.parametrize("after", [0.5, 6.0], ids=["control", "6s"])
async def test_a_slow_influxdb_leaves_the_app_ready_and_the_spend_fresh(
    hosts: FakeReader, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, after: float
) -> None:
    """INFLUX__TIMEOUT_MS is 10 s by default: an answer in 6 s is an answer."""
    slow = SlowHosts()
    slow.after = after
    monkeypatch.setattr(core, "influx", slow)
    try:
        _, stale = await core.usage_core_service.snapshot(BreakdownDimension.REPO)
        ready = await core.usage_core_service.reachable()
    finally:
        await core.usage_core_service.close()
    assert ready, "/health/ready answers 503: the container is unhealthy"
    assert not stale


async def test_today_s_checks_over_a_busy_day_leave_the_board_its_reads(
    real_commits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """60,000 events today and ten displays asking for the sessions' context lines at once, beside
    the page's own checks: a board read waits its turn on the same four reads."""
    monkeypatch.setattr(store_core, "READ_PARALLEL", 4)
    now = datetime.now(UTC)
    monkeypatch.setattr(insights, "day_start", lambda _day: now - timedelta(hours=15))
    async with async_session_maker() as s, s.begin():
        await telemetry_crud.insert_events(
            s, [_event(now - timedelta(minutes=1), "seed")]
        )
        await s.execute(
            text(
                "INSERT INTO claude_event (time, name, session_id, host_name, repository,"
                " model, attributes, series_key)"
                " SELECT time - n * INTERVAL '0.9 second',"
                " (ARRAY['api_request', 'tool_result', 'hook_execution_complete'])[n % 3 + 1],"
                " 's' || n % 20, host_name, repository, model, attributes || jsonb_build_object("
                " 'duration_ms', n % 900, 'tool_name', 't' || n % 30, 'hook_name', 'h' || n % 9,"
                " 'input_tokens', n % 5000, 'cache_read_tokens', 90000), md5(n::text)"
                " FROM claude_event, generate_series(1, 60000) n"
            )
        )

    async def board() -> float:
        began = time.perf_counter()
        params = {"start": now - timedelta(hours=15), "stop": now}
        await store_core.store.query(insights.TODAY_ERRORS, params)
        return round(time.perf_counter() - began, 2)

    checks = asyncio.create_task(insights.InsightsCoreService.today(now))
    lines = [
        asyncio.create_task(insights.InsightsCoreService.live_series({"s1"}, now))
        for _ in range(10)
    ]
    await asyncio.sleep(0.02)
    beside = await board()
    assert await checks is not None
    assert all(await asyncio.gather(*lines))
    assert beside < 5


# --- 4. a bookmarked view with many filters ---


@pytest.mark.parametrize("skills", [10, 20], ids=["control", "20"])
async def test_a_view_with_many_filters_never_shows_what_they_leave_out(
    client: httpx.AsyncClient, db: AsyncSession, skills: int
) -> None:
    """20 repos and 20 skills chosen (the most each filter takes), and one user."""
    key = await claimed_device_key(client, db)
    now = datetime.now(UTC)
    at = max(now - timedelta(seconds=30), history.day_start(history.today(now)))
    repos = [f"luxardolabs/a-repository-with-a-long-name-{n:02}" for n in range(20)]
    skill = [
        f"anthropic-skills:a-skill-with-a-long-descriptive-name-{n:02}"
        for n in range(20)
    ]
    for user, usd in (("me@example.test", 1.0), ("you@example.test", 100.0)):
        await insert(
            db,
            metric(
                "claude_code.cost.usage",
                at,
                usd,
                repo=repos[0],
                **{"user.email": user, "skill.name": skill[0]},
            ),
        )
    chosen = [
        *(("repo", r) for r in repos),
        *(("skill", s) for s in skill[:skills]),
        ("user", "me@example.test"),
    ]
    answer = await client.get(
        "/api/v1/usage/trends",
        headers={"Authorization": f"Bearer {key}"},
        params=[("range", "7d"), *chosen],
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["data"]["cards"]["spend"]["value"] == 1.0


# --- 5. a long value in the rollup, for real ---


async def _refresh(start: datetime, stop: datetime) -> None:
    async with get_engine().connect() as conn:
        auto = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await telemetry_crud.refresh_event_rollup(auto, start, stop)


async def test_dev_sync_imports_uncut_tags_and_refreshes_the_rollup(
    real_commits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "environment", "dev")
    now = datetime.now(UTC)
    long = noise(6000)
    row = _event(now - timedelta(days=2), "long").model_copy(
        update={
            "name": "tool_result",
            "attributes": {"tool_name": long, "duration_ms": "5"},
        }
    )
    start, stop = dev_sync.window(4, now)
    try:
        out = io.BytesIO()
        async with async_session_maker() as s, s.begin():
            await telemetry_crud.insert_events(s, [row])
            await telemetry_crud.export_rows(s, "claude_event", start, stop, out)
            await s.execute(text("DELETE FROM claude_event"))
        args = dev_sync.parse_args(["import", "--table", "claude_event", "--days", "4"])
        for _ in range(2):  # run again: nothing stored twice
            out.seek(0)
            assert await dev_sync.run(args, now, out, io.StringIO()) == 0
        async with async_session_maker() as s:
            assert await s.scalar(text("SELECT count(*) FROM claude_event")) == 1
            sums = await usage_crud.event_day_sums(
                s, dev_sync.rollup_start(start, "America/Chicago"), now, ["tool_result"]
            )
            assert [(r["item"], r["n"]) for r in sums] == [(long, 1.0)]
            table = await s.scalar(ROLLUP_TABLE)
            held = await s.scalar(text(f"SELECT count(*) FROM {table}"))
            assert held == 1, "the refresh materialized nothing"
    finally:
        async with async_session_maker() as s, s.begin():
            await s.execute(text("DELETE FROM claude_event"))
        await _refresh(now - timedelta(days=5), now + timedelta(days=1))


async def test_migration_018_down_over_a_long_value_changes_nothing(
    db: AsyncSession,
) -> None:
    held = _event(datetime(2026, 12, 1, 21, tzinfo=UTC), "x")
    await telemetry_crud.insert_events(
        db, [held.model_copy(update={"repository": noise(2600)})]
    )
    assert await _materialize(db) == 1
    table = str(await db.scalar(ROLLUP_TABLE))
    await db.execute(
        text(f"UPDATE {table} SET repository = :long"), {"long": noise(6000)}
    )
    names = text(
        "SELECT indexdef FROM pg_indexes WHERE schemaname || '.' || tablename = :t"
        " ORDER BY 1"
    )
    before = (await db.execute(names, {"t": table})).scalars().all()
    assert any("(day" in d for d in before), "the days have no index"
    with pytest.raises(DBAPIError, match="index row"):
        async with db.begin_nested():
            conn = await db.connection()
            await conn.run_sync(_alembic, "downgrade", "017_user_devices_valid_after")
    assert (await db.execute(names, {"t": table})).scalars().all() == before


async def test_a_year_of_rollup_rows_is_read_in_time(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """365 days of 400 combinations each: 146,000 rows, read from the materialized table (the view
    reads it up to what a committed refresh has reached, and none can run here)."""
    await telemetry_crud.insert_events(
        db, [_event(datetime(2026, 12, 1, 21, tzinfo=UTC), "x")]
    )
    assert await _materialize(db) == 1
    table = await db.scalar(ROLLUP_TABLE)
    cols = [
        r[0]
        for r in await db.execute(
            text(
                "SELECT attname FROM pg_attribute WHERE attrelid = CAST(:t AS regclass)"
                " AND attnum > 0 AND NOT attisdropped ORDER BY attnum"
            ),
            {"t": table},
        )
    ]
    swap = {"day": "day - d * INTERVAL '1 day'", "repository": "'r' || k"}
    picked = ", ".join(swap.get(c, c) for c in cols)
    await db.execute(
        text(
            f"INSERT INTO {table} ({', '.join(cols)}) SELECT {picked} FROM {table},"
            " generate_series(1, 365) d, generate_series(1, 400) k"
        )
    )
    # The view reads the materialized rows only up to its watermark, which only a real refresh
    # moves: for this session its name is the materialized table itself.
    await db.execute(
        text(f"CREATE TEMPORARY VIEW claude_event_daily AS SELECT * FROM {table}")
    )
    stop = datetime(2026, 12, 2, 6, tzinfo=UTC)
    took = {}
    for days in (1, 30, 366):
        start = stop - timedelta(days=days)
        began = time.perf_counter()
        rows = await usage_crud.request_day_counts(db, start, stop)
        await usage_crud.event_day_sums(db, start, stop, ["api_request"])
        took[days] = (len(rows), round(time.perf_counter() - began, 2))
    assert took[366][0] == 365 * 400 + 1
    assert max(t for _, t in took.values()) < 8


# --- 6. a stop while an export decodes ---


def _json_export(at: datetime, refused: int) -> bytes:
    """One point to store and `refused` dated before the store's first day."""

    def point(when: datetime) -> dict[str, object]:
        return {
            "timeUnixNano": str(int(when.timestamp()) * 10**9),
            "asDouble": 1.0,
            "attributes": [{"key": "model", "value": {"stringValue": "m"}}],
        }

    points = [point(at), *([point(datetime(2020, 1, 1, tzinfo=UTC))] * refused)]
    sent = {
        "name": "claude_code.cost.usage",
        "sum": {"aggregationTemporality": 1, "dataPoints": points},
    }
    return json.dumps(
        {"resourceMetrics": [{"scopeMetrics": [{"metrics": [sent]}]}]}
    ).encode()


async def _up(c: httpx.AsyncClient) -> None:
    for _ in range(600):
        try:
            await c.get("/health/live")
        except httpx.TransportError:
            await asyncio.sleep(0.1)
        else:
            return
    raise AssertionError("the app did not start")


@pytest.mark.parametrize("stop_after", [None, 0.15], ids=["control", "stopped"])
async def test_a_stop_while_an_export_decodes_loses_nothing_it_answered(
    real_commits: None, stop_after: float | None
) -> None:
    """The deployed start's own settings, under a real uvicorn, stopped with SIGTERM."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    code = f"import app.main as m; m.PORT = {port}; m.HOST = '127.0.0.1'; m.main()"
    server = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        code,
        env={**os.environ},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    at = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=1)
    body = gzip.compress(_json_export(at, 26_000))
    token = settings.otlp.token.get_secret_value()
    status: int | str
    async with httpx.AsyncClient(base_url=f"http://localhost:{port}", timeout=60) as c:
        try:
            await _up(c)
            sending = asyncio.create_task(
                c.post(
                    METRICS,
                    content=body,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                        "Content-Encoding": "gzip",
                    },
                )
            )
            if stop_after is not None:
                await asyncio.sleep(stop_after)
                assert not sending.done(), "answered before the stop"
                server.send_signal(signal.SIGTERM)
            try:
                status = (await sending).status_code
            except httpx.TransportError as e:
                status = type(e).__name__
        finally:
            if stop_after is None and server.returncode is None:
                server.send_signal(signal.SIGTERM)
            try:
                out, _ = await asyncio.wait_for(server.communicate(), 60)
            except TimeoutError:
                server.kill()
                raise
    async with async_session_maker() as s:
        stored = await s.scalar(text("SELECT count(*) FROM claude_metric"))
    assert (status, stored) == (200, 1) or (status != 200 and stored == 0)
    assert "Traceback" not in out.decode()


# --- 7. days read at different times on one page ---


async def test_a_long_range_read_again_adds_up_and_takes_the_late_export(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2027, 11, 20, 18, tzinfo=UTC)
    last = history.today(now)
    period = history.Period(first=date(2026, 11, 21), last=last)
    late = history.day_start(last - timedelta(days=10)) + timedelta(hours=1)
    await insert(db, cost(late, 1.0, repo="a"))
    service = history.HistoryCoreService()
    whole = service._read
    reads: list[date] = []

    async def counted(
        first: date, end: date, at: datetime
    ) -> tuple[dict[date, list[history.DayFact]], dict[date, history.Names]]:
        reads.append(first)
        return await whole(first, end, at)

    monkeypatch.setattr(service, "_read", counted)
    seen = []
    for hours in (0, 5.9, 6.1):
        if hours == 5.9:
            await insert(db, cost(late, 2.0, repo="a"))
        reads.clear()
        began = time.perf_counter()
        facts = await service.facts(period, now + timedelta(hours=hours))
        took = round(time.perf_counter() - began, 2)
        total = history.totals(facts, period, {}).usd
        lines = history.breakdown(facts, period, {}, HistoryDimension.REPO)
        assert total == sum(line.measures.usd or 0 for line in lines)
        seen.append((hours, len(reads), took, total))
    assert seen[-1][-1] == 3.0


# --- 8. the show-time box, and the 429 page ---


@pytest.mark.parametrize(
    "typed", ["²", "٣٠", "9" * 5000], ids=["control", "arabic", "5000"]
)
async def test_no_show_time_typed_is_an_error_page(
    db: AsyncSession, typed: str
) -> None:
    async with signed_in_client(db, raise_app_exceptions=False) as web:
        answer = await web.post(
            "/admin/playlists",
            data={"name": "Desk", "page": "overview", "rotate_seconds": typed},
            headers={"Origin": "http://localhost"},
        )
    assert answer.status_code < 500, answer.status_code


async def test_the_429_page_is_a_page(db: AsyncSession) -> None:
    async with at_address("192.0.2.10") as c:
        for _ in range(40):
            answer = await c.post(
                "/login",
                data={"login": "x", "password": "y"},
                headers={"Origin": "http://localhost", "Accept": "text/html"},
            )
            if answer.status_code == 429:
                break
    assert answer.status_code == 429
    assert "Too many tries" in answer.text
    assert "{{" not in answer.text
    assert answer.headers.get("retry-after")
