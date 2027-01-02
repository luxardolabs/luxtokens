"""The Servers page under odd names, another site, an ended session and hostile text."""

import json
from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import CommaList, settings
from app.crud import host_crud
from app.services.core import usage_core_service as core
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client, store_down
from tests.markup import element, elements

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


# ── The search while the store does not answer ───────────────────────────────────────────────────


def _searched(page: str) -> tuple[str | None, dict[str, str | None]]:
    form = page.split('role="search"')[1].split("</form>")[0]
    kept = {
        e.attrs["name"]: e.attrs["value"]
        for e in elements(form, "input")
        if e.attrs.get("type") == "hidden"
    }
    return element(page, "input", id="server-q").attrs.get("value"), kept


async def test_control_the_search_box_says_what_the_page_is_cut_to(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _spend(reader, [])
    page = (await client.get("/servers", params={"q": "box10", "sort": "cpu"})).text
    assert _searched(page) == ("box10", {"sort": "cpu"})


async def test_the_search_box_keeps_the_search_while_the_store_is_down(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    """The panel's own refresh still asks for `q=box10`, and no later answer swaps the box."""
    reader.error = store_down()
    page = (await client.get("/servers", params={"q": "box10", "sort": "cpu"})).text
    assert "not answering yet" in page
    asks = element(page, "div", id="panel").attrs["hx-get"]
    assert asks == "/servers?sort=cpu&q=box10"
    assert _searched(page) == ("box10", {"sort": "cpu"})


async def test_a_search_gives_up_when_the_refresh_does(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    """An unanswered search holds the panel's refreshes: it ends after the same 20 s, or the page
    would say "live" and never refresh again."""
    _spend(reader, [])
    page = (await client.get("/servers")).text
    form = element(page, "form", role="search").attrs["hx-request"]
    assert form == element(page, "div", id="panel").attrs["hx-request"]
    assert json.loads(form) == {"timeout": 20000}


def _metric(
    host: str, measurement: str, field: str, value: float, ago: float
) -> dict[str, object]:
    return {
        "host": host,
        "_measurement": measurement,
        "_field": field,
        "_time": core.utc_now() - timedelta(minutes=ago),
        "_value": value,
    }


def _metrics(reader: FakeReader) -> None:
    cpu = [_metric(h, "cpu", "usage_user", 5.0, 0) for h in HOSTS]
    reader.answer(core.Q_HOST_CPU, cpu)
    reader.answer(
        core.Q_HOST_MEM, [_metric(h, "mem", "used_percent", 7.0, 0) for h in HOSTS]
    )
    reader.answer(core.Q_HOST_NOW, cpu)


# ── InfluxDB answering in part ───────────────────────────────────────────────────────────────────


async def test_control_influxdb_answers_everything(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _spend(reader, [("box10.example.net", 40.0)])
    _metrics(reader)
    page = (await client.get("/servers")).text
    assert ">5%<" in _row(page, "box10") and 'class="live ok"' in page


@pytest.mark.parametrize("part", ["Q_HOST_CPU", "Q_HOST_MEM", "Q_HOST_NOW"])
async def test_an_influxdb_answering_in_part_calls_no_server_off(
    client: httpx.AsyncClient, reader: FakeReader, part: str
) -> None:
    _spend(reader, [("box10.example.net", 40.0)])
    _metrics(reader)

    def refused(_: object) -> list[dict[str, object]]:
        raise TimeoutError

    reader.answer(getattr(core, part), refused)
    page = (await client.get("/servers")).text
    row = _row(page, "box10")
    assert ">off<" not in row and ">over" not in row and "0%" not in row
    assert "$40.00" in row and 'class="live stale"' in page
    assert (await client.get("/")).status_code == 200
