"""What a dirty row, a failing query, a forged Host or a hostile `by` does to the page.

The real InfluxDB answers Q_CACHE with HTTP 400 (influxdb_client raises ApiException, an
InfluxDBError) when any row in today's window has attributes `json.parse` or `int(v:)` cannot
take: not JSON, a top-level array, `"input_tokens": "12.5"`, `"model": {...}` (probed against
the production InfluxDB with array.from rows). Only the cache section may suffer for it.
"""

from collections.abc import AsyncIterator, Mapping

import httpx
import pytest
from influxdb_client.client.exceptions import InfluxDBError
from influxdb_client.client.flux_csv_parser import (
    FluxCsvParserException,
    FluxQueryException,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import (
    InfluxAnswerError,
    InfluxReader,
    Row,
    flux_literal,
    render,
)
from app.services.core import usage_core_service as core
from tests.canned_rows import seed
from tests.conftest import NOW, PROBE_FLUX, FakeReader, signed_in_client, use_reader

# The real server's message for one non-JSON attributes row.
_FLUX_400 = (
    "runtime error @4:5-4:199: map: failed to evaluate map function: "
    "invalid character 'o' in literal null (expecting 'u')"
)
_UNAVAILABLE = "cache figures unavailable"


class CacheFailsReader(FakeReader):
    """Answers every query as FakeReader does, except Q_CACHE, which fails as the production InfluxDB does
    (or raises `cache_error` when a test sets one)."""

    def __init__(self, fail_cache: bool) -> None:
        super().__init__()
        self.fail_cache = fail_cache
        self.cache_error: Exception | None = None

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        if flux == core.Q_CACHE:
            if self.cache_error is not None:
                raise self.cache_error
            if self.fail_cache:
                raise InfluxDBError(message=_FLUX_400)
        return await super().query(flux, params)


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


def _install(monkeypatch: pytest.MonkeyPatch, fail_cache: bool) -> CacheFailsReader:
    fake = CacheFailsReader(fail_cache)
    use_reader(monkeypatch, fake)
    seed(fake)
    return fake


async def test_control_spend_renders_when_the_cache_query_answers(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, fail_cache=False)
    r = await client.get("/panel", params={"by": "skill"})
    assert r.status_code == 200
    assert "$12.50" in r.text and _UNAVAILABLE not in r.text


async def test_one_dirty_attributes_row_still_shows_spend(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bad row breaks only the cache figures, never the spend, sessions and ticker."""
    _install(monkeypatch, fail_cache=True)
    r = await client.get("/panel", params={"by": "skill"})
    assert r.status_code == 200
    assert "$12.50" in r.text  # today's spend
    assert _UNAVAILABLE in r.text


async def test_one_dirty_attributes_row_does_not_freeze_a_live_page(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a good snapshot already shown, the next refresh after a bad row lands stays live."""
    fake = _install(monkeypatch, fail_cache=False)
    first = await client.get("/panel", params={"by": "repo"})
    assert 'live-word">live<' in first.text
    fake.fail_cache = True
    later = await client.get("/panel", params={"by": "repo"})
    assert (
        'live-word">live<' in later.text
    )  # not 'live-word">stale<' until Chicago midnight


async def test_an_in_band_flux_error_shows_the_last_snapshot_not_a_500(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error the server reports inside a 200 answer raises FluxQueryException, which is
    not an InfluxDBError."""
    fake = _install(monkeypatch, fail_cache=False)
    assert (
        'live-word">live<' in (await client.get("/panel", params={"by": "repo"})).text
    )
    fake.error = FluxQueryException(message="panic", reference=0)
    await core.usage_core_service.read_now()  # the loop's next cycle sees it
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200 and 'live-word">stale<' in r.text


class _Raising:
    """An influxdb_client stand-in whose query raises what the real parser raises against a stub
    InfluxDB: a 200 body that is not annotated CSV, and a cell it cannot convert."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def query_api(self) -> _Raising:
        return self

    async def query(self, query: str, org: str | None = None) -> list[object]:
        raise self.error


@pytest.mark.parametrize(
    "error",
    [
        FluxCsvParserException(
            "Unable to parse CSV response. FluxTable definition was not found."
        ),
        ValueError("Invalid isoformat string: 'notatime'"),
    ],
    ids=["not-csv", "bad-cell"],
)
async def test_the_reader_turns_an_unreadable_answer_into_one_error(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    reader = InfluxReader()
    monkeypatch.setattr(reader, "_client", _Raising(error))
    with pytest.raises(InfluxAnswerError):
        await reader.query(PROBE_FLUX, {"bucket": "system", "start": NOW})


async def test_the_reader_does_not_hide_a_bad_parameter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A control character in a parameter is the app's bug, not an unreadable answer."""
    reader = InfluxReader()
    monkeypatch.setattr(reader, "_client", _Raising(ValueError("never reached")))
    with pytest.raises(ValueError, match="control character"):
        await reader.query(PROBE_FLUX, {"bucket": "a\x00", "start": NOW})


async def test_an_unreadable_cache_answer_blanks_only_the_cache(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _install(monkeypatch, fail_cache=False)
    fake.cache_error = InfluxAnswerError("FluxCsvParserException")
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    assert "$12.50" in r.text and _UNAVAILABLE in r.text


async def test_an_unreadable_answer_shows_the_last_snapshot_not_a_500(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _install(monkeypatch, fail_cache=False)
    assert (
        'live-word">live<' in (await client.get("/panel", params={"by": "repo"})).text
    )
    fake.error = InfluxAnswerError("ValueError")
    await core.usage_core_service.read_now()  # the loop's next cycle sees it
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200 and 'live-word">stale<' in r.text


async def test_a_stale_page_whose_snapshot_had_no_cache_figures_renders(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _install(monkeypatch, fail_cache=True)
    first = await client.get("/panel", params={"by": "repo"})
    assert 'live-word">live<' in first.text and _UNAVAILABLE in first.text
    fake.error = InfluxDBError(message="503")
    await core.usage_core_service.read_now()  # the loop's next cycle sees it
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    assert (
        'live-word">stale<' in r.text and _UNAVAILABLE in r.text and "$12.50" in r.text
    )


def _lexes_on_influxdb(source: str) -> bool:
    """The production InfluxDB's Flux lexer's string rules as probed: inside a string, `\\$`
    must be `\\${`, and a bare `$` must not stand right before a backslash."""
    in_str = False
    i = 0
    while i < len(source):
        ch = source[i]
        if not in_str:
            in_str = ch == '"'
        elif ch == "\\":
            if source[i + 1] == "$" and source[i + 2 : i + 3] != "{":
                return False
            i += 1
        elif ch == "$" and source[i + 1] == "\\":
            return False
        elif ch == '"':
            in_str = False
        i += 1
    return True


@pytest.mark.parametrize(
    "value",
    [
        "claude",
        "host10.example.net",
        "a${b}",
        "\\${x}",
        "$",
        "a$b",
        "$$",
        "$\\{x}",
        '$"',
    ],
)
def test_every_string_literal_lexes_as_influxdb_does(value: str) -> None:
    assert _lexes_on_influxdb(render("x = params.v", {"v": value})), flux_literal(value)


@pytest.mark.parametrize(
    ("host", "status"),
    [
        ("localhost", 200),
        ("LOCALHOST", 200),
        ("localhost.", 200),
        ("localhost:8000", 200),
        ("evil.example", 400),
        ("localhost.evil.example", 400),
        ("evil-localhost", 400),
        ("localhost:@evil.example", 400),
        ("localhost..", 400),
        ("localhost:99999", 400),
        ("[::1]", 400),
        ("[::1]:8000", 400),
        ("127.0.0.1", 400),
        ("", 400),
    ],
)
async def test_the_page_answers_only_a_listed_host(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    status: int,
) -> None:
    _install(monkeypatch, fail_cache=False)
    r = await client.get("/", headers={"Host": host})
    assert r.status_code == status


async def test_a_forwarded_host_never_reaches_the_page(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, fail_cache=False)
    r = await client.get(
        "/",
        params={"by": "mcp"},
        headers={"X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"},
    )
    assert r.status_code == 200
    assert "evil.example" not in r.text and "http://" not in r.text


@pytest.mark.parametrize("path", ["/health/live", "/health/ready"])
async def test_the_container_s_own_probe_is_answered_on_both_health_routes(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """scripts/healthcheck.py sends `Host: 127.0.0.1:8000`; the image's HEALTHCHECK asks
    /health/ready with it, so the Host gate must let both health routes answer it."""
    _install(monkeypatch, fail_cache=False)
    r = await client.get(path, headers={"Host": "127.0.0.1:8000"})
    assert r.status_code == 200, r.text


async def test_control_the_probe_s_host_still_gets_no_page(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, fail_cache=False)
    for path in ("/", "/panel"):
        r = await client.get(path, headers={"Host": "127.0.0.1:8000"})
        assert r.status_code == 400


async def test_an_unknown_breakdown_is_refused_without_reaching_influx(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _install(monkeypatch, fail_cache=False)
    r = await client.get("/panel", params={"by": 'skill") |> drop(columns: ["x'})
    assert r.status_code == 422 and fake.sent == []
