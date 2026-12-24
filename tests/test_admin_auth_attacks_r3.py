"""What an anonymous LAN visitor or a LAN device reaches: every page signs in, and /api is public
to the cookie gate, each API route checking its own credential."""

from collections.abc import AsyncIterator
from urllib.parse import urlencode

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device
from app.models.enum_model import DeviceStatus
from app.services.core import usage_core_service as core
from app.services.core.device_core_service import DeviceCoreService
from tests.conftest import FakeReader, claimed_device_key, signed_in_client

USAGE = "/api/v1/usage/overview"
AUTHORIZED = (200, 503)  # past the key check: the board's answer, or none yet


def _registration(mac: str) -> dict[str, str]:
    return {"mac_address": mac, "hardware_model": "d1001", "firmware_version": "t"}


@pytest.fixture
async def anon(reader: FakeReader) -> AsyncIterator[httpx.AsyncClient]:
    limiter.reset()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", follow_redirects=False
    ) as c:
        yield c
    await core.usage_core_service.close()
    limiter.reset()


@pytest.mark.parametrize(
    "path",
    [
        "/apiary",
        "/api",
        "/api/",
        "/api/v1",
        "/api/v1/usage",
        "/staticx",
        "/static",
        "/loginx",
        "/login/x",
        "/setupx",
        "/health/livex",
        "/health/ready/x",
        "/api/v1/usage/overview/",
        "/api/%2E%2E/admin/",
        "/api/..%2Fadmin/",
        "/static/..%2F..%2Fmain.py",
        "/api/v1/../../trends",
        "/docs",
        "/openapi.json",
    ],
)
async def test_public_prefix_paths_render_no_page(
    anon: httpx.AsyncClient, path: str
) -> None:
    """A path the plain prefix match lets through reaches no page and no usage figure."""
    answer = await anon.get(path)
    assert answer.status_code in (303, 307, 401, 404, 405), (path, answer.status_code)
    body = answer.text.lower()
    for leak in ("spend", "deskadmin", "devices", "<svg", "mac_address", "def "):
        assert leak not in body, (path, leak)


@pytest.mark.parametrize(
    "path", ["/", "/panel", "/trends", "/admin/", "/account/password"]
)
async def test_a_device_key_does_not_open_a_page(
    anon: httpx.AsyncClient, db: AsyncSession, path: str
) -> None:
    key = await claimed_device_key(anon, db)
    for headers, cookies in (
        ({"Authorization": f"Bearer {key}"}, {}),
        ({}, {"__Host-session": key}),
    ):
        anon.cookies.clear()
        for name, value in cookies.items():
            anon.cookies.set(name, value)
        answer = await anon.get(path, headers=headers)
        assert answer.status_code == 303, (path, answer.status_code)
        assert answer.headers["location"] == f"/login?{urlencode({'next_path': path})}"


async def test_pending_key_stays_refused_after_another_device_is_claimed(
    anon: httpx.AsyncClient, db: AsyncSession
) -> None:
    claimed_key = await claimed_device_key(anon, db)  # MAC 70:B8:F6:0D:7E:57, active
    # A LAN attacker re-registers the claimed MAC: a pending key on the active device.
    limiter.reset()
    stolen = await anon.post(
        "/api/v1/devices/register", json=_registration("70:B8:F6:0D:7E:57")
    )
    assert stolen.status_code == 201
    pending = stolen.json()["data"]["api_key"]
    # The admin claims a different device.
    other = await anon.post(
        "/api/v1/devices/register", json=_registration("70:B8:F6:0D:7E:58")
    )
    assert await DeviceCoreService(db).claim(other.json()["data"]["claim_code"], "b")
    await db.flush()
    limiter.reset()
    refused = await anon.get(USAGE, headers={"Authorization": f"Bearer {pending}"})
    assert refused.status_code == 403
    # Control: the claimed device's own key still reads.
    ok = await anon.get(USAGE, headers={"Authorization": f"Bearer {claimed_key}"})
    assert ok.status_code in AUTHORIZED, ok.text
    other_ok = await anon.get(
        USAGE, headers={"Authorization": f"Bearer {other.json()['data']['api_key']}"}
    )
    assert other_ok.status_code in AUTHORIZED


async def test_unclaimed_and_disabled_devices_are_refused(
    anon: httpx.AsyncClient, db: AsyncSession
) -> None:
    fresh = await anon.post(
        "/api/v1/devices/register", json=_registration("70:B8:F6:0D:7E:59")
    )
    unclaimed = fresh.json()["data"]["api_key"]
    assert (
        await anon.get(USAGE, headers={"Authorization": f"Bearer {unclaimed}"})
    ).status_code == 403
    key = await claimed_device_key(anon, db)
    assert (
        await anon.get(USAGE, headers={"Authorization": f"Bearer {key}"})
    ).status_code in AUTHORIZED
    await db.execute(
        update(Device)
        .where(Device.mac_address == "70:B8:F6:0D:7E:57")
        .values(status=DeviceStatus.DISABLED)
    )
    await db.flush()
    assert (
        await anon.get(USAGE, headers={"Authorization": f"Bearer {key}"})
    ).status_code == 403
    assert (await anon.get(USAGE)).status_code == 401
    assert (
        await anon.get(
            "/api/v1/usage/trends",
            params={"repo": "x"},
            headers={"Authorization": "Bearer "},
        )
    ).status_code == 401


async def test_d1001_flow_register_config_claim_read(
    anon: httpx.AsyncClient, db: AsyncSession
) -> None:
    """register -> unclaimed config -> claim through the QR link's page -> usage reads."""
    reg = (
        await anon.post(
            "/api/v1/devices/register", json=_registration("70:B8:F6:0D:7E:5A")
        )
    ).json()["data"]
    auth = {"Authorization": f"Bearer {reg['api_key']}"}
    cfg = await anon.get(f"/api/v1/devices/{reg['device_id']}/config", headers=auth)
    assert cfg.status_code == 200 and cfg.json()["data"]["status"] == "unclaimed"
    assert (await anon.get(USAGE, headers=auth)).status_code == 403
    async with signed_in_client(db) as admin:
        qr = await admin.get("/admin/devices/claim", params={"code": reg["claim_code"]})
        assert qr.status_code == 200
        claimed = await admin.post(
            "/admin/devices/claim",
            data={"claim_code": reg["claim_code"], "name": "desk", "prefilled": "1"},
        )
        assert claimed.status_code == 303
    cfg = await anon.get(f"/api/v1/devices/{reg['device_id']}/config", headers=auth)
    assert cfg.json()["data"]["status"] == "active"
    assert (await anon.get(USAGE, headers=auth)).status_code in AUTHORIZED
