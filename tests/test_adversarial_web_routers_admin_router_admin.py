"""The admin's pages under attack (LUXTOKENS-221): the Database page while a TimescaleDB job runs
or before one has succeeded, a claim code PostgreSQL cannot compare, a default show time Python
calls a digit and cannot read, and a claim code left behind by New key. Each finding has a control
that passes beside it."""

import asyncio
from collections.abc import AsyncIterator, Iterator

import asyncpg
import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.models.enum_model import DeviceStatus
from tests.conftest import TEST_DATABASE, signed_in_client
from tests.store_rows import job_ran
from tests.test_admin_claim import CLAIM, MAC, VERIFY, device, register

DATABASE = "/admin/database"
PLAYLISTS = "/admin/playlists"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in; an unhandled error is answered as the server answers it, a 500."""
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        yield client


# ---- the Database page and TimescaleDB's own '-infinity' ------------------------------------


async def test_control_the_scheduler_writes_minus_infinity_while_a_job_runs() -> None:
    """What the real extension's view answers while a job runs, read on a connection of its own:
    a job that sleeps, started by the scheduler, never by the test."""
    con = await asyncpg.connect(
        TEST_DATABASE.set(drivername="postgresql").render_as_string(hide_password=False)
    )
    job = None
    try:
        await con.execute(
            "CREATE OR REPLACE PROCEDURE adv_sleep(job_id int, config jsonb) LANGUAGE plpgsql"
            " AS $$ BEGIN PERFORM pg_sleep(6); END $$"
        )
        job = await con.fetchval("SELECT add_job('adv_sleep', '1 hour')")
        seen = None
        for _ in range(200):
            seen = await con.fetchrow(
                "SELECT job_status, next_start::text, last_successful_finish::text"
                " FROM timescaledb_information.job_stats WHERE job_id = $1",
                job,
            )
            if seen is not None and seen["job_status"] == "Running":
                break
            await asyncio.sleep(0.1)
        assert seen is not None and seen["job_status"] == "Running"
        assert seen["next_start"] == "-infinity"
        assert seen["last_successful_finish"] == "-infinity"
    finally:
        if job is not None:
            await con.execute("SELECT delete_job($1)", job)
        await con.execute("DROP PROCEDURE IF EXISTS adv_sleep(int, jsonb)")
        await con.close()


async def test_control_the_database_page_renders_with_a_scheduled_job(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    await job_ran(
        db, next_start="2026-12-23 06:00+00", last_success="2026-12-22 06:00+00"
    )
    assert (await admin.get(DATABASE)).status_code == 200


async def test_the_database_page_opens_while_a_job_is_running(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    await job_ran(db, next_start="-infinity", last_success="2026-12-22 06:00+00")
    answer = await admin.get(DATABASE)
    assert answer.status_code == 200


async def test_a_job_that_never_succeeded_shows_no_date(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    await job_ran(db, next_start="2026-12-23 06:00+00", last_success="-infinity")
    answer = await admin.get(DATABASE)
    assert answer.status_code == 200
    assert "2025y ago" not in answer.text and "2,025y ago" not in answer.text


# ---- typed values that become a 500 ---------------------------------------------------------


@pytest.mark.parametrize("path", [VERIFY, CLAIM])
async def test_control_an_unknown_code_is_404(
    admin: httpx.AsyncClient, path: str
) -> None:
    assert (await admin.post(path, data={"claim_code": "ZZZZZZ"})).status_code == 404


@pytest.mark.parametrize("path", [VERIFY, CLAIM])
async def test_a_code_holding_a_nul_is_refused_not_a_500(
    admin: httpx.AsyncClient, path: str
) -> None:
    answer = await admin.post(path, data={"claim_code": "ZZ\x00ZZZ"})
    assert answer.status_code in (404, 422)


def playlist_with(rotate: str) -> dict[str, str]:
    return {"name": "Desk", "page": "overview", "rotate_seconds": rotate}


async def test_control_a_default_show_time_that_is_no_number_is_422(
    admin: httpx.AsyncClient,
) -> None:
    assert (await admin.post(PLAYLISTS, data=playlist_with("3x"))).status_code == 422


async def test_a_superscript_default_show_time_is_422_not_a_500(
    admin: httpx.AsyncClient,
) -> None:
    answer = await admin.post(PLAYLISTS, data=playlist_with("3²"))
    assert answer.status_code == 422


# ---- New key and the claim code it leaves ---------------------------------------------------


async def test_control_a_reregistered_displays_code_gives_it_its_key(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    first = await register(admin)
    await admin.post(CLAIM, data={"claim_code": first["claim_code"], "name": "Desk"})
    again = await register(admin)
    r = await admin.post(CLAIM, data={"claim_code": again["claim_code"], "name": ""})
    assert r.status_code == 303
    config = await admin.get(
        f"/api/v1/devices/{again['device_id']}/config",
        headers={"Authorization": f"Bearer {again['api_key']}"},
    )
    assert config.status_code == 200


async def test_new_key_ends_the_claim_code_of_the_key_it_drops(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """The display registered again and waits with a code; New key drops its pending key, but the
    code stays live: claiming it says Claimed and turns on a display whose key works nowhere."""
    first = await register(admin)
    await admin.post(CLAIM, data={"claim_code": first["claim_code"], "name": "Desk"})
    again = await register(admin)
    device_id = again["device_id"]
    await admin.post(f"/admin/devices/{device_id}/disable")
    r = await admin.post(f"/admin/devices/{device_id}/key", data={"confirmed": "1"})
    assert r.status_code == 303
    claimed = await admin.post(
        CLAIM, data={"claim_code": again["claim_code"], "name": ""}
    )
    config = await admin.get(
        f"/api/v1/devices/{device_id}/config",
        headers={"Authorization": f"Bearer {again['api_key']}"},
    )
    held = await device(db, MAC)
    assert claimed.status_code == 404
    assert config.status_code == 401
    assert held.status is DeviceStatus.DISABLED


# ---- a stranger's registration of a claimed display's MAC -------------------------------------

WAITING = "shows a claim code: claim it"


async def test_control_a_display_waiting_with_a_live_code_says_so(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    first = await register(admin)
    await admin.post(CLAIM, data={"claim_code": first["claim_code"], "name": "Desk"})
    assert WAITING not in (await admin.get("/admin/")).text
    await register(admin)
    assert WAITING in (await admin.get("/admin/")).text


async def test_a_registration_nobody_asks_for_any_more_stops_asking_to_be_claimed(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    """One registration with the display's MAC and no credential, never heard from again: its
    code has expired, so nothing shows one, and the display itself still works."""
    first = await register(admin)
    await admin.post(CLAIM, data={"claim_code": first["claim_code"], "name": "Desk"})
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as stranger:
        await register(stranger)
    await db.execute(
        text(
            "UPDATE device SET claim_code_expires_at = now() - interval '30 days'"
            " WHERE mac_address = :mac"
        ),
        {"mac": MAC},
    )
    config = await admin.get(
        f"/api/v1/devices/{first['device_id']}/config",
        headers={"Authorization": f"Bearer {first['api_key']}"},
    )
    assert config.json()["data"]["status"] == "active"
    assert WAITING not in (await admin.get("/admin/")).text
