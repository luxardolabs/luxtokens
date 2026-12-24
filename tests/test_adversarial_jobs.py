"""The board's background loop attacked: metric values whose sum overflows the store's float8, the
day figures after an idle spell, an InfluxDB that hangs or answers a date no datetime holds, a
cycle cancelled while its statements run, and Chicago midnight across DST. Each has a control."""

import asyncio
import math
import time
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from aiohttp import web
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.pool import AsyncAdaptedQueuePool

from app.clients.influx_client import InfluxReader, Row
from app.core.config import settings
from app.crud import usage_crud
from app.db import database
from app.models.enum_model import BreakdownDimension
from app.services.core import otlp_ingest_core_service as ingest
from app.services.core import usage_core_service as core
from app.services.core import usage_store_core_service
from tests.conftest import FakeReader, signed_in_client
from tests.store_rows import cost, insert

svc = core.usage_core_service
REPO = BreakdownDimension.REPO
CHICAGO = ZoneInfo("America/Chicago")


# --- two finite points whose sum overflows float8 ---------------------------------------------


@pytest.fixture(autouse=True)
def _stored_before_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """The intake refuses a value past VALUE_MAX; a store may hold one from before it did, so
    these reads meet such points as stored."""
    monkeypatch.setattr(ingest.decode, "VALUE_MAX", math.inf)


async def _export_cost(db: AsyncSession, *values: float) -> list[int]:
    """Each value exported as one cost point through the real OTLP intake, a second apart."""
    now = core.utc_now()
    points = [
        {
            "asDouble": value,
            "startTimeUnixNano": str(
                int((now - timedelta(seconds=70 + i)).timestamp()) * 10**9
            ),
            "timeUnixNano": str(
                int((now - timedelta(seconds=10 + i)).timestamp()) * 10**9
            ),
            "attributes": [
                {"key": "session.id", "value": {"stringValue": f"s{i}"}},
                {"key": "model", "value": {"stringValue": "claude-opus-5-5"}},
            ],
        }
        for i, value in enumerate(values)
    ]
    body = {
        "resourceMetrics": [
            {
                "resource": {"attributes": []},
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": usage_crud.COST,
                                "sum": {
                                    "aggregationTemporality": 1,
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
    token = settings.otlp.token.get_secret_value()
    async with signed_in_client(db) as client:
        answer = await client.post(
            "/api/v1/otlp/v1/metrics",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
    count = (await db.execute(text("SELECT count(*) FROM claude_metric"))).scalar_one()
    return [answer.status_code, count]


async def test_two_huge_cost_points_do_not_take_the_board_down(
    db: AsyncSession, hosts: FakeReader
) -> None:
    assert await _export_cost(db, 1.7e308, 1.7e308) == [200, 2]
    snap, stale = await svc.snapshot(REPO)
    assert (snap.spend.today, stale) == (None, False)


async def test_two_huge_cost_points_do_not_make_today_a_500(
    db: AsyncSession, hosts: FakeReader
) -> None:
    assert await _export_cost(db, 1.7e308, 1.7e308) == [200, 2]
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        assert (await client.get("/panel")).status_code == 200


async def test_huge_cost_points_early_in_the_month_do_not_keep_the_board_down(
    db: AsyncSession, hosts: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Four weeks on, today and this week are clean; the month's sum still holds the points."""
    monkeypatch.setattr(
        core, "utc_now", lambda: datetime(2026, 12, 30, 18, 0, tzinfo=UTC)
    )
    bad = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
    await insert(
        db,
        cost(bad, 1.7e308),
        cost(bad + timedelta(minutes=1), 1.7e308),
        cost(datetime(2026, 12, 30, 17, 0, tzinfo=UTC), 2.5),
    )
    snap, stale = await svc.snapshot(REPO)
    assert (snap.spend.today, snap.spend.month, stale) == (2.5, None, False)


async def test_control_one_huge_cost_point_is_an_unknown_figure(
    db: AsyncSession, hosts: FakeReader
) -> None:
    assert await _export_cost(db, 1.7e308, 2.5) == [200, 2]
    snap, stale = await svc.snapshot(REPO)
    assert (snap.spend.today, stale) == (None, False)


async def test_control_sane_cost_points_are_summed(
    db: AsyncSession, hosts: FakeReader
) -> None:
    assert await _export_cost(db, 1.5, 2.5) == [200, 2]
    snap, stale = await svc.snapshot(REPO)
    assert (snap.spend.today, stale) == (4.0, False)


# --- the day figures a viewer sees after hours with nobody viewing ----------------------------

MORNING = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)  # 09:00 in Chicago


def _day_of_tools(fake: FakeReader, clock: list[datetime]) -> None:
    """One Bash run and one dollar in each hour of the day up to the clock."""

    def runs(p: Mapping[str, object]) -> list[Row]:
        start = p["start"]
        assert isinstance(start, datetime)
        if start.minute or start >= clock[0]:
            return []
        return [
            {"tool": "Bash", "decided": 1, "rejected": 0, "ran": 1, "failed": 0}
            | {"ms": 10, "slowest": 10}
        ]

    fake.answer(core.Q_TOOLS, runs)
    fake.answer(core.Q_TOTAL, lambda _p: [{"_value": float(clock[0].hour)}])


async def _after_idle(
    fake: FakeReader, monkeypatch: pytest.MonkeyPatch, idle: timedelta
) -> tuple[list[datetime], int | None, float | None, bool, datetime]:
    clock = [MORNING]
    monkeypatch.setattr(core, "utc_now", lambda: clock[0])
    monkeypatch.setattr(
        core, "KEEP_WARM_S", 0.0
    )  # any held board is old enough to wait
    _day_of_tools(fake, clock)
    svc.start_keeping_warm()
    first, _ = await svc.snapshot(REPO, viewer=False)
    assert first.tools is not None and first.tools[0].ran == 9
    monkeypatch.setattr(core, "KEEP_WARM_S", 0.001)
    clock[0] = MORNING + idle
    await asyncio.sleep(0.01)
    snap, stale = await svc.snapshot(REPO)
    assert snap.tools is not None
    return clock, snap.tools[0].ran, snap.spend.today, stale, snap.read_at


async def test_after_idle_hours_the_day_figures_are_current_or_marked_stale(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, ran, spend, stale, read_at = await _after_idle(
        reader, monkeypatch, timedelta(hours=6)
    )
    assert read_at == clock[0] and spend == 21.0  # the board is of now
    assert ran == 15 or stale, f"tools show {ran} runs of 15, on a board marked live"


async def test_control_with_the_hold_dropped_the_same_viewer_sees_the_day(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = svc._day_rows

    async def dropped(day_start: datetime, now: datetime) -> core.DayRows:
        held = svc._day
        if held is not None and now - held.read_at > 2 * core.DAY_TTL:
            svc._day = None
        return await real(day_start, now)

    monkeypatch.setattr(svc, "_day_rows", dropped)
    _, ran, spend, stale, _ = await _after_idle(reader, monkeypatch, timedelta(hours=6))
    assert (ran, spend, stale) == (15, 21.0, False)


# --- InfluxDB hanging, refusing, or answering a date no datetime holds ------------------------

INFLUX_TIMEOUT_S = 10  # a page that waits for InfluxDB takes at least this long


async def _influx(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> AsyncIterator[InfluxReader]:
    assert settings.influx is not None
    monkeypatch.setattr(settings.influx, "url", url)
    monkeypatch.setattr(settings.influx, "timeout_ms", INFLUX_TIMEOUT_S * 1000)
    monkeypatch.setattr(settings, "metric_hosts", ["h1"])
    real = InfluxReader()
    monkeypatch.setattr(core, "influx", real)
    yield real
    await real.close()


async def _first_page_seconds(reader: FakeReader) -> tuple[float, float | None]:
    reader.answer(core.Q_TOTAL, [{"_value": 7.0}])
    began = time.monotonic()
    snap, _ = await svc.snapshot(REPO)
    return time.monotonic() - began, snap.spend.today


async def test_a_hung_influxdb_does_not_hold_back_the_first_spend_figures(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def hang(_r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            await asyncio.sleep(30)
        finally:
            w.close()

    server = await asyncio.start_server(hang, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async for _ in _influx(monkeypatch, f"http://127.0.0.1:{port}"):
        took, spend = await _first_page_seconds(reader)
    server.close()
    assert spend == 7.0
    assert took < INFLUX_TIMEOUT_S, f"the first page waited {took:.1f} s for InfluxDB"


async def test_control_a_refusing_influxdb_leaves_the_first_page_quick(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    async for _ in _influx(monkeypatch, "http://127.0.0.1:9"):
        took, spend = await _first_page_seconds(reader)
    assert spend == 7.0 and took < INFLUX_TIMEOUT_S


async def _spend_with_influx_time(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, when: str
) -> tuple[float | None, bool]:
    body = (
        "#datatype,string,long,dateTime:RFC3339,double,string,string,string\r\n"
        "#group,false,false,false,false,true,true,true\r\n"
        "#default,_result,,,,,,\r\n"
        ",result,table,_time,_value,_field,_measurement,host\r\n"
        f",,0,{when},1.5,usage_user,cpu,h1\r\n\r\n"
    )

    async def handler(_: web.Request) -> web.Response:
        return web.Response(text=body, content_type="text/csv")

    app = web.Application()
    app.router.add_post("/api/v2/query", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    reader.answer(core.Q_TOTAL, [{"_value": 7.0}])
    try:
        async for _ in _influx(monkeypatch, f"http://127.0.0.1:{port}"):
            snap, stale = await svc.snapshot(REPO)
    finally:
        await runner.cleanup()
    return snap.spend.today, stale


@pytest.mark.parametrize("when", ["99999999999999999999", "0001-01-01T00:00:00+14:00"])
async def test_an_influx_date_out_of_range_fails_only_the_host_charts(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    assert await _spend_with_influx_time(reader, monkeypatch, when) == (7.0, True)


async def test_control_an_unreadable_influx_date_fails_only_the_host_charts(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await _spend_with_influx_time(reader, monkeypatch, "soon") == (7.0, True)


async def test_control_a_good_influx_date_is_a_live_board(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    got = await _spend_with_influx_time(reader, monkeypatch, "2026-12-15T15:00:00Z")
    assert got == (7.0, False)


# --- cycles stopped while their statements run ------------------------------------------------


@pytest.mark.usefixtures("real_commits")
async def test_control_cancelled_reads_leave_no_connection_checked_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reads of the store cancelled mid-statement (a stopped cycle), on the app's own pool. Each
    round waits until every read the limit lets through holds its connection: one cancelled while
    it connects is another case."""
    monkeypatch.setattr(usage_store_core_service, "READ_PARALLEL", 4)
    store = usage_store_core_service.UsageStoreCoreService()
    peak = 0

    async def slow(s: AsyncSession, _p: core.Params) -> list[Row]:
        nonlocal peak
        await s.connection()
        peak = max(peak, _checked_out())
        if _checked_out() >= usage_store_core_service.READ_PARALLEL:
            full.set()
        await s.execute(text("SELECT pg_sleep(20)"))
        return []

    async def quick(s: AsyncSession, _p: core.Params) -> list[Row]:
        return [{"n": (await s.execute(text("SELECT 1"))).scalar_one()}]

    for _ in range(5):
        full = asyncio.Event()
        tasks = [
            asyncio.create_task(store.query(core.StoreRead("slow", slow)))
            for _ in range(12)
        ]
        async with asyncio.timeout(30):
            await full.wait()
        await asyncio.sleep(0.3)  # time for a read past the limit to show in the peak
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    async with asyncio.timeout(30):
        rows = await store.query(core.StoreRead("quick", quick))
    assert rows == [{"n": 1}]
    assert (peak, _checked_out()) == (4, 0)


def _checked_out() -> int:
    """Connections of the app's pool in use."""
    pool = database.get_engine().pool
    assert isinstance(pool, AsyncAdaptedQueuePool)
    return pool.checkedout()


# --- the database refusing the login while it restarts or is full -----------------------------


async def _board_when_connect_raises(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """The first board, read on the app's own engine while every new connection raises `error`,
    as asyncpg raises it from a server that answers the login with that error."""

    async def refused(*_a: object, **_k: object) -> None:
        raise error

    await database.get_engine().dispose()
    monkeypatch.setattr(asyncpg, "connect", refused)
    with pytest.raises(core.UsageUnavailableError):
        await svc.snapshot(REPO)


@pytest.mark.usefixtures("real_commits", "hosts")
@pytest.mark.parametrize(
    "error",
    [
        asyncpg.CannotConnectNowError("the database system is starting up"),
        asyncpg.TooManyConnectionsError("sorry, too many clients already"),
    ],
    ids=["starting-up", "too-many-clients"],
)
async def test_a_login_the_server_refuses_for_now_is_an_outage_not_a_defect(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    await _board_when_connect_raises(monkeypatch, error)


@pytest.mark.usefixtures("real_commits", "hosts")
async def test_control_a_refused_connection_is_an_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _board_when_connect_raises(monkeypatch, ConnectionRefusedError("down"))


# --- midnight across DST ----------------------------------------------------------------------


@pytest.mark.parametrize("day", ["2027-03-14", "2027-11-07", "2028-03-12"])
def test_control_windows_and_midnight_across_dst(day: str) -> None:
    noon = datetime.fromisoformat(day).replace(hour=12, tzinfo=CHICAGO)
    at = noon.astimezone(UTC) - timedelta(days=2)
    for _ in range(4 * 24 * 4):
        local = at.astimezone(CHICAGO)
        midnight = datetime(local.year, local.month, local.day, tzinfo=CHICAGO)
        tomorrow = local.date() + timedelta(days=1)
        nxt = datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=CHICAGO)
        assert core.windows_for(at, CHICAGO).today == midnight.astimezone(UTC)
        expected = (nxt.astimezone(UTC) - at).total_seconds()
        assert core.until_midnight(at) == max(expected, 1.0)
        at += timedelta(minutes=15)
