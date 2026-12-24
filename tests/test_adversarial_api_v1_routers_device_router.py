"""The device API attacked (LUXTOKENS-221): a stranger who knows a MAC against a display waiting to
be paired, a claim code that outlives the key it stood for, what one display's key can make the
server hold, and readings JSON can carry that a column cannot. Each `test_control_*` passes beside
the break it bounds."""

import asyncio
import tracemalloc
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Message, Scope

from app.core.config import settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import DeviceTelemetry, DeviceWaitingKey
from app.services.core import device_core_service
from app.services.core.device_core_service import (
    CRASHES_SINCE,
    DeviceCoreService,
)

API = "/api/v1/devices"
MAC = "70:B8:F6:DE:AD:01"
KEPT = 8  # a small cap, which a stranger's two hours pass
RUNNING = "2026.12.4+aaaaaaa"
OFFERED = "2026.12.5+bbbbbbb"
IMAGE_BYTES = 2 * 1024 * 1024
DOWNLOADS = 20


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


def at_address(address: str) -> httpx.AsyncClient:
    """A client the app sees at `address`."""
    transport = httpx.ASGITransport(
        app=app, raise_app_exceptions=False, client=(address, 5000)
    )
    return httpx.AsyncClient(transport=transport, base_url="http://localhost")


@pytest_asyncio.fixture
async def desk() -> AsyncIterator[httpx.AsyncClient]:
    async with at_address("192.0.2.10") as c:
        yield c


@pytest_asyncio.fixture
async def stranger() -> AsyncIterator[httpx.AsyncClient]:
    async with at_address("192.0.2.66") as c:
        yield c


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def send_registration(client: httpx.AsyncClient) -> httpx.Response:
    return await client.post(
        f"{API}/register",
        json={
            "mac_address": MAC,
            "hardware_model": "d1001",
            "firmware_version": RUNNING,
        },
    )


async def register(client: httpx.AsyncClient) -> dict[str, str]:
    answer = await send_registration(client)
    assert answer.status_code == 201, answer.text
    data: dict[str, str] = answer.json()["data"]
    return data


async def poll(client: httpx.AsyncClient, held: dict[str, str]) -> httpx.Response:
    return await client.get(
        f"{API}/{held['device_id']}/config", headers=bearer(held["api_key"])
    )


async def claimed(client: httpx.AsyncClient, db: AsyncSession) -> dict[str, str]:
    held = await register(client)
    assert await DeviceCoreService(db).claim(held["claim_code"], "Kitchen") is not None
    await db.flush()
    return held


# --- 1. a stranger who knows the MAC, against a claimed display that has to pair again ---


async def test_a_stranger_with_the_mac_cannot_keep_a_reset_display_from_pairing(
    desk: httpx.AsyncClient, stranger: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The owner's claimed display is reset and shows a code. A stranger at one other address
    registers its MAC 10 times (its whole hourly allowance). The display follows the contract:
    a 401 on its poll makes it register again. It must still hold a code that claims it."""
    await claimed(desk, db)
    limiter.reset()  # the first pairing was long ago
    held = await register(desk)
    refused = 0
    for _ in range(10):
        await register(stranger)
        if (await poll(desk, held)).status_code == 401:
            again = await send_registration(desk)
            if again.status_code == 201:
                held = again.json()["data"]
            else:
                refused = again.status_code
    claim = await DeviceCoreService(db).claim(held["claim_code"], None)
    assert claim is not None, (
        f"the display's own registration was answered {refused}, and the code on its screen "
        "claims nothing"
    )


@pytest.mark.parametrize(
    "claimed_before", [True, False], ids=["reset", "never-claimed"]
)
async def test_a_flood_of_registrations_never_ends_the_display_s(
    desk: httpx.AsyncClient,
    stranger: httpx.AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    claimed_before: bool,
) -> None:
    """Two hours of a stranger's registrations, each one still asking, against a display that
    registered once: the display's code claims it, and what stopped asking is dropped past the
    cap."""
    monkeypatch.setattr(device_core_service, "WAITING_KEPT", KEPT)
    if claimed_before:
        await claimed(desk, db)
        limiter.reset()
    held = await register(desk)
    theirs = []
    for n in range(20):
        if n % 10 == 0:
            limiter.reset()
        theirs.append(await register(stranger))
        if n >= 10:
            # The first hour's have been silent since.
            await db.execute(
                update(DeviceWaitingKey)
                .where(
                    DeviceWaitingKey.claim_code.in_(
                        [t["claim_code"] for t in theirs[:10]]
                    )
                )
                .values(claim_code_expires_at=func.now())
            )
        assert (await poll(desk, held)).status_code == 200
    waiting_beside = await db.scalar(select(func.count()).select_from(DeviceWaitingKey))
    # The display's and the second hour's: those of the first hour, silent, are gone.
    assert waiting_beside == 10
    assert await DeviceCoreService(db).claim(held["claim_code"], None) is not None
    limiter.reset()
    assert (await poll(desk, held)).json()["data"]["status"] == "active"
    assert (await poll(stranger, theirs[-1])).status_code == 401


async def test_control_a_reset_display_pairs_when_nobody_else_registers_its_mac(
    desk: httpx.AsyncClient, db: AsyncSession
) -> None:
    await claimed(desk, db)
    limiter.reset()
    held = await register(desk)
    for _ in range(10):
        assert (await poll(desk, held)).status_code == 200
    assert await DeviceCoreService(db).claim(held["claim_code"], None) is not None
    assert (await poll(desk, held)).json()["data"]["status"] == "active"


async def test_control_the_stranger_does_not_stop_a_claimed_display_that_kept_its_key(
    desk: httpx.AsyncClient, stranger: httpx.AsyncClient, db: AsyncSession
) -> None:
    held = await claimed(desk, db)
    for _ in range(10):
        await register(stranger)
    answer = await poll(desk, held)
    assert answer.status_code == 200
    assert answer.json()["data"]["status"] == "active"


# --- 2. the claim code after the admin replaced the key ---


async def test_a_replaced_key_s_claim_code_claims_nothing(
    desk: httpx.AsyncClient, db: AsyncSession
) -> None:
    """A waiting display's key is replaced while its code is on the screen. The code stood for
    the key just thrown away: claiming it must not answer that a display was claimed."""
    held = await register(desk)
    service = DeviceCoreService(db)
    assert await service.replace_key(uuid.UUID(held["device_id"]))
    await db.flush()
    got = await service.claim(held["claim_code"], "Kitchen")
    await db.flush()
    after = await poll(desk, held)
    assert got is None, (
        f"claimed as {got.status.value}, while the display showing that code is answered "
        f"{after.status_code}"
    )


async def test_control_the_code_claims_while_its_key_stands(
    desk: httpx.AsyncClient, db: AsyncSession
) -> None:
    held = await register(desk)
    assert await DeviceCoreService(db).claim(held["claim_code"], "Kitchen") is not None
    await db.flush()
    assert (await poll(desk, held)).status_code == 200


# --- 3. what one display's key makes the server hold ---


async def _held_by_stalled_downloads(
    desk: httpx.AsyncClient,
    db: AsyncSession,
    root: Path,
    count: int,
) -> int:
    """Bytes the server holds while `count` clients with one display's key have asked for the
    image and take none of it."""
    build = root / "d1001" / OFFERED
    build.mkdir(parents=True)
    (build / "firmware.ota.bin").write_bytes(b"\xe9" + bytes(IMAGE_BYTES - 1))
    (build / "version.txt").write_text(OFFERED)
    held = await claimed(desk, db)
    path = f"{API}/{held['device_id']}/firmware/{OFFERED}"
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [
            (b"host", b"localhost"),
            (b"authorization", f"Bearer {held['api_key']}".encode()),
        ],
        "client": ("192.0.2.10", 5000),
        "server": ("localhost", 80),
    }

    async def one(stalled: asyncio.Event) -> None:
        asked = False

        async def receive() -> Message:
            nonlocal asked
            if not asked:
                asked = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await asyncio.Event().wait()
            return {"type": "http.disconnect"}

        async def send(message: Message) -> None:
            if message["type"] == "http.response.start":
                assert message["status"] == 200, message
            elif message.get("body"):
                stalled.set()
                await asyncio.Event().wait()  # the client reads nothing

        await app(dict(scope), receive, send)

    tasks: list[asyncio.Task[None]] = []
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        for _ in range(count):
            stalled = asyncio.Event()
            tasks.append(asyncio.create_task(one(stalled)))
            await asyncio.wait_for(stalled.wait(), 10)
        return tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_stalled_firmware_downloads_do_not_each_hold_a_whole_image(
    desk: httpx.AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "firmware_dir", str(tmp_path))
    held = await _held_by_stalled_downloads(desk, db, tmp_path, DOWNLOADS)
    assert held < 4 * IMAGE_BYTES, (
        f"{DOWNLOADS} stalled downloads of a {IMAGE_BYTES >> 20} MiB image hold "
        f"{held >> 20} MiB"
    )


async def test_control_one_stalled_download_holds_one_image(
    desk: httpx.AsyncClient,
    db: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "firmware_dir", str(tmp_path))
    assert await _held_by_stalled_downloads(desk, db, tmp_path, 1) < 4 * IMAGE_BYTES


async def _reports_kept_at_age(
    desk: httpx.AsyncClient, db: AsyncSession, age: timedelta
) -> int:
    """How many of 3 reports of `age` are left once the display has reported again and another
    registration (which cleans up the unclaimed rows) has come in."""
    held = await claimed(desk, db)
    url = f"{API}/{held['device_id']}/telemetry"
    for _ in range(3):
        sent = await desk.post(url, json={}, headers=bearer(held["api_key"]))
        assert sent.status_code == 200
    await db.execute(update(DeviceTelemetry).values(time=DeviceTelemetry.time - age))
    old = await db.scalar(select(func.max(DeviceTelemetry.id)))
    assert (
        await desk.post(url, json={}, headers=bearer(held["api_key"]))
    ).status_code == 200
    await register(desk)
    left = await db.scalar(
        select(func.count())
        .select_from(DeviceTelemetry)
        .where(DeviceTelemetry.id <= old)
    )
    return int(left or 0)


async def test_reports_older_than_any_read_are_not_kept_for_ever(
    desk: httpx.AsyncClient, db: AsyncSession
) -> None:
    """Nothing reads a report past CRASHES_SINCE (30 days); one a year older is dead weight."""
    left = await _reports_kept_at_age(desk, db, CRASHES_SINCE + timedelta(days=365))
    assert left == 0, f"{left} of 3 reports 395 days old are still stored"


async def test_control_a_report_a_read_still_wants_is_kept(
    desk: httpx.AsyncClient, db: AsyncSession
) -> None:
    assert await _reports_kept_at_age(desk, db, timedelta(days=1)) == 3


# --- 4. JSON a column cannot hold ---


@pytest.mark.parametrize(
    "body",
    [
        '{"wifi_rssi": NaN}',
        '{"battery_voltage": NaN}',
        '{"uptime_seconds": Infinity}',
        '{"free_heap_bytes": 1e400}',
        '{"uptime_seconds": ' + "9" * 5000 + "}",
        '{"errors": [{"code": "x", "at": 1e300}]}',
        '{"errors": [{"code": "x", "at": NaN}]}',
        '{"page_frames": [{"screen": NaN, "first_ms": 1}]}',
        '{"errors": ' + "[" * 8000 + "]" * 8000 + "}",
        '{"crash": {"lines": ["\\ud800\\u0000x"]}}',
    ],
)
async def test_control_no_report_body_is_a_5xx(
    desk: httpx.AsyncClient, db: AsyncSession, body: str
) -> None:
    held = await claimed(desk, db)
    answer = await desk.post(
        f"{API}/{held['device_id']}/telemetry",
        content=body,
        headers={**bearer(held["api_key"]), "Content-Type": "application/json"},
    )
    assert answer.status_code < 500, answer.text
    assert (await poll(desk, held)).status_code == 200
