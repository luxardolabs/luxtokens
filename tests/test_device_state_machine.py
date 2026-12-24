"""The device lifecycle as a state machine: every state and call, and every pair of calls, leave
no row the CHECKs forbid and no code that claims a key it was not shown to; a claim-code clash
during registration keeps the key it answers; a malformed key is refused before any query."""

import asyncio
import itertools
import secrets
from collections.abc import AsyncIterator, Awaitable, Iterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.db.database import async_session_maker
from app.main import app
from app.models.device_model import Device
from app.models.enum_model import DeviceStatus
from app.schemas.device_schema import DeviceRegisterRequest
from app.services.core.device_core_service import DeviceCoreService, hash_key

API = "/api/v1/devices"
SETTLE_S = 0.5
BOUND_S = 10.0


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


def body(mac: str) -> dict[str, str]:
    return {"mac_address": mac, "hardware_model": "d1001", "firmware_version": "0.1.0"}


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def register(client: httpx.AsyncClient, mac: str) -> dict[str, str]:
    answer = await client.post(f"{API}/register", json=body(mac))
    assert answer.status_code == 201, answer.text
    data: dict[str, str] = answer.json()["data"]
    return data


async def row(mac: str) -> Device:
    async with async_session_maker() as s:
        device = await s.scalar(select(Device).where(Device.mac_address == mac))
    assert device is not None
    return device


async def claim(code: str) -> None:
    async with async_session_maker() as s, s.begin():
        assert await DeviceCoreService(s).claim(code, "desk")


def _clashing_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    fresh = (f"Q{n:05d}".replace("0", "Z").replace("1", "Y") for n in itertools.count())
    chars = itertools.chain.from_iterable(itertools.chain(["CLASHX", "CLASHX"], fresh))
    monkeypatch.setattr(secrets, "choice", lambda _alphabet: next(chars))


async def clash_with(mac: str, request: Awaitable[httpx.Response]) -> httpx.Response:
    other = async_session_maker()
    try:
        await other.begin()
        await DeviceCoreService(other).register(
            DeviceRegisterRequest.model_validate(body(mac))
        )
        racing = asyncio.ensure_future(request)
        await asyncio.sleep(SETTLE_S)
        await other.commit()
        answer = await asyncio.wait_for(racing, BOUND_S)
    finally:
        await other.close()
    return answer


# --- 1. a re-registration of an UNCLAIMED device whose claim code clashes ---


async def test_unclaimed_re_registration_clashing_on_a_code_stores_the_key_it_answers(
    client: httpx.AsyncClient, real_commits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = "70:B8:F6:EF:00:01"
    first = await register(client, mac)
    _clashing_codes(monkeypatch)
    answer = await clash_with(
        "70:B8:F6:EF:00:02", client.post(f"{API}/register", json=body(mac))
    )
    assert answer.status_code == 201, answer.text
    data = answer.json()["data"]
    after = await row(mac)
    assert after.status is DeviceStatus.UNCLAIMED
    config = await client.get(
        f"{API}/{data['device_id']}/config", headers=bearer(data["api_key"])
    )
    assert (
        after.api_key_hash == hash_key(data["api_key"]) and config.status_code == 200
    ), (
        f"registration answered key ...{data['api_key'][-4:]} but the row keeps "
        f"{'the first key' if after.api_key_hash == hash_key(first['api_key']) else 'another'};"
        f" config with the answered key: {config.status_code}"
    )


async def test_new_device_registration_clashing_on_a_code_stores_the_key_it_answers(
    client: httpx.AsyncClient, real_commits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = "70:B8:F6:EF:00:03"
    _clashing_codes(monkeypatch)
    answer = await clash_with(
        "70:B8:F6:EF:00:04", client.post(f"{API}/register", json=body(mac))
    )
    assert answer.status_code == 201, answer.text
    data = answer.json()["data"]
    after = await row(mac)
    assert after.api_key_hash == hash_key(data["api_key"])
    assert after.claim_code == data["claim_code"]


async def test_control_claimed_re_registration_clash_keeps_the_pending_key(
    client: httpx.AsyncClient, real_commits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = "70:B8:F6:EF:00:05"
    first = await register(client, mac)
    await claim(first["claim_code"])
    _clashing_codes(monkeypatch)
    answer = await clash_with(
        "70:B8:F6:EF:00:06", client.post(f"{API}/register", json=body(mac))
    )
    assert answer.status_code == 201, answer.text
    after = await row(mac)
    assert after.pending_key_hash == hash_key(answer.json()["data"]["api_key"])
    assert after.claim_code == answer.json()["data"]["claim_code"]


# --- 2. a waiting display's config whose new code clashes keeps what it recorded ---


async def test_config_drawing_a_clashing_code_still_records_last_seen(
    client: httpx.AsyncClient, real_commits: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = "70:B8:F6:EF:00:07"
    device = await register(client, mac)
    async with async_session_maker() as s, s.begin():
        found = await s.scalar(select(Device).where(Device.mac_address == mac))
        assert found is not None
        found.claim_code = None
        found.claim_code_expires_at = None
        found.last_seen_at = None
        found.firmware_version = "old"
    _clashing_codes(monkeypatch)
    answer = await clash_with(
        "70:B8:F6:EF:00:08",
        client.get(
            f"{API}/{device['device_id']}/config?firmware_version=new",
            headers=bearer(device["api_key"]),
        ),
    )
    assert answer.status_code == 200, answer.text
    after = await row(mac)
    assert after.firmware_version == "new" and after.last_seen_at is not None, (
        f"config answered 200 but the row keeps firmware {after.firmware_version!r}, "
        f"last_seen {after.last_seen_at}"
    )


# --- 3. hostile numbers ---


async def test_a_battery_voltage_past_a_float_is_not_a_5xx(
    client: httpx.AsyncClient, real_commits: None
) -> None:
    device = await register(client, "70:B8:F6:EF:00:09")
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        content=b'{"battery_voltage": 1' + b"0" * 400 + b"}",
        headers={**bearer(device["api_key"]), "Content-Type": "application/json"},
    )
    assert answer.status_code < 500, answer.text


# --- 4. the lifecycle as a state machine: every state x every call, then claim what was shown ---

STATES = [
    "unclaimed",
    "unclaimed-expired",
    "unclaimed-nocode",
    "active",
    "disabled",
    "active+pending",
    "active+pending-expired",
    "disabled+pending",
    "disabled+pending-expired",
]
CALLS = [
    "register",
    "config-own",
    "config-pending",
    "telemetry-own",
    "telemetry-pending",
    "refresh-own",
    "refresh-pending",
]
CASES = [
    (s, c)
    for s in STATES
    for c in CALLS
    if "+pending" in s or not c.endswith("-pending")
]


async def _state(
    client: httpx.AsyncClient, db: AsyncSession, mac: str, state: str
) -> tuple[dict[str, str], dict[str, str] | None]:
    own = await register(client, mac)
    pending: dict[str, str] | None = None
    if not state.startswith("unclaimed"):
        assert await DeviceCoreService(db).claim(own["claim_code"], "desk")
        await db.flush()
    if state.startswith("disabled"):
        await db.execute(
            text("UPDATE device SET status = 'disabled' WHERE mac_address = :m"),
            {"m": mac},
        )
    if "+pending" in state:
        pending = await register(client, mac)
    if state.endswith("-expired"):
        await db.execute(
            text(
                "UPDATE device SET claim_code_expires_at = now() - interval '1 hour' "
                "WHERE mac_address = :m"
            ),
            {"m": mac},
        )
    if state.endswith("-nocode"):
        await db.execute(
            text(
                "UPDATE device SET claim_code = NULL, claim_code_expires_at = NULL "
                "WHERE mac_address = :m"
            ),
            {"m": mac},
        )
    return own, pending


async def _keys(db: AsyncSession, mac: str) -> tuple[str, str, str | None]:
    found = (
        await db.execute(
            text(
                "SELECT status, api_key_hash, pending_key_hash FROM device "
                "WHERE mac_address = :m"
            ),
            {"m": mac},
        )
    ).one()
    return found[0], found[1], found[2]


@pytest.mark.parametrize(("state", "call"), CASES)
async def test_every_state_and_call_answers_a_code_that_claims_the_key_it_was_shown(
    client: httpx.AsyncClient, db: AsyncSession, state: str, call: str
) -> None:
    mac = f"70:B8:F6:EC:{STATES.index(state) + 1:02X}:{CALLS.index(call) + 1:02X}"
    own, pending = await _state(client, db, mac, state)
    status_before, _, _ = await _keys(db, mac)
    key = (
        pending["api_key"] if pending and call.endswith("-pending") else own["api_key"]
    )
    url = f"{API}/{own['device_id']}"
    shown: tuple[str, str] | None = None  # (code, the key it was shown to)
    if call == "register":
        answer = await client.post(f"{API}/register", json=body(mac))
        assert answer.status_code == 201, answer.text
        data = answer.json()["data"]
        shown = (data["claim_code"], data["api_key"])
    elif call.startswith("config"):
        answer = await client.get(f"{url}/config", headers=bearer(key))
        assert answer.status_code == 200, answer.text
        data = answer.json()["data"]
        if call == "config-own" and status_before != "unclaimed":
            assert data["status"] == status_before, data
            assert data["claim_code"] is None, data
        else:
            assert data["status"] == "unclaimed", data
            assert data["claim_code"], data
            shown = (data["claim_code"], key)
    elif call.startswith("telemetry"):
        answer = await client.post(
            f"{url}/telemetry", json={"wifi_rssi": -40}, headers=bearer(key)
        )
        assert answer.status_code == 200, answer.text
    else:
        answer = await client.post(f"{url}/refresh-claim-code", headers=bearer(key))
        if call == "refresh-own" and status_before != "unclaimed":
            assert answer.status_code == 409, answer.text
        else:
            assert answer.status_code == 200, answer.text
            shown = (answer.json()["data"]["claim_code"], key)
    status_after, api_hash, pending_hash = await _keys(db, mac)
    assert not (status_after == "unclaimed" and pending_hash is not None)
    if status_before != "unclaimed":
        assert api_hash == hash_key(own["api_key"]), "a claimed device lost its key"
    if shown is not None:
        code, shown_to = shown
        assert await DeviceCoreService(db).claim(code, "desk"), (
            f"the code {code} answered to a key is not claimable"
        )
        await db.flush()
        status_c, api_c, pending_c = await _keys(db, mac)
        assert (
            status_c == "active" and api_c == hash_key(shown_to) and pending_c is None
        ), (
            f"claiming the code shown to one key left the device on another "
            f"({status_c}, api={'shown' if api_c == hash_key(shown_to) else 'other'})"
        )
        works = await client.get(f"{url}/config", headers=bearer(shown_to))
        assert works.status_code == 200 and works.json()["data"]["status"] == "active"


# --- 5. two calls in a row: every code ever shown, if still claimable, claims the key it was shown


async def _do(
    client: httpx.AsyncClient,
    mac: str,
    url: str,
    call: str,
    own: dict[str, str],
    pending: dict[str, str] | None,
) -> tuple[tuple[str, str] | None, dict[str, str] | None]:
    """Run one call; answer (code shown, key shown to) and the pending registration if the call
    made a new one (a register of a claimed device)."""
    key = (
        pending["api_key"] if pending and call.endswith("-pending") else own["api_key"]
    )
    if call == "register":
        answer = await client.post(f"{API}/register", json=body(mac))
        assert answer.status_code == 201, answer.text
        data = answer.json()["data"]
        return (data["claim_code"], data["api_key"]), data
    if call.startswith("config"):
        answer = await client.get(f"{url}/config", headers=bearer(key))
        assert answer.status_code in (200, 401), answer.text
        if answer.status_code == 200 and answer.json()["data"]["claim_code"]:
            return (answer.json()["data"]["claim_code"], key), None
        return None, None
    if call.startswith("telemetry"):
        answer = await client.post(f"{url}/telemetry", json={}, headers=bearer(key))
        assert answer.status_code in (200, 401), answer.text
        return None, None
    answer = await client.post(f"{url}/refresh-claim-code", headers=bearer(key))
    assert answer.status_code in (200, 401, 409), answer.text
    if answer.status_code == 200:
        return (answer.json()["data"]["claim_code"], key), None
    return None, None


PAIRS = [
    (s, a, b)
    for s in STATES
    for a in CALLS
    for b in CALLS
    if "+pending" in s or not (a.endswith("-pending") or b.endswith("-pending"))
]


@pytest.mark.parametrize(("state", "first", "second"), PAIRS)
async def test_two_calls_leave_no_code_naming_another_key(
    client: httpx.AsyncClient, db: AsyncSession, state: str, first: str, second: str
) -> None:
    mac = (
        f"70:B8:{STATES.index(state) + 1:02X}:"
        f"{CALLS.index(first) + 1:02X}:{CALLS.index(second) + 1:02X}:01"
    )
    own, pending = await _state(client, db, mac, state)
    url = f"{API}/{own['device_id']}"
    shown: list[tuple[str, str]] = []
    if pending:
        shown.append((pending["claim_code"], pending["api_key"]))
    elif state == "unclaimed":
        shown.append((own["claim_code"], own["api_key"]))
    for call in (first, second):
        code, new = await _do(client, mac, url, call, own, pending)
        if code:
            shown.append(code)
        if new is not None:
            if (await _keys(db, mac))[0] == "unclaimed":
                own = new
            else:
                pending = new
    for code, shown_to in shown:
        status_b = (await _keys(db, mac))[0]
        claimed = await DeviceCoreService(db).claim(code, "desk")
        await db.flush()
        if claimed is None:
            continue
        api_c = (await _keys(db, mac))[1]
        assert api_c == hash_key(shown_to), (
            f"{state} then {first}, {second}: code {code} was shown to one key and claimed "
            f"the device for another (before: {status_b})"
        )
        break


# --- 6. a key holding a byte PostgreSQL cannot store (in-process only: the real server's
# parser refuses a NUL in a header before the app; obs-text bytes it lets through) ---


@pytest.mark.parametrize(
    "raw",
    [b"ltd_\x00AAAAAAA" + b"A" * 35, b"ltd_\xff\xfeAAAAAA" + b"A" * 35],
    ids=["nul", "obs-text"],
)
async def test_a_key_with_a_byte_postgres_cannot_store_is_not_a_5xx(
    client: httpx.AsyncClient, raw: bytes
) -> None:
    device = await register(client, "70:B8:F6:EF:00:0A")
    answer = await client.get(
        f"{API}/{device['device_id']}/config",
        headers={b"Authorization": b"Bearer " + raw},
    )
    assert answer.status_code == 401, answer.text


def test_the_real_servers_parser_refuses_a_nul_in_a_header() -> None:
    """Whether the NUL above reaches the app on the real stack (uvicorn[standard]: httptools)."""
    import httptools

    request = (
        b"GET /api/v1/devices/x/config HTTP/1.1\r\nHost: a\r\n"
        b"Authorization: Bearer ltd_\x00AAAA\r\n\r\n"
    )
    parser = httptools.HttpRequestParser(object())
    with pytest.raises(httptools.HttpParserError):
        parser.feed_data(request)


# --- 7. the migration builds what the models say (the device tables) ---


async def test_the_migrated_device_tables_match_the_models(db: AsyncSession) -> None:
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy.engine import Connection

    from app.models.base_model import Base

    def diff(sync_conn: Connection) -> list[object]:
        context = MigrationContext.configure(
            sync_conn, opts={"compare_type": True, "compare_server_default": True}
        )
        return [
            d for d in compare_metadata(context, Base.metadata) if "device" in repr(d)
        ]

    conn = await db.connection()
    found = await conn.run_sync(diff)
    assert found == [], found
