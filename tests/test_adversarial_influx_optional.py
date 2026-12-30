"""With InfluxDB optional, attacked: the real InfluxReader with no
InfluxDB configured behind every page and route, the env shapes an operator writes, and what a
display shows with no InfluxDB. Each case has a control."""

import base64
from collections.abc import AsyncIterator

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import InfluxReader
from app.core.config import Settings
from app.services.core import usage_core_service as core
from tests.canned_rows import seed
from tests.conftest import FakeReader, claimed_device_key, signed_in_client, store_down

TOKEN = base64.b64encode(bytes(range(64))).decode()
PIECE = 6


def _leaked(text: str) -> list[str]:
    return [
        TOKEN[i : i + PIECE]
        for i in range(len(TOKEN) - PIECE + 1)
        if TOKEN[i : i + PIECE] in text
    ]


def _env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for key in (
        "INFLUX__URL",
        "INFLUX__TOKEN",
        "INFLUX__ORG",
        "INFLUX__SYSTEM_BUCKET",
        "INFLUX__TIMEOUT_MS",
        "INFLUX",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ALLOWED_HOSTS", "localhost")
    for key, value in values.items():
        monkeypatch.setenv(key, value)


# --- env shapes -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "values",
    [
        {"INFLUX__URL": ""},
        {"INFLUX__URL": "", "INFLUX__TOKEN": ""},
        {"INFLUX__URL": "", "INFLUX__TOKEN": TOKEN},
        {"INFLUX__ORG": "example-org"},
        {"INFLUX__SYSTEM_BUCKET": "system"},
        {"INFLUX__TIMEOUT_MS": "5000"},
        {"INFLUX__ORG": "example-org", "INFLUX__SYSTEM_BUCKET": "system"},
        {"INFLUX__URL": "http://influx.invalid:8086", "INFLUX__TOKEN": ""},
        {"INFLUX": "{}"},
    ],
    ids=[
        "url-empty",
        "url-and-token-empty",
        "url-empty-token-set",
        "org-alone",
        "bucket-alone",
        "timeout-alone",
        "env-example-minus-url-and-token",
        "token-empty",
        "influx-json-empty",
    ],
)
def test_a_partial_influx_env_refuses_without_the_token(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, str]
) -> None:
    _env(monkeypatch, **values)
    with pytest.raises(ValidationError) as refused:
        Settings()
    text = str(refused.value)
    assert "influx" in text
    assert not _leaked(text), _leaked(text)


def test_control_influx_null_json_starts_with_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _env(monkeypatch, INFLUX="null")
    assert Settings().influx is None


# --- the real reader behind every route, no InfluxDB ------------------------------------------


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


def _no_influx_real_reader(monkeypatch: pytest.MonkeyPatch) -> InfluxReader:
    """settings.influx None and the production InfluxReader (not a fake): any host read or ping
    that still happens raises RuntimeError("did not open") and shows up."""
    monkeypatch.setattr(core.settings, "influx", None)
    real = InfluxReader()
    monkeypatch.setattr(core, "influx", real)
    return real


async def test_no_influx_real_reader_ready_panel_and_api_hosts(
    client: httpx.AsyncClient,
    reader: FakeReader,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_influx_real_reader(monkeypatch)
    seed(reader)
    ready = await client.get("/health/ready")
    assert ready.status_code == 200, ready.text
    for path in ("/", "/panel", "/panel?span=24h", "/panel?span=1h", "/panel?span=12h"):
        page = await client.get(path)
        assert page.status_code == 200, (path, page.status_code)
        assert 'live-word">stale<' not in page.text, path
        assert "processor · memory" not in page.text, path
    key = await claimed_device_key(client, db)
    auth = {"Authorization": f"Bearer {key}"}
    for span in ("1h", "3h", "6h", "12h", "24h"):
        r = await client.get(f"/api/v1/usage/hosts?span={span}", headers=auth)
        assert r.status_code == 200, (span, r.text)
        assert r.json()["data"]["hosts"] == []
    overview = await client.get("/api/v1/usage/overview", headers=auth)
    assert overview.status_code == 200, overview.text
    await core.usage_core_service.close()


async def test_control_with_influx_fake_reader_ready(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    assert (await client.get("/health/ready")).status_code == 200
    await core.usage_core_service.close()


# --- what a display shows with no InfluxDB ---------------------------------------------------


async def _config_pages(client: httpx.AsyncClient, db: AsyncSession) -> list[str]:
    from sqlalchemy import select

    from app.models.device_model import Device

    key = await claimed_device_key(client, db)
    device = await db.scalar(
        select(Device).where(Device.mac_address == "70:B8:F6:0D:7E:57")
    )
    assert device is not None
    r = await client.get(
        f"/api/v1/devices/{device.id}/config",
        headers={"Authorization": f"Bearer {key}"},
    )
    assert r.status_code == 200, r.text
    pages: list[str] = r.json()["data"]["pages"]
    return pages


async def test_no_influx_a_display_rotates_to_no_empty_hosts_screen(
    client: httpx.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Today draws no hosts section with no InfluxDB; the display's standard screens still give
    the hosts screen 60 s of every rotation, painted "no host has sent figures yet"."""
    monkeypatch.setattr(core.settings, "influx", None)
    pages = await _config_pages(client, db)
    assert "hosts" not in pages, pages


async def test_control_with_influx_a_display_rotates_to_the_hosts_screen(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    assert "hosts" in await _config_pages(client, db)


# --- readiness wording with no InfluxDB --------------------------------------------------------


async def test_no_influx_a_not_ready_answer_does_not_blame_influxdb(
    client: httpx.AsyncClient, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_influx_real_reader(monkeypatch)
    reader.error = store_down()
    r = await client.get("/health/ready")
    assert r.status_code == 503
    assert "InfluxDB" not in r.text, r.text
    await core.usage_core_service.close()
