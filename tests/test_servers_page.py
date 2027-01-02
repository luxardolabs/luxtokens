"""The Servers page, and the pins that choose which servers Today and the displays show."""

import re
from collections.abc import AsyncIterator, Callable
from datetime import timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.crud import host_crud
from app.models.enum_model import ServerSort
from app.services.core import usage_core_service as core
from app.services.core.host_pins_core_service import HostPinsCoreService
from app.services.views.servers_view_service import HEADS
from app.web.templates import templates
from tests.canned_rows import seed
from tests.conftest import (
    FakeReader,
    claimed_device_key,
    signed_in_client,
    store_down,
)
from tests.markup import element, elements, links

NAMES = ["box10", "box11", "box12", "box20", "box21", "box50"]
HOSTS = [f"{n}.example.net" for n in NAMES]


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


@pytest.fixture(autouse=True)
def _servers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "metric_hosts", list(HOSTS))


def _row(host: str, measurement: str, field: str, value: float, ago: float) -> dict:
    return {
        "host": host,
        "_measurement": measurement,
        "_field": field,
        "_time": core.utc_now() - timedelta(minutes=ago),
        "_value": value,
    }


def _answer(reader: FakeReader) -> None:
    """box10 idle and costly, box11 busy, box12 off for two hours; the rest sent nothing."""
    seed(reader)
    cpu = [
        _row(HOSTS[0], "cpu", "usage_user", 5.0, 0),
        _row(HOSTS[1], "cpu", "usage_user", 90.0, 0),
        _row(HOSTS[2], "cpu", "usage_user", 99.0, 120),
    ]
    reader.answer(core.Q_HOST_CPU, cpu)
    reader.answer(
        core.Q_HOST_MEM,
        [
            _row(HOSTS[0], "mem", "used_percent", 70.0, 0),
            _row(HOSTS[1], "mem", "used_percent", 20.0, 0),
        ],
    )
    reader.answer(core.Q_HOST_NOW, [*cpu, _row(HOSTS[0], "system", "n_cpus", 32.0, 0)])

    def spend(params) -> list[dict]:
        if params["tag"] != "host.name":
            return []
        return [
            {"host.name": HOSTS[0].upper(), "_value": 12.5},
            {"host.name": "laptop", "_value": 3.0},
        ]

    reader.answer(core.Q_BREAKDOWN, spend)


def _listed(page: str) -> list[str]:
    return re.findall(r'<a id="server-\d+"[^>]*>([^<]+)</a>', page)


def _cells(page: str, name: str) -> str:
    row = next(r for r in page.split('<li class="row">')[1:] if f">{name}</a>" in r)
    return row.split("</li>")[0]


def _on_today(page: str) -> list[str]:
    return re.findall(r'<div class="host" data-host="([^"]+)">', page)


async def _pin(client: httpx.AsyncClient, host: str, pinned: bool) -> httpx.Response:
    return await client.post(
        "/servers/pin", data={"host": host, "pinned": str(pinned).lower()}
    )


# ── The list ─────────────────────────────────────────────────────────────────────────────────────


async def test_every_server_is_listed_with_its_figures(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _answer(reader)
    page = (await client.get("/servers")).text
    assert _listed(page) == NAMES
    busy, off, silent = (_cells(page, n) for n in ("box11", "box12", "box50"))
    assert ">90%<" in busy and ">20%<" in busy and ">now<" in busy
    assert "$12.50" in _cells(page, "box10")  # the same machine, whatever its case
    assert ">$0.00<" in busy
    assert off.count(">off<") == 2 and ">2h ago<" in off and "99%" not in off
    assert ">over 6h<" in silent
    assert "<polyline" in busy and "<polyline" not in silent
    assert "laptop" not in _listed(page)


@pytest.mark.parametrize(
    ("sort", "first"),
    [
        ("cpu", ["box11", "box10"]),
        ("mem", ["box10", "box11"]),
        ("spend", ["box10", "box11"]),
        ("seen", ["box10", "box11", "box12"]),
    ],
)
async def test_a_column_sorts_the_list(
    client: httpx.AsyncClient, reader: FakeReader, sort: str, first: list[str]
) -> None:
    _answer(reader)
    page = (await client.get("/servers", params={"sort": sort})).text
    listed = _listed(page)
    assert listed[: len(first)] == first
    assert sorted(listed) == NAMES
    head = element(page, "a", id=f"sort-by-{HEADS[ServerSort(sort)]}")
    assert head.attrs["href"] == f"/servers?sort={sort}"
    assert head.attrs["aria-current"] == "true"


async def test_a_search_keeps_the_other_choices(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _answer(reader)
    asked = {"q": " BOX1 ", "sort": "cpu", "span": "1h"}
    page = (await client.get("/servers", params=asked)).text
    assert _listed(page) == ["box11", "box10", "box12"]
    hidden = {
        e.attrs["name"]: e.attrs["value"]
        for e in elements(page, "input")
        if e.attrs.get("type") == "hidden" and e.attrs["name"] in asked
    }
    assert hidden == {"sort": "cpu", "span": "1h"}
    assert element(page, "input", name="q").attrs["value"] == "BOX1"
    nothing = (await client.get("/servers", params={"q": "zzz"})).text
    assert "no server&#39;s name holds that" in nothing


async def test_a_name_opens_its_full_charts_and_closes_them(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _answer(reader)
    page = (await client.get("/servers", params={"open": HOSTS[0]})).text
    assert _on_today(page) == ["box10"]
    assert "processor 5% " in page and "of 32 cores" in page
    name = element(page, "a", id="server-0")
    assert name.attrs["aria-expanded"] == "true" and name.attrs["href"] == "/servers"
    other = element(page, "a", id="server-1")
    assert other.attrs["href"] == f"/servers?open={HOSTS[1]}"
    # The refresh keeps them open.
    assert element(page, "div", id="panel").attrs["hx-get"] == (
        f"/servers?open={HOSTS[0]}"
    )


async def test_an_influxdb_that_does_not_answer_still_lists_the_servers(
    client: httpx.AsyncClient,
    reader: FakeReader,
) -> None:
    _answer(reader)

    def refused(_: object) -> list:
        raise ConnectionError

    for query in (core.Q_HOST_CPU, core.Q_HOST_MEM, core.Q_HOST_NOW):
        reader.answer(query, refused)
    page = (await client.get("/servers")).text
    assert _listed(page) == NAMES
    row = _cells(page, "box10")
    assert ">off<" not in row and ">over" not in row
    assert "$12.50" in row and 'class="live stale"' in page


async def test_a_spend_that_was_not_read_is_unknown(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _answer(reader)

    def refused(_: object) -> list:
        raise store_down()

    reader.answer(core.Q_BREAKDOWN, refused)
    page = (await client.get("/servers")).text
    assert "$0.00" not in _cells(page, "box10")


async def test_there_is_no_servers_page_without_servers(
    client: httpx.AsyncClient, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(reader)
    assert "Servers" in {a.label for a in links((await client.get("/")).text, "Pages")}
    monkeypatch.setattr(settings, "metric_hosts", [])
    assert "Servers" not in {
        a.label for a in links((await client.get("/")).text, "Pages")
    }
    assert (await client.get("/servers")).status_code == 404
    assert (await _pin(client, HOSTS[0], True)).status_code == 404


# ── The pins ─────────────────────────────────────────────────────────────────────────────────────


async def test_a_pin_chooses_what_today_and_a_display_show(
    client: httpx.AsyncClient, db: AsyncSession, reader: FakeReader
) -> None:
    _answer(reader)
    assert _on_today((await client.get("/")).text) == NAMES
    key = {"Authorization": f"Bearer {await claimed_device_key(client, db)}"}
    for host in HOSTS[1:]:
        assert (await _pin(client, host, False)).status_code == 303
    page = (await client.get("/")).text
    assert _on_today(page) == ["box10"]
    assert ">5 more servers</a>" in page
    served = (await client.get("/api/v1/usage/hosts", headers=key)).json()["data"]
    assert [h["host"] for h in served["hosts"]] == HOSTS[:1]
    servers = (await client.get("/servers")).text
    assert "1 of 6 pinned to Today" in servers and _listed(servers) == NAMES
    assert element(servers, "button", id="pin-button-0").attrs["aria-pressed"] == "true"
    await _pin(client, HOSTS[4], True)
    assert _on_today((await client.get("/")).text) == ["box10", "box21"]


async def test_the_spend_counts_every_server(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _answer(reader)
    for host in HOSTS:
        await _pin(client, host, False)
    page = (await client.get("/")).text
    assert "No server is pinned to Today." in page and _on_today(page) == []
    assert '<span class="stat-value">$12.50</span>' in page


async def test_a_server_added_later_starts_unpinned(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = HostPinsCoreService(db)
    await service.keep_known()
    assert await HostPinsCoreService.pinned() == set(HOSTS)
    monkeypatch.setattr(settings, "metric_hosts", [*HOSTS, "new.example.net"])
    await service.keep_known()  # the next start
    assert await HostPinsCoreService.pinned() == set(HOSTS)


async def test_no_pin_left_stays_no_pin_over_a_restart(db: AsyncSession) -> None:
    service = HostPinsCoreService(db)
    for host in HOSTS:
        await service.set_pinned(host, False)
    await service.keep_known()
    assert await HostPinsCoreService.pinned() == set()


async def test_the_last_pins_stand_while_the_store_is_down(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await HostPinsCoreService(db).set_pinned(HOSTS[0], False)
    assert await HostPinsCoreService.pinned() == set(HOSTS[1:])

    async def down(_: AsyncSession) -> list:
        raise store_down()

    monkeypatch.setattr(host_crud, "pins", down)
    assert await HostPinsCoreService.pinned() == set(HOSTS[1:])
    HostPinsCoreService.forget()
    assert await HostPinsCoreService.pinned() == set(HOSTS)


@pytest.mark.parametrize(
    ("data", "status"),
    [
        ({"host": "stranger.example.net", "pinned": "true"}, 404),
        ({"host": HOSTS[0], "pinned": "perhaps"}, 422),
        ({"pinned": "true"}, 422),
    ],
)
async def test_a_pin_of_nothing_known_is_refused(
    client: httpx.AsyncClient,
    db: AsyncSession,
    reader: FakeReader,
    data: dict[str, str],
    status: int,
) -> None:
    _answer(reader)
    assert (await client.post("/servers/pin", data=data)).status_code == status
    assert await host_crud.pins(db) == []


async def test_a_pin_goes_back_to_the_view_it_was_pressed_in(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _answer(reader)
    page = (await client.get("/servers", params={"sort": "cpu", "q": "box1"})).text
    form = element(page, "form", id="pin-1")
    answer = await client.post(
        form.attrs["action"], data={"host": HOSTS[1], "pinned": "false"}
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == "/servers?sort=cpu&q=box1"


async def test_a_stranger_pins_nothing(
    client: httpx.AsyncClient, db: AsyncSession, reader: FakeReader
) -> None:
    client.cookies.clear()
    answer = await _pin(client, HOSTS[0], False)
    assert answer.status_code in (302, 303, 401)
    assert "/servers" not in answer.headers.get("location", "").split("?")[0]
    assert await host_crud.pins(db) == []


# ── Today's rows ─────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("count", [4, 5])
async def test_five_pinned_servers_stand_two_to_a_row(
    client: httpx.AsyncClient,
    reader: FakeReader,
    monkeypatch: pytest.MonkeyPatch,
    count: int,
) -> None:
    _answer(reader)
    monkeypatch.setattr(settings, "metric_hosts", HOSTS[:count])
    page = (await client.get("/")).text
    compact = count >= 5
    assert ('class="hosts two-across"' in page) is compact
    assert ("processor 5% <" in page) is not compact
    assert ('title="box10 processor 5% of 32 cores"' in page) is compact


def test_a_hostile_server_name_stays_text() -> None:
    evil = '"><img src=x onerror=alert(1)>'
    chart = {
        "host_short": evil,
        "cpu_label": "1%",
        "cpu_size": "",
        "mem_label": "1%",
        "mem_size": "",
        "cpu_bands": [],
        "mem_bands": [],
        "swap_lines": [],
        "swap_label": "",
        "width": 240,
        "height": 30,
    }
    render: Callable[..., str] = templates.env.from_string(
        '{% from "macros/ui.html" import server_charts %}'
        "{{ server_charts(h, '6h', compact) }}"
    ).render
    for compact in (False, True):
        assert not elements(render(h=chart, compact=compact), "img")
