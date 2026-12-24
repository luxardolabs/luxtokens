"""The readiness answer and the log lines on the board's failure paths, and a connection pool
that holds a whole cycle and a probe's /ping on any host. Each case has a control."""

import logging
from collections.abc import AsyncIterator, Mapping

import httpx
import pytest
from influxdb_client.client.exceptions import InfluxDBError

from app.clients import influx_client
from app.clients.influx_client import Row
from app.main import app
from app.models.enum_model import BreakdownDimension, HostSpan
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader, serve_reads

svc = core.usage_core_service


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        yield c


class Failing(FakeReader):
    """/ping answers as InfluxDB; every query raises a fresh error (a defect, or InfluxDB's)."""

    def __init__(self, defect: bool) -> None:
        super().__init__()
        self.defect = defect

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if self.defect:
            raise ZeroDivisionError("a bug")
        raise InfluxDBError(message="down")


async def _first_cycle_over() -> None:
    svc.start_keeping_warm()
    first = svc._first_done
    assert first is not None
    await first.wait()


# --- 1: a defect with no board: readiness answers 503 (not ready), never a 500 ---------------


async def test_a_defect_with_no_board_makes_ready_a_503_not_a_500(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    serve_reads(monkeypatch, Failing(defect=True))
    await _first_cycle_over()  # the first cycle ended with a defect: no board
    r = await client.get("/health/ready")
    await svc.close()
    assert r.status_code == 503, (
        f"readiness answered {r.status_code} {r.text!r}: the probe's ReadCycleError escapes "
        "reachable() (it catches only InfluxDB errors), so the docs' 'failed cycle is the next "
        "probe's 503' is a 500 with a traceback"
    )


async def test_control_an_influx_failure_with_no_board_makes_ready_a_503(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, client: httpx.AsyncClient
) -> None:
    serve_reads(monkeypatch, Failing(defect=False))
    await _first_cycle_over()
    r = await client.get("/health/ready")
    await svc.close()
    assert r.status_code == 503


async def test_reachable_answers_false_on_a_defect(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_reads(monkeypatch, Failing(defect=True))
    await _first_cycle_over()
    try:
        answer: object = await svc.reachable()
    except Exception as e:
        answer = e
    await svc.close()
    assert answer is False, f"reachable() gave {answer!r}, not False"


# --- 2: a part that fails (host set, breakdown) is logged ------------------------------------


class PartFails(FakeReader):
    """InfluxDB refuses one part's query (the `system` bucket's CPU; one breakdown), or the base."""

    def __init__(self, which: str) -> None:
        super().__init__()
        self.which = which

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        p = params or {}
        if self.which == "hosts" and flux == core.Q_HOST_CPU:
            raise InfluxDBError(message="unauthorized access to bucket system")
        if (
            self.which == "breakdown"
            and flux == core.Q_BREAKDOWN
            and p.get("tag") == "mcp_server.name"
        ):
            raise InfluxDBError(message="query exceeded memory limit")
        if self.which == "base" and flux == core.Q_TOTAL:
            raise InfluxDBError(message="down")
        return await super().query(flux, params)


@pytest.mark.parametrize("which", ["hosts", "breakdown"])
async def test_a_part_that_fails_is_logged(
    reader: FakeReader,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    which: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    serve_reads(monkeypatch, PartFails(which))
    dim = BreakdownDimension.MCP if which == "breakdown" else BreakdownDimension.REPO
    _, stale = await svc.snapshot(dim, span=HostSpan.H6)
    await svc.close()
    assert stale  # the view is marked stale...
    lines = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert lines, (
        f"...but the {which} part's InfluxDB failure left no log line at all (for hosts, "
        "readiness is 503 with nothing in the log saying why)"
    )


async def test_control_a_base_failure_is_logged(
    reader: FakeReader,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    await svc.snapshot(BreakdownDimension.REPO)  # a board
    serve_reads(monkeypatch, PartFails("base"))
    await svc.read_now()
    _, stale = await svc.snapshot(BreakdownDimension.REPO)
    await svc.close()
    assert stale
    assert any(r.levelno >= logging.WARNING for r in caplog.records)


async def test_a_host_part_failure_makes_ready_503_and_is_logged(
    reader: FakeReader,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    client: httpx.AsyncClient,
) -> None:
    caplog.set_level(logging.DEBUG)
    serve_reads(monkeypatch, PartFails("hosts"))
    r = await client.get("/health/ready")
    await svc.close()
    assert r.status_code == 503
    lines = [x.getMessage() for x in caplog.records if x.levelno >= logging.WARNING]
    assert lines, "readiness went 503 on the system bucket with no log line naming why"


# --- 3: a probe raises nothing, a defect or an InfluxDB failure alike ---------------------------


async def _probe_errors(monkeypatch: pytest.MonkeyPatch) -> list[BaseException]:
    monkeypatch.setattr(svc, "_readiness", core.SharedRead(core.READY_TTL_S))
    await _first_cycle_over()
    seen: list[BaseException] = []
    for _ in range(20):
        try:
            await svc.reachable()
        except Exception as e:
            seen.append(e)
    await svc.close()
    return seen


async def test_probes_on_a_defect_raise_nothing(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A defect with no board is the loop's to log; a probe only answers not ready."""
    serve_reads(monkeypatch, Failing(defect=True))
    assert await _probe_errors(monkeypatch) == []


async def test_control_probes_on_an_influx_failure_raise_nothing(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_reads(monkeypatch, Failing(defect=False))
    assert await _probe_errors(monkeypatch) == []


class _Client:
    """Records how the reader builds its client."""

    made: list[dict[str, object]] = []

    def __init__(self, **kwargs: object) -> None:
        _Client.made.append(kwargs)

    async def close(self) -> None:
        return None


async def test_the_pool_holds_a_whole_cycle_and_a_ping_on_a_one_cpu_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("os.cpu_count", lambda: 1)
    monkeypatch.setattr("multiprocessing.cpu_count", lambda: 1)
    monkeypatch.setattr(influx_client, "InfluxDBClientAsync", _Client)
    _Client.made.clear()
    reader = influx_client.InfluxReader()
    await reader.open()
    await reader.close()
    day = 3  # today's cache, tools and hooks reads
    cycle = 12 + len(BreakdownDimension) + 3 * len(HostSpan) + day
    pool = _Client.made[0].get("connection_pool_maxsize")
    assert isinstance(pool, int) and pool >= cycle + 1, (pool, cycle)
