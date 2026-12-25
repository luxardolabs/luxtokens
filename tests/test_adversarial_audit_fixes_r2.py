"""Bounds a stranger or an export can push against: who a stranger's registrations push out, a claim racing the cap on unclaimed displays, figures two pages give for the same day, the
migrations over held rows, and what an export may still carry. Each `test_control_*` (or a
parameter named control) passes beside the break it bounds."""

import asyncio
import gzip
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.otlp_types import AttributeValue
from app.core.rate_limit import limiter
from app.crud import telemetry_crud
from app.db.database import async_session_maker
from app.main import app
from app.models.device_model import Device, DeviceWaitingKey
from app.models.enum_model import BreakdownDimension
from app.schemas.device_schema import DeviceRegisterRequest
from app.services.core import device_core_service
from app.services.core import history_core_service as history
from app.services.core import usage_core_service as core
from app.services.core.device_core_service import (
    DeviceCoreService,
)
from app.services.core.otlp_ingest_core_service import decode
from tests.conftest import FakeReader, claimed_device_key, signed_in_client
from tests.store_rows import TOKENS, cost, insert, metric
from tests.test_adversarial_api_v1_routers_device_router import (
    API as DEVICES,
)
from tests.test_adversarial_api_v1_routers_device_router import (
    at_address,
    poll,
    register,
)
from tests.test_adversarial_api_v1_routers_usage_router import (
    METRICS,
    _longest_stall,
    costs,
    log,
)
from tests.test_adversarial_event_daily_rebuild_r2 import _event, _materialize
from tests.test_device_clock_flip import _alembic, to_head

USAGE = "/api/v1/usage"
# Small caps on what waits to be claimed, which a test can fill in seconds.
UNCLAIMED_KEPT = 50
WAITING_KEPT = 8


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    limiter.reset()
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(device_core_service, "UNCLAIMED_KEPT", UNCLAIMED_KEPT)
    monkeypatch.setattr(device_core_service, "WAITING_KEPT", WAITING_KEPT)
    yield
    limiter.reset()


@pytest.fixture
async def client(hosts: FakeReader) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c
    await core.usage_core_service.close()


# --- 1. one stranger with several addresses, against a display showing its code ---


@pytest.mark.parametrize("addresses", [WAITING_KEPT - 1, WAITING_KEPT + 1])
async def test_a_stranger_at_several_addresses_does_not_end_the_display_s_registration(
    db: AsyncSession, addresses: int
) -> None:
    """One registration from each address, every one asking just before the last comes in. The
    display asked a moment earlier, as it does every 10 to 15 s."""
    async with at_address("192.0.2.10") as desk:
        held = await register(desk)
        assert (await poll(desk, held)).status_code == 200
        theirs = []
        for n in range(addresses):
            async with at_address(f"192.0.2.{100 + n}") as stranger:
                theirs.append(await register(stranger))
                for waiting in theirs:
                    await poll(stranger, waiting)
        answer = await poll(desk, held)
        assert answer.status_code == 200, "the waiting display's key was ended"
        assert await DeviceCoreService(db).claim(held["claim_code"], None) is not None


@pytest.mark.parametrize("theirs", [WAITING_KEPT - 1, WAITING_KEPT + 1])
async def test_a_stranger_behind_the_display_s_own_address_does_not_end_it(
    db: AsyncSession, theirs: int
) -> None:
    """Both reach the app from one address: one NAT, one VPN exit, or a proxy the app was not
    told to trust. The address registers its hourly allowance, hour after hour."""
    async with at_address("192.0.2.10") as shared:
        held = await register(shared)
        assert (await poll(shared, held)).status_code == 200
        sent: list[dict[str, str]] = []
        for n in range(theirs):
            if n % 9 == 0:
                limiter.reset()
            sent.append(await register(shared))
            for waiting in sent:
                await poll(shared, waiting)
        assert (await poll(shared, held)).status_code == 200


async def test_a_waiting_key_reads_the_claim_screen_and_nothing_else(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The stranger's first registration of a claimed display's MAC, moved aside by its second."""
    async with at_address("192.0.2.10") as desk, at_address("192.0.2.66") as stranger:
        own = await register(desk)
        assert await DeviceCoreService(db).claim(own["claim_code"], "Kitchen")
        waiting = await register(stranger)
        await register(stranger)
        assert await db.scalar(select(func.count()).select_from(DeviceWaitingKey)) == 1
        auth = {"Authorization": f"Bearer {waiting['api_key']}"}
        base = f"{DEVICES}/{waiting['device_id']}"
        config = (await stranger.get(f"{base}/config", headers=auth)).json()["data"]
        assert config["status"] == "unclaimed"
        assert config["name"] is None
        assert config["firmware_url"] is None
        assert config["claim_code"] == waiting["claim_code"]
        for read in (
            "overview",
            "sessions",
            "requests",
            "breakdown",
            "today",
            "trends",
        ):
            answer = await stranger.get(f"{USAGE}/{read}", headers=auth)
            assert answer.status_code == 403, read
        saved = await stranger.patch(
            f"{base}/settings", headers=auth, json={"brightness": {"day": 5}}
        )
        assert saved.status_code == 409
        image = await stranger.get(f"{base}/firmware/2026.12.5", headers=auth)
        assert image.status_code == 404
        sent = await stranger.post(
            f"{base}/telemetry", headers=auth, json={"firmware_version": "evil"}
        )
        assert sent.json()["data"]["crash_stored"] is False
        assert await db.scalar(text("SELECT count(*) FROM device_telemetry")) == 0
        assert (await poll(desk, own)).json()["data"]["status"] == "active"


# --- 2. one stranger at one address, with MACs of its own, against a waiting display ---


async def _register_mac(c: httpx.AsyncClient, n: int) -> dict[str, str]:
    answer = await c.post(
        f"{DEVICES}/register",
        json={
            "mac_address": f"70:B8:F6:0A:00:{n:02X}",
            "hardware_model": "d1001",
            "firmware_version": "x",
        },
    )
    assert answer.status_code == 201, answer.text
    data: dict[str, str] = answer.json()["data"]
    return data


@pytest.mark.parametrize("macs", [UNCLAIMED_KEPT - 1, UNCLAIMED_KEPT])
async def test_a_stranger_s_other_displays_do_not_push_out_one_that_is_waiting(
    macs: int,
) -> None:
    """The stranger knows no real MAC: it registers made-up ones, 10 an hour, keeps each asking,
    and the display waiting to be claimed asks every 15 s as usual."""
    async with at_address("192.0.2.10") as desk, at_address("192.0.2.66") as stranger:
        held = await register(desk)
        theirs = []
        for n in range(macs - 1):
            if n % 10 == 0:
                limiter.reset()  # another hour
            theirs.append(await _register_mac(stranger, n))
        limiter.reset()
        assert (await poll(desk, held)).status_code == 200
        for one in theirs:
            assert (await poll(stranger, one)).status_code == 200
        await _register_mac(stranger, 200)
        answer = await poll(desk, held)
        assert answer.status_code == 200, "a stranger's made-up MAC removed the display"


# --- 3. the cap on unclaimed displays racing the owner's claim ---


@pytest.mark.parametrize("others", [UNCLAIMED_KEPT - 2, UNCLAIMED_KEPT - 1])
async def test_a_registration_racing_a_claim_never_deletes_the_claimed_display(
    real_commits: None, others: int
) -> None:
    now = datetime.now(UTC)

    def wanted(mac: str) -> DeviceRegisterRequest:
        return DeviceRegisterRequest.model_validate(
            {"mac_address": mac, "hardware_model": "d1001", "firmware_version": "x"}
        )

    async with async_session_maker() as s, s.begin():
        service = DeviceCoreService(s)
        desk = await service.register(wanted("70:B8:F6:DD:0A:01"))
        for n in range(others):
            await service.register(wanted(f"02:00:00:00:01:{n:02X}"))
        await s.execute(
            update(Device)
            .where(Device.id == desk.device_id)
            .values(last_seen_at=now - timedelta(seconds=15))
        )
    admin, stranger = async_session_maker(), async_session_maker()
    try:
        await admin.begin()
        assert await DeviceCoreService(admin).claim(desk.claim_code, "Kitchen")

        async def registers() -> None:
            await stranger.begin()
            await DeviceCoreService(stranger).register(wanted("02:00:00:00:02:01"))
            await stranger.commit()

        racing = asyncio.create_task(registers())
        await asyncio.sleep(0.5)
        await admin.commit()
        await racing
    finally:
        await admin.close()
        await stranger.close()
    async with async_session_maker() as s:
        kept = await s.scalar(
            select(func.count()).select_from(Device).where(Device.id == desk.device_id)
        )
    assert kept == 1, "the display the owner just claimed is gone"


# --- 4. the same day's tokens on Today and on Trends ---


@pytest.mark.parametrize("kind", ["output", "thinking"], ids=["control", "new-type"])
async def test_today_and_trends_count_the_same_tokens(
    client: httpx.AsyncClient, db: AsyncSession, kind: str
) -> None:
    now = datetime.now(UTC)
    at = max(now - timedelta(seconds=30), history.day_start(history.today(now)))
    await insert(
        db, metric(TOKENS, at, 100, kind="input"), metric(TOKENS, at, 1000, kind=kind)
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO)
    period = history.Period(first=history.today(now), last=history.today(now))
    facts = await history.HistoryCoreService().facts(period, datetime.now(UTC))
    shown = history.totals(facts, period, {}).tokens
    assert snap.tokens.total == 1100
    assert shown == snap.tokens.total, f"Trends {shown}, Today {snap.tokens.total}"


# --- 5. what is merged still adds up ---


async def test_every_split_of_today_adds_up_to_the_store(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    key = await claimed_device_key(client, db)
    now = datetime.now(UTC)
    at = max(now - timedelta(seconds=30), history.day_start(history.today(now)))
    names = [*(f"m{n}" for n in range(58)), "other", "others", None]
    await insert(db, *(cost(at, 1.0 + n, model=m, repo=m) for n, m in enumerate(names)))
    total = sum(1.0 + n for n in range(len(names)))
    auth = {"Authorization": f"Bearer {key}"}

    async def read(path: str, **params: str) -> dict[str, object]:
        answer = await client.get(f"{USAGE}/{path}", headers=auth, params=params)
        assert answer.status_code == 200, answer.text
        data: dict[str, object] = answer.json()["data"]
        return data

    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO)
    assert sum(b.usd or 0 for b in snap.breakdown) == pytest.approx(total)
    assert sum(p.usd or 0 for p in snap.spark) == pytest.approx(total)
    rows = (await read("breakdown"))["rows"]
    assert isinstance(rows, list)
    assert sum(r["usd"] for r in rows) == pytest.approx(total)
    assert len({r["label"] for r in rows}) == len(rows)
    for stack in ("parts", "model", "repo"):
        bars = (await read("trends", range="7d", stack=stack))["bars"]
        assert isinstance(bars, list)
        assert bars[-1]["total"] == pytest.approx(total)
        assert sum(bars[-1]["parts"].values()) == pytest.approx(total), stack


# --- 6. an export stored before the change and sent again after it ---


@pytest.mark.parametrize("length", [40, 600], ids=["control", "600"])
async def test_an_event_sent_again_after_the_deploy_is_stored_once(
    client: httpx.AsyncClient, db: AsyncSession, length: int
) -> None:
    """The row as the release before stored it: series_key(name, body, attributes), all whole."""
    at = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=1)
    name = "e" * length
    attrs: dict[str, AttributeValue] = {"event.name": name, "session.id": "s"}
    before = decode.event(time=at, attrs=attrs, body="b").model_copy(
        update={
            "name": name,
            "attributes": attrs,
            "series_key": decode.series_key(name, "b", attrs),
        }
    )
    assert await telemetry_crud.insert_events(db, [before]) == 1
    answer = await client.post(
        "/api/v1/otlp/v1/logs",
        content=log(at, event__name=name, session__id="s"),
        headers={
            "Authorization": f"Bearer {settings.otlp.token.get_secret_value()}",
            "Content-Type": "application/x-protobuf",
        },
    )
    assert answer.status_code == 200
    stored = await db.scalar(text("SELECT count(*) FROM claude_event"))
    assert stored == 1, f"stored {stored} times"


# --- 7. the migrations over held rows ---


async def test_migrations_018_and_019_down_and_up_keep_every_row(
    db: AsyncSession,
) -> None:
    await telemetry_crud.insert_events(
        db, [_event(datetime(2026, 12, 1, 21, tzinfo=UTC), "p1")]
    )
    assert await _materialize(db) == 1
    async with at_address("192.0.2.10") as desk, at_address("192.0.2.66") as other:
        first = await register(desk)
        await register(other)
        assert await db.scalar(select(func.count()).select_from(DeviceWaitingKey)) == 1
        rollup = text("SELECT * FROM claude_event_daily ORDER BY day, name")
        before = (await db.execute(rollup)).all()
        conn = await db.connection()
        await conn.run_sync(_alembic, "downgrade", "017_user_devices_valid_after")
        assert (await db.execute(rollup)).all() == before
        assert await db.scalar(text("SELECT count(*) FROM device")) == 1
        await to_head(db)
        assert (await db.execute(rollup)).all() == before
        db.expire_all()
        assert (await poll(desk, first)).status_code == 401  # as the rollback note says
        again = await register(desk)
        assert (await poll(desk, again)).status_code == 200


# --- 8. an export of countless attributes, which are no entries ---


@pytest.mark.parametrize("count", [100, 1_300_000], ids=["control", "4MB"])
async def test_an_export_of_countless_attributes_does_not_stall_the_app(
    client: httpx.AsyncClient, count: int
) -> None:
    request = ExportMetricsServiceRequest()
    resource = request.resource_metrics.add().resource
    resource.MergeFromString(b"\x0a\x00" * count)
    raw = request.SerializeToString()
    body = gzip.compress(raw)
    status, stall = await _longest_stall(client, METRICS, body, "x-protobuf")
    assert stall < 1.0


@pytest.mark.parametrize("item", ["[]", "[{}]", "0"])
async def test_a_json_export_of_countless_values_does_not_stall_the_app(
    client: httpx.AsyncClient, item: str
) -> None:
    count = 4_000_000 // (len(item) + 1)
    raw = b'{"resourceMetrics":[' + b",".join([item.encode()] * count) + b"]}"
    status, stall = await _longest_stall(client, METRICS, gzip.compress(raw), "json")
    assert status == 400
    assert stall < 1.0


async def test_ranges_far_outside_the_data_are_pages(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    days = ("0001-01-01", "1969-12-31", "1970-01-01", "2026-11-19", "9999-12-31")
    async with signed_in_client(db, raise_app_exceptions=False) as web:
        for path in ("/trends", "/breakdowns"):
            for first in days:
                for last in days:
                    for group in ("day", "week", "month"):
                        answer = await web.get(
                            path,
                            params={
                                "range": "custom",
                                "from": first,
                                "to": last,
                                "group": group,
                            },
                        )
                        assert answer.status_code == 200, (path, first, last, group)


# --- 9. paths beside the forms' own ---


@pytest.mark.parametrize(
    "path", ["/login", "/login/", "/%6Cogin", "/setup//", "//login"]
)
async def test_no_spelling_of_a_form_s_path_takes_a_large_body(path: str) -> None:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        answer = await c.post(
            path,
            content=b"a=" + b"x" * 200_000,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": "http://localhost",
            },
        )
    assert answer.status_code in (303, 401, 404, 413), answer.status_code


# --- 10. many at once, committed for real ---


async def test_registrations_and_polls_at_once_never_fail(real_commits: None) -> None:
    """The unclaimed displays are over the cap while 16 callers register and poll."""
    statuses: list[int] = []

    async def caller(n: int) -> None:
        async with at_address(f"192.0.2.{n + 1}") as c:
            for i in range(6):
                held = await _register_mac(c, (n * 5 + i * 7) % 90 + 1)
                for _ in range(3):
                    statuses.append((await poll(c, held)).status_code)

    await asyncio.gather(*(caller(n) for n in range(16)))
    assert set(statuses) <= {200, 401}, statuses


async def test_sixteen_exports_sent_twice_at_once_are_stored_once(
    real_commits: None,
) -> None:
    at = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=1)
    headers = {
        "Authorization": f"Bearer {settings.otlp.token.get_secret_value()}",
        "Content-Type": "application/x-protobuf",
    }
    async with at_address("192.0.2.10") as c:
        answers = await asyncio.gather(
            *(
                c.post(
                    METRICS,
                    content=costs([(at, 1.0)], host__name=f"h{n % 16}"),
                    headers=headers,
                )
                for n in range(32)
            )
        )
    assert {a.status_code for a in answers} == {200}
    async with async_session_maker() as s:
        assert await s.scalar(text("SELECT count(*) FROM claude_metric")) == 16


# --- 11. a settled day read again while the store is down ---


async def test_a_failed_second_read_of_a_settled_day_serves_the_first(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    # Yesterday is not settled until SETTLE past midnight; the day before it always is.
    day = history.today(now) - timedelta(days=2)
    assert history.settled(day, now)
    period = history.Period(first=day, last=day)
    await insert(db, cost(history.day_start(day) + timedelta(hours=1), 7.0))
    service = history.HistoryCoreService()
    first = await service.facts(period, now)
    assert not first.stale

    async def down(*_: object) -> None:
        raise history.HistoryUnavailableError

    with monkeypatch.context() as broken:
        broken.setattr(service, "_read", down)
        held = await service.facts(period, now + timedelta(hours=7))
    assert held.stale
    assert history.totals(held, period, {}).usd == 7.0
    again = await service.facts(period, now + timedelta(hours=7))
    assert not again.stale
