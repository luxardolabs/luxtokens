"""The device API at its edges: an error time at the ends of the calendar, what a pending key
reads, the body cap against a lying Content-Length or a client gone mid-body, and the code on a
real screen against a stranger's registration."""

import contextlib
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.services.core.device_core_service import DeviceCoreService
from tests.test_admin_device import raw_playlist

API = "/api/v1/devices"
MAC = "70:B8:F6:AC:00:01"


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


def body(mac: str = MAC) -> dict[str, str]:
    return {"mac_address": mac, "hardware_model": "d1001", "firmware_version": "0.1.0"}


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def register(client: httpx.AsyncClient, mac: str = MAC) -> dict[str, str]:
    answer = await client.post(f"{API}/register", json=body(mac))
    assert answer.status_code == 201, answer.text
    data: dict[str, str] = answer.json()["data"]
    return data


async def config(client: httpx.AsyncClient, device_id: str, key: str) -> httpx.Response:
    return await client.get(f"{API}/{device_id}/config", headers=bearer(key))


# --- 1. a registration racing the admin's claim of an unclaimed device takes it over ---


@pytest.mark.parametrize(
    "at", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:30:00-01:00"]
)
async def test_an_error_time_at_the_edge_of_the_calendar_is_not_a_500(
    client: httpx.AsyncClient, at: str
) -> None:
    device = await register(client)
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        json={"errors": [{"code": "x", "detail": "", "at": at}]},
        headers=bearer(device["api_key"]),
    )
    assert answer.status_code in (200, 422), (answer.status_code, answer.text)


async def test_control_an_ordinary_offset_error_time_is_taken(
    client: httpx.AsyncClient,
) -> None:
    device = await register(client)
    answer = await client.post(
        f"{API}/{device['device_id']}/telemetry",
        json={
            "errors": [{"code": "x", "detail": "", "at": "2026-01-01T00:00:00+01:00"}]
        },
        headers=bearer(device["api_key"]),
    )
    assert answer.status_code == 200


# --- 3. a dirty settings row the fix does not cover: still a 500 on every config ---


async def test_a_pending_key_reads_none_of_the_claimed_devices_settings(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    real = await register(client)
    assert await DeviceCoreService(db).claim(real["claim_code"], "desk") is not None
    await db.execute(
        text(
            "UPDATE device SET brightness_day = 13, theme_pack = 'ocean',"
            " night_start_hour = 3"
        )
    )
    await raw_playlist(db, real["device_id"], pages="ARRAY['hosts']")
    mine = (await config(client, real["device_id"], real["api_key"])).json()["data"]
    assert mine["brightness"]["day"] == 13  # control: the owner's key reads them
    assert mine["pages"] == ["hosts"]
    stranger = await register(client)
    theirs = (await config(client, real["device_id"], stranger["api_key"])).json()[
        "data"
    ]
    assert theirs["status"] == "unclaimed" and theirs["name"] is None
    leaked = {
        "brightness": theirs["brightness"],
        "pages": theirs["pages"],
        "theme": theirs["theme"],
    }
    assert theirs["brightness"]["day"] != 13 and theirs["pages"] != ["hosts"], leaked


# --- 5. the body cap: a client gone mid-body, a lying Content-Length ---


async def test_a_client_gone_mid_body_is_not_a_500() -> None:
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": f"{API}/register",
        "raw_path": f"{API}/register".encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"localhost"), (b"content-type", b"application/json")],
        "client": ("127.0.0.1", 50000),
        "server": ("localhost", 80),
    }
    incoming = [
        {"type": "http.request", "body": b'{"mac_address"', "more_body": True},
        {"type": "http.disconnect"},
    ]

    async def receive() -> dict[str, Any]:
        return incoming.pop(0) if incoming else {"type": "http.disconnect"}

    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    # A probe: the 500 sent is what is checked, not what the app raised after it.
    with contextlib.suppress(Exception):
        await app(scope, receive, send)
    statuses = [m["status"] for m in sent if m["type"] == "http.response.start"]
    assert all(s < 500 for s in statuses), statuses


async def test_a_small_content_length_over_a_large_body_is_refused(
    client: httpx.AsyncClient,
) -> None:
    big = b'{"pad":"' + b"A" * (64 * 1024) + b'"}'
    answer = await client.post(
        f"{API}/register",
        content=big,
        headers={"Content-Type": "application/json", "Content-Length": "10"},
    )
    assert answer.status_code == 413


# --- control: a reset real device and a stranger both register; the code binds its own key ---


async def test_control_the_code_on_the_real_screen_never_binds_the_strangers_key(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    first = await register(client)
    assert await DeviceCoreService(db).claim(first["claim_code"], "desk") is not None
    reset = await register(client)  # the real display, flash wiped: pending
    stranger = await register(client)  # waits beside the real display's registration
    # The admin types the code the real screen shows: the real display's key becomes the
    # device's, and the stranger's ends.
    assert await DeviceCoreService(db).claim(reset["claim_code"], "desk") is not None
    mine = await config(client, first["device_id"], reset["api_key"])
    assert mine.status_code == 200 and mine.json()["data"]["name"] == "desk"
    for ended in (stranger, first):
        gone = await config(client, first["device_id"], ended["api_key"])
        assert gone.status_code == 401
