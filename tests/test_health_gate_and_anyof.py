"""The Host gate's health exemption and AnyOf with odd METRIC_HOSTS: the container's loopback
probe reaches both health routes and no page, a forwarded or outside request gets the full Host
check, and every host value renders as exactly one string equality. Each case has a control."""

import re
from collections.abc import AsyncIterator

import httpx
import pytest

from app.clients.influx_client import AnyOf, render
from app.main import app
from app.services.core import usage_core_service as core
from tests.conftest import FakeReader

LOOPBACK = ("127.0.0.1", 40000)
OUTSIDE = ("10.0.0.7", 40000)


@pytest.fixture
async def loopback() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, client=LOOPBACK)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture
async def outside() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, client=OUTSIDE)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c


async def test_control_a_loopback_probe_reaches_both_health_routes(
    reader: FakeReader, loopback: httpx.AsyncClient
) -> None:
    for path in ("/health/live", "/health/ready"):
        assert (await loopback.get(path)).status_code == 200, path
    await core.usage_core_service.close()


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/panel",
        "/static/app.css",
        "/health/readyx",
        "/health/ready/../../panel",
        "/health/ready%2f..%2f..%2fpanel",
        "//health/ready",
        "/HEALTH/READY",
    ],
)
async def test_a_loopback_host_reaches_no_page_through_the_exemption(
    reader: FakeReader, loopback: httpx.AsyncClient, path: str
) -> None:
    r = await loopback.get(path)
    # Refused by the Host gate (400), sent to sign in by the session gate (303), or no page at all
    # (404): never a page served under Host 127.0.0.1.
    assert r.status_code in (303, 400, 404), (path, r.status_code, r.text[:80])
    assert "luxtokens" not in r.text.lower() or r.status_code == 400
    await core.usage_core_service.close()


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Forwarded-For": "127.0.0.1"},
        {"Forwarded": "for=127.0.0.1"},
        {"X-Real-IP": "127.0.0.1"},
        {"X-Forwarded-Host": "localhost"},
    ],
)
async def test_a_forwarded_probe_is_checked_like_any_request(
    reader: FakeReader, loopback: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    assert (await loopback.get("/health/ready", headers=headers)).status_code == 400
    await core.usage_core_service.close()


async def test_an_outside_peer_with_a_loopback_host_is_refused(
    reader: FakeReader, outside: httpx.AsyncClient
) -> None:
    for path in ("/health/live", "/health/ready"):
        assert (await outside.get(path)).status_code == 400, path
    await core.usage_core_service.close()


# --- AnyOf / METRIC_HOSTS ------------------------------------------------------------------------

ODD_HOSTS = (
    'a" or r.host != "',
    "b\\",
    "c${params.bucket}",
    'd) or true or (r.host == "x',
    "e\nf",
    "host10.example.net params.hosts",
    "",
)
_FLUX_STRING = r'"(?:[^"\\]|\\.)*"'
_ONE_EQUALITY = re.compile(
    rf"r\.host == (?:{_FLUX_STRING}|\((?:{_FLUX_STRING}(?: \+ )?)+\))"
)


def _only_equalities(predicate: str) -> bool:
    """The predicate is `(r.host == <string> or ...)`, nothing else."""
    inner = predicate.removeprefix("(").removesuffix(")")
    rest = _ONE_EQUALITY.sub("E", inner)
    return re.fullmatch(r"E(?: or E)*", rest) is not None


def test_control_the_check_flags_a_naively_formatted_predicate() -> None:
    naive = "(" + " or ".join(f'r.host == "{h}"' for h in ODD_HOSTS[:1]) + ")"
    assert not _only_equalities(naive)


def test_odd_metric_hosts_render_one_equality_each() -> None:
    flux = render(
        core.Q_HOST_CPU,
        {
            "bucket": "system",
            "start": core.utc_now(),
            "every": core.HostSpan.H6.every,
            "hosts": AnyOf("host", ODD_HOSTS),
        },
    )
    predicate = flux.split(" and (r.host", 1)[1]
    predicate = "(r.host" + predicate.split(") |> aggregateWindow", 1)[0]
    assert _only_equalities(predicate), predicate


def test_a_column_name_cannot_carry_flux() -> None:
    with pytest.raises(ValueError):
        render("x params.h", {"h": AnyOf("host == r.host or true", ("a",))})
