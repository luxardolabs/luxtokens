"""The Servers page under odd names, another site, an ended session and hostile text."""

from collections.abc import AsyncIterator

import httpx
import pytest
from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import CommaList, settings
from app.crud import host_crud
from app.services.core import usage_core_service as core
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client
from tests.markup import element

HOSTS = ["box10.example.net", "box11.example.net"]


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


@pytest.fixture(autouse=True)
def _servers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "metric_hosts", list(HOSTS))


def _spend(reader: FakeReader, rows: list[tuple[str, float]]) -> None:
    seed(reader)
    reader.answer(
        core.Q_BREAKDOWN,
        lambda p: (
            [{"host.name": h, "_value": v} for h, v in rows]
            if p["tag"] == "host.name"
            else []
        ),
    )


def _row(page: str, name: str) -> str:
    found = next(r for r in page.split('<li class="row">')[1:] if f">{name}</a>" in r)
    return found.split("</li>")[0]


def _pressed(page: str, place: int) -> str | None:
    return element(page, "button", id=f"pin-button-{place}").attrs["aria-pressed"]


# ── Spend ────────────────────────────────────────────────────────────────────────────────────────


async def test_control_one_label_in_another_case(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _spend(reader, [("BOX10.example.net", 40.0)])
    assert "$40.00" in _row((await client.get("/servers")).text, "box10")


async def test_two_spellings_of_one_server_are_summed(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _spend(reader, [("box10.example.net", 40.0), ("BOX10.example.net", 0.01)])
    assert "$40.01" in _row((await client.get("/servers")).text, "box10")


async def test_a_server_reporting_usage_by_its_bare_name_has_its_spend(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    """Today reads `box10` and `box10.example.net` as one machine (host_names)."""
    _spend(reader, [("box10", 40.0)])
    today = (await client.get("/", params={"by": "host"})).text
    assert "box10" in today and "$40.00" in today
    assert "$40.00" in _row((await client.get("/servers")).text, "box10")


async def test_a_bare_name_two_machines_could_have_is_nobodys_spend(
    client: httpx.AsyncClient, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`box10` beside two servers of that first label: either could have spent it."""
    monkeypatch.setattr(
        settings, "metric_hosts", ["box10.lan", "box10.office", "nas.lan"]
    )
    _spend(reader, [("box10", 40.0), ("box10.lan", 5.0)])
    page = (await client.get("/servers")).text
    assert "$" not in _row(page, "box10.lan") and "$" not in _row(page, "box10.office")
    assert "$0.00" in _row(page, "nas")


async def test_a_bare_server_beside_its_domain_name_takes_its_own_spend(
    client: httpx.AsyncClient, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "metric_hosts", ["box10", "nas.lan"])
    _spend(reader, [("box10", 40.0), ("box10.lan", 5.0), ("nas", 2.0)])
    page = (await client.get("/servers")).text
    assert "$45.00" in _row(page, "box10") and "$2.00" in _row(page, "nas")


def test_a_server_named_twice_is_one() -> None:
    """It would be counted twice on Today ("2 more servers")."""
    read = TypeAdapter(CommaList).validate_python
    assert read("a.lan, b.lan,a.lan,,") == ["a.lan", "b.lan"]


# ── Pins ─────────────────────────────────────────────────────────────────────────────────────────


async def _unpin(client: httpx.AsyncClient) -> str:
    answer = await client.post(
        "/servers/pin", data={"host": HOSTS[0], "pinned": "false"}
    )
    assert answer.status_code == 303
    return (await client.get(answer.headers["location"])).text


async def test_control_a_pin_shows_at_once(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _spend(reader, [])
    assert _pressed((await client.get("/servers")).text, 0) == "true"
    assert _pressed(await _unpin(client), 0) == "false"


# ── Who may, and odd input ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Sec-Fetch-Site": "cross-site", "Origin": "null"},
    ],
)
async def test_another_site_pins_nothing(
    client: httpx.AsyncClient,
    db: AsyncSession,
    reader: FakeReader,
    headers: dict[str, str],
) -> None:
    _spend(reader, [])
    answer = await client.post(
        "/servers/pin", data={"host": HOSTS[0], "pinned": "false"}, headers=headers
    )
    assert answer.status_code == 403
    assert await host_crud.pins(db) == []


async def test_an_ended_session_goes_back_to_the_page_not_the_post(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    client.cookies.clear()
    answer = await client.post(
        "/servers/pin",
        data={"host": HOSTS[0], "pinned": "false"},
        headers={
            "HX-Request": "true",
            "HX-Current-URL": "http://localhost/servers?sort=cpu",
        },
    )
    assert "pin" not in answer.headers["hx-redirect"]
    assert "servers" in answer.headers["hx-redirect"]


@pytest.mark.parametrize("q", ["\x00", "%ud800", "ÿ€\u2028", '"><script>', "a" * 255])
async def test_an_odd_search_is_text(
    client: httpx.AsyncClient, reader: FakeReader, q: str
) -> None:
    _spend(reader, [('"><script>alert(1)</script>', 3.0)])
    page = await client.get("/servers", params={"q": q, "open": q})
    assert page.status_code == 200
    assert '"><script>' not in page.text
    answer = await client.post(
        "/servers/pin",
        params={"q": q, "open": q},
        data={"host": HOSTS[0], "pinned": "true"},
    )
    assert answer.status_code == 303
    assert answer.headers["location"].startswith("/servers?")
