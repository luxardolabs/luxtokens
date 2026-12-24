"""With no InfluxDB configured the app starts, the snapshot has no hosts, nothing asks InfluxDB
anything, and readiness answers from the board alone. Each case has a control with it set."""

import base64
from collections.abc import AsyncIterator

import httpx
import pytest
from influxdb_client.client.exceptions import InfluxDBError
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import InfluxReader
from app.core.config import Settings
from app.models.device_model import DevicePlaylist
from app.models.enum_model import DevicePage
from app.services.core import usage_core_service as core
from app.services.core.device_core_service import playlist_settings
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client, snapshot_with

TOKEN = base64.b64encode(bytes(range(64))).decode()
HOST_QUERIES = (core.Q_HOST_CPU, core.Q_HOST_MEM, core.Q_HOST_NOW)
svc = core.usage_core_service


def _env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for key in ("INFLUX__URL", "INFLUX__TOKEN", "INFLUX__ORG", "INFLUX__SYSTEM_BUCKET"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ALLOWED_HOSTS", "localhost")
    for key, value in values.items():
        monkeypatch.setenv(key, value)


def test_no_influx_variables_start_with_no_influx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _env(monkeypatch)
    assert Settings().influx is None


def test_control_influx_variables_start_with_influx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _env(
        monkeypatch,
        INFLUX__URL="http://influx.invalid:8086",
        INFLUX__TOKEN=TOKEN,
        INFLUX__ORG="test-org",
    )
    influx = Settings().influx
    assert influx is not None
    assert influx.base_url == "http://influx.invalid:8086"


@pytest.mark.parametrize(
    "values",
    [{"INFLUX__URL": "http://influx.invalid:8086"}, {"INFLUX__TOKEN": TOKEN}],
    ids=["url-without-token", "token-without-url"],
)
def test_half_an_influx_configuration_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, str]
) -> None:
    _env(monkeypatch, **values)
    with pytest.raises(ValidationError):
        Settings()


async def test_without_influx_the_snapshot_has_no_hosts_and_asks_influx_nothing(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core.settings, "influx", None)
    snap = await snapshot_with(reader, {})
    asked = [q for q, _ in reader.received if q in HOST_QUERIES]
    assert asked == [], (
        f"{len(asked)} InfluxDB host queries with no InfluxDB configured"
    )
    assert snap.hosts == []


async def test_control_with_influx_the_snapshot_reads_the_hosts(
    reader: FakeReader,
) -> None:
    snap = await snapshot_with(reader, {})
    asked = {q for q, _ in reader.received if q in HOST_QUERIES}
    assert asked == set(HOST_QUERIES)
    assert [h.host for h in snap.hosts] == list(core.settings.metric_hosts)


class NoPing(FakeReader):
    """Every read answers, but /ping fails: InfluxDB is not there."""

    async def version(self) -> str:
        raise InfluxDBError(message="no InfluxDB here")


async def test_without_influx_readiness_answers_from_the_board(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core.settings, "influx", None)
    monkeypatch.setattr(core, "influx", NoPing())
    svc.start_keeping_warm()
    first = svc._first_done
    assert first is not None
    await first.wait()
    ready = await svc.reachable()
    await svc.close()
    assert ready, "readiness pinged InfluxDB with none configured"


async def test_control_with_influx_a_failed_ping_is_not_ready(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core, "influx", NoPing())
    svc.start_keeping_warm()
    first = svc._first_done
    assert first is not None
    await first.wait()
    ready = await svc.reachable()
    await svc.close()
    assert not ready


async def test_without_influx_the_client_opens_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(core.settings, "influx", None)
    reader = InfluxReader()
    await reader.open()
    assert reader._client is None
    await reader.close()


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


async def test_without_influx_today_draws_no_hosts_section(
    client: httpx.AsyncClient, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core.settings, "influx", None)
    seed(reader)
    r = await client.get("/")
    assert r.status_code == 200
    assert "processor · memory" not in r.text
    assert "Show or hide hosts" not in r.text


async def test_control_with_influx_today_draws_the_hosts_section(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    r = await client.get("/")
    assert r.status_code == 200
    assert "processor · memory, last 6h" in r.text


async def test_without_influx_a_new_playlist_offers_no_hosts_screen(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(core.settings, "influx", None)
    page = (await client.get("/admin/playlists/new")).text
    assert 'value="overview"' in page
    assert 'value="hosts"' not in page


async def test_control_with_influx_a_new_playlist_offers_the_hosts_screen(
    client: httpx.AsyncClient,
) -> None:
    page = (await client.get("/admin/playlists/new")).text
    assert 'value="hosts"' in page


def test_without_influx_a_stored_playlist_is_served_without_its_hosts_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(core.settings, "influx", None)
    playlist = DevicePlaylist(
        name="desk",
        pages=["hosts", "today"],
        page_seconds={},
        page_show_seconds={},
        rotate_seconds=30,
        show_countdown=False,
    )
    assert playlist_settings(playlist).pages == [DevicePage.TODAY]
    only_hosts = DevicePlaylist(
        name="hosts only",
        pages=["hosts"],
        page_seconds={},
        page_show_seconds={},
        rotate_seconds=30,
        show_countdown=False,
    )
    assert DevicePage.HOSTS not in playlist_settings(only_hosts).pages
