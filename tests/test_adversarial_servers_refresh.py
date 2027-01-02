"""The Servers page over a refresh: a search while the store is down, the order of servers that all
report now, a start beside a pin, a store that hangs, a
display with no server pinned, and where the keyboard stands."""

import asyncio
import time
from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.crud import host_crud
from app.services.core import host_pins_core_service as pins_core
from app.services.core import kept_read_core_service
from app.services.core import usage_core_service as core
from app.services.core.host_pins_core_service import HostPinsCoreService
from app.services.core.usage_store_core_service import UsageStoreCoreService
from tests.canned_rows import seed
from tests.conftest import (
    FakeReader,
    claimed_device_key,
    signed_in_client,
    store_down,
)
from tests.markup import element, elements

NAMES = ["box10", "box11", "box12", "box20", "box21", "box50"]
HOSTS = [f"{n}.example.net" for n in NAMES]


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


@pytest.fixture(autouse=True)
def _servers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "metric_hosts", list(HOSTS))


def _metric(
    host: str, measurement: str, field: str, value: float, ago_s: float
) -> dict[str, object]:
    return {
        "host": host,
        "_measurement": measurement,
        "_field": field,
        "_time": core.utc_now() - timedelta(seconds=ago_s),
        "_value": value,
    }


def _report(
    reader: FakeReader, ago_s: list[float], spend: list[tuple[str, float]]
) -> None:
    """Every server on, each one's newest figure `ago_s` seconds old."""
    seed(reader)
    cpu = [
        _metric(h, "cpu", "usage_user", 5.0, s)
        for h, s in zip(HOSTS, ago_s, strict=True)
    ]
    reader.answer(core.Q_HOST_CPU, cpu)
    reader.answer(
        core.Q_HOST_MEM, [_metric(h, "mem", "used_percent", 7.0, 0) for h in HOSTS]
    )
    reader.answer(core.Q_HOST_NOW, cpu)
    reader.answer(
        core.Q_BREAKDOWN,
        lambda p: (
            [{"host.name": h, "_value": v} for h, v in spend]
            if p["tag"] == "host.name"
            else []
        ),
    )


def _listed(page: str) -> list[str]:
    return [
        e.text.strip()
        for e in elements(page, "a")
        if (e.attrs.get("id") or "").startswith("server-")
    ]


def _searched(page: str) -> tuple[str | None, dict[str, str | None]]:
    form = page.split('role="search"')[1].split("</form>")[0]
    kept = {
        e.attrs["name"]: e.attrs["value"]
        for e in elements(form, "input")
        if e.attrs.get("type") == "hidden"
    }
    return element(page, "input", id="server-q").attrs.get("value"), kept


# ── The search ───────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("down", [False, True])
async def test_the_search_form_and_the_refresh_ask_for_the_same_view(
    client: httpx.AsyncClient, reader: FakeReader, down: bool
) -> None:
    _report(reader, [0.0] * 6, [])
    if down:
        reader.error = store_down()
    asked = {"q": " Box1&<i>", "sort": "seen", "span": "1h", "open": HOSTS[2]}
    page = (await client.get("/servers", params=asked)).text
    assert ("not answering yet" in page) is down
    box, kept = _searched(page)
    assert (box, kept) == (
        "Box1&<i>",
        {"sort": "seen", "span": "1h", "open": HOSTS[2]},
    )
    asks = httpx.URL(element(page, "div", id="panel").attrs["hx-get"] or "")
    assert dict(asks.params) == {**kept, "q": box}


# ── Servers that all report now ──────────────────────────────────────────────────────────────────


async def test_control_servers_heard_from_at_one_instant_stand_by_name(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _report(reader, [5.0] * 6, [])
    page = (await client.get("/servers", params={"sort": "name"})).text
    assert _listed(page) == NAMES


async def test_servers_that_all_say_now_keep_their_places_over_a_refresh(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    """Each agent sends every 10 s at its own moment, so which one was last changes at every read."""
    orders = []
    for ago_s in ([1, 9, 3, 7, 5, 2], [8, 2, 9, 1, 4, 6]):
        _report(reader, [float(s) for s in ago_s], [])
        await core.usage_core_service.read_now()
        page = (await client.get("/servers", params={"sort": "seen"})).text
        assert page.count(">now<") == 6
        orders.append(_listed(page))
    assert orders[0] == orders[1]


# ── A start beside a pin ─────────────────────────────────────────────────────────────────────────


async def test_a_start_that_looked_before_a_pin_was_stored_takes_no_pin_back(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = HostPinsCoreService(db)
    await service.set_pinned(HOSTS[0], False)

    async def none_yet(_: AsyncSession) -> bool:
        return False

    monkeypatch.setattr(host_crud, "has_any", none_yet)
    await service.keep_known()
    assert await HostPinsCoreService.pinned() == set(HOSTS[1:])


# ── A store that hangs ───────────────────────────────────────────────────────────────────────────


async def test_pages_answer_while_the_pins_read_hangs(
    client: httpx.AsyncClient,
    db: AsyncSession,
    reader: FakeReader,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _report(reader, [0.0] * 6, [])
    key = {"Authorization": f"Bearer {await claimed_device_key(client, db)}"}
    await client.post("/servers/pin", data={"host": HOSTS[0], "pinned": "false"})
    assert "5 of 6 pinned" in (await client.get("/servers")).text

    async def hangs(_: AsyncSession) -> list[dict[str, object]]:
        await asyncio.sleep(3600)
        return []

    monkeypatch.setattr(host_crud, "pins", hangs)
    # As the app runs: the pins on a gate of their own, and a caller waits 2 s at most.
    monkeypatch.setattr(pins_core, "pins_store", UsageStoreCoreService())
    monkeypatch.setattr(kept_read_core_service, "KEPT_WAIT_S", 2.0)
    try:
        for path in ("/servers", "/", "/api/v1/usage/hosts"):
            begun = time.monotonic()
            answer = await client.get(path, headers=key if "api" in path else {})
            assert answer.status_code == 200
            assert time.monotonic() - begun < 4
            assert "box11" in answer.text
            if path == "/servers":
                assert "5 of 6 pinned" in answer.text
    finally:
        await HostPinsCoreService.stop_reads()


# ── No server pinned ─────────────────────────────────────────────────────────────────────────────


async def test_a_display_with_no_server_pinned_is_answered(
    client: httpx.AsyncClient, db: AsyncSession, reader: FakeReader
) -> None:
    _report(reader, [0.0] * 6, [])
    key = {"Authorization": f"Bearer {await claimed_device_key(client, db)}"}
    for host in HOSTS:
        await client.post("/servers/pin", data={"host": host, "pinned": "false"})
    for span in ("1h", "6h", "24h"):
        for sort in ("name", "cpu", "mem"):
            answer = await client.get(
                "/api/v1/usage/hosts", params={"span": span, "sort": sort}, headers=key
            )
            assert answer.status_code == 200
            data = answer.json()["data"]
            assert data["hosts"] == [] and data["stale"] is False and data["read_at"]
    page = (await client.get("/")).text
    assert "No server is pinned to Today." in page
    assert 'data-section="hosts"' in page


# ── Spend ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("servers", "usage", "shown"),
    [
        (["pi.lan"], [("PI", 2.0), ("pi.LAN", 3.0)], ["$5.00"]),
        (["pi"], [("pi.lan", 2.0), ("Pi", 3.0)], ["$5.00"]),
        (["pi", "pi.lan"], [("pi.lan", 2.0), ("pi", 3.0)], ["$3.00", "$2.00"]),
        (["pi.lan", "pi.office"], [("pi", 2.0)], ["–", "–"]),
        (["10.0.0.5"], [("10", 2.0), ("10.0.0.6", 3.0)], ["$0.00"]),
        (["pi.lan"], [("pi.lan", 2.0), ("other", 3.0), ("", 4.0)], ["$2.00"]),
    ],
)
async def test_a_servers_spend_is_its_own(
    client: httpx.AsyncClient,
    reader: FakeReader,
    monkeypatch: pytest.MonkeyPatch,
    servers: list[str],
    usage: list[tuple[str, float]],
    shown: list[str],
) -> None:
    _report(reader, [0.0] * 6, usage)
    monkeypatch.setattr(settings, "metric_hosts", servers)
    await core.usage_core_service.read_now()
    page = (await client.get("/servers")).text
    rows = page.split('<li class="row">')[1:]
    figures = [
        [e.text.strip() for e in elements(r.split("</li>")[0], "span")] for r in rows
    ]
    assert [f[2] for f in figures] == shown


# ── The keyboard's place ─────────────────────────────────────────────────────────────────────────


def _unnamed(page: str, holds: str) -> list[str]:
    """The links and buttons of #panel whose address or id holds `holds` and that have no id: htmx
    gives the focus back after a swap by id alone."""
    return [
        e.text.strip()
        for tag in ("a", "button")
        for e in elements(page, tag)
        if any(i.attrs.get("id") == "panel" for i in e.inside)
        and holds in e.attrs.get("href", "") + e.attrs.get("id", "")
        and not e.attrs.get("id")
    ]


async def test_control_a_name_and_a_pin_keep_the_focus_over_a_refresh(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _report(reader, [0.0] * 6, [])
    page = (await client.get("/servers")).text
    assert _unnamed(page, "open=") == [] and _unnamed(page, "pin-button") == []


@pytest.mark.parametrize(
    ("path", "holds"), [("/servers", "sort="), ("/servers", "span="), ("/", "/servers")]
)
async def test_a_sort_a_time_frame_and_todays_link_keep_the_focus_over_a_refresh(
    client: httpx.AsyncClient, reader: FakeReader, path: str, holds: str
) -> None:
    """Every 30 s the panel is replaced, and a control without an id drops the keyboard to the top
    of the page."""
    _report(reader, [0.0] * 6, [])
    assert _unnamed((await client.get(path)).text, holds) == []
