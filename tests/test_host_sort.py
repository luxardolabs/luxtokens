"""The host charts' order: by name, or the busiest first by CPU or memory; and the hosts
section's controls split left and right."""

import re
from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import HostBand, HostSort
from app.schemas.usage_schema import BandSeries, HostMetrics, MetricPoint
from app.services.core import usage_core_service as core
from app.services.core.usage_order_core_service import sorted_hosts
from app.services.views.dashboard_view_service import SORT_LABELS
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader, signed_in_client
from tests.markup import element


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


def _host(name: str, cpu: float | None = None, mem: float | None = None) -> HostMetrics:
    def band(b: HostBand, v: float | None) -> list[BandSeries]:
        return (
            []
            if v is None
            else [BandSeries(band=b, points=[MetricPoint(at=NOW, value=v)])]
        )

    return HostMetrics(
        host=f"{name}.example.net",
        cpu=band(HostBand.USER, cpu),
        mem=band(HostBand.USED, mem),
    )


HOSTS = [
    _host("host30", cpu=10.0, mem=80.0),
    _host("host10", cpu=50.0, mem=20.0),
    _host("host9", cpu=50.0, mem=None),
    _host("host20"),  # sent nothing
    _host("host11", cpu=90.0, mem=40.0),
]


def _names(hosts: list[HostMetrics]) -> list[str]:
    return [h.host.split(".", 1)[0] for h in hosts]


def test_by_name_is_natural_order() -> None:
    assert _names(sorted_hosts(HOSTS, HostSort.NAME)) == [
        "host9",
        "host10",
        "host11",
        "host20",
        "host30",
    ]


def test_by_cpu_is_busiest_first_ties_by_name_and_silent_last() -> None:
    assert _names(sorted_hosts(HOSTS, HostSort.CPU)) == [
        "host11",
        "host9",
        "host10",
        "host30",
        "host20",
    ]


def test_by_mem_is_most_used_first_and_silent_last() -> None:
    # host9 sent CPU but no memory: it goes with the silent hosts, in name order.
    assert _names(sorted_hosts(HOSTS, HostSort.MEM)) == [
        "host30",
        "host11",
        "host10",
        "host9",
        "host20",
    ]


def test_cpu_ranks_on_all_bands_at_the_latest_time() -> None:
    earlier = NOW - timedelta(minutes=5)
    a = HostMetrics(
        host="a",
        cpu=[
            BandSeries(band=HostBand.USER, points=[MetricPoint(at=NOW, value=20.0)]),
            BandSeries(band=HostBand.IOWAIT, points=[MetricPoint(at=NOW, value=30.0)]),
        ],
    )
    b = HostMetrics(
        host="b",
        cpu=[
            BandSeries(
                band=HostBand.USER,
                points=[
                    MetricPoint(at=earlier, value=99.0),
                    MetricPoint(at=NOW, value=40.0),
                ],
            )
        ],
    )
    assert _names(sorted_hosts([b, a], HostSort.CPU)) == ["a", "b"]  # 50% beats 40% now


def _seed_hosts(reader: FakeReader) -> None:
    seed(reader)
    at = NOW - timedelta(minutes=5)

    def row(host: str, measurement: str, field: str, value: float) -> dict[str, object]:
        return {
            "host": f"{host}.example.net",
            "_measurement": measurement,
            "_field": field,
            "_time": at,
            "_value": value,
        }

    # The page reads at the real time, and these hosts are on: they sent this just now.
    at = core.utc_now()
    reader.answer(
        core.Q_HOST_CPU,
        [
            row("host10", "cpu", "usage_user", 10.0),
            row("host30", "cpu", "usage_user", 70.0),
            row("host21", "cpu", "usage_user", 40.0),
        ],
    )
    reader.answer(
        core.Q_HOST_MEM,
        [
            row("host10", "mem", "used_percent", 90.0),
            row("host30", "mem", "used_percent", 5.0),
        ],
    )
    reader.answer(
        core.Q_HOST_NOW,
        [row(host, "system", "n_cpus", 8.0) for host in ("host10", "host30", "host21")],
    )


def _chart_order(text: str) -> list[str]:
    return re.findall(r'<div class="host" data-host="([^"]+)">', text)


def _button_order(text: str) -> list[str]:
    return re.findall(r'data-host-toggle="([^"]+)"', text)


NAME_ORDER = ["host10", "host11", "host20", "host21", "host22", "host30"]


async def test_the_page_sorts_by_name_by_default(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _seed_hosts(reader)
    r = await client.get("/")
    assert _chart_order(r.text) == NAME_ORDER
    assert _button_order(r.text) == NAME_ORDER


@pytest.mark.parametrize(
    ("sort", "first"),
    [("cpu", ["host30", "host21", "host10"]), ("mem", ["host10", "host30"])],
)
async def test_sorting_by_use_reorders_the_charts_but_never_the_buttons(
    client: httpx.AsyncClient, reader: FakeReader, sort: str, first: list[str]
) -> None:
    _seed_hosts(reader)
    r = await client.get("/panel", params={"sort": sort, "span": "3h"})
    assert r.status_code == 200
    charts = _chart_order(r.text)
    assert charts[: len(first)] == first
    assert sorted(charts) == NAME_ORDER  # every host, the silent ones after, by name
    assert charts[len(first) :] == [n for n in NAME_ORDER if n not in first]
    assert _button_order(r.text) == NAME_ORDER
    # The refresh and every other button keep the sort.
    assert (
        f'hx-get="/panel?by=repo&amp;detail=cache&amp;span=3h&amp;sort={sort}" hx-trigger'
        in r.text
    )
    assert (
        f'hx-get="/panel?by=repo&amp;detail=cache&amp;span=1h&amp;sort={sort}"'
        in r.text
    )
    assert (
        f'hx-get="/panel?by=model&amp;detail=cache&amp;span=3h&amp;sort={sort}"'
        in r.text
    )
    # The sort in force is the one marked.
    chosen = element(r.text, "button", id=f"sort-{SORT_LABELS[HostSort(sort)]}")
    assert "on" in chosen.classes
    assert chosen.attrs["hx-get"] == (
        f"/panel?by=repo&detail=cache&span=3h&sort={sort}"
    )


async def test_an_unknown_sort_is_refused(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    r = await client.get("/panel", params={"sort": "disk"})
    assert r.status_code == 422


async def test_controls_and_legend_split_left_and_right(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    _seed_hosts(reader)
    text = (await client.get("/")).text
    controls = text[
        text.index('<div class="host-controls">') : text.index(
            'class="legend host-legend"'
        )
    ]
    start = controls[
        controls.index('class="host-controls-start"') : controls.index("host-toggles")
    ]
    # Left: the time frame, then the sort. Right: the host buttons.
    assert (
        "span=24h" in start and "sort=mem" in start and "data-host-toggle" not in start
    )
    assert start.index("span=24h") < start.index("sort=mem")
    assert "data-host-toggle" in controls[controls.index("host-toggles") :]
    legend = text[text.index('class="legend host-legend"') :].split("</p>", 1)[0]
    cpu_group, mem_group = re.findall(
        r'<span class="legend-group">(.*?</span>)</span>', legend
    )
    assert (
        "b-user" in cpu_group and "b-iowait" in cpu_group and "b-used" not in cpu_group
    )
    assert "b-used" in mem_group and "b-swap" in mem_group and "b-user" not in mem_group


def test_a_host_that_is_off_sorts_after_the_ones_that_are_on() -> None:
    """Its last figures were the highest; they are not its use now."""

    def host(name: str, percent: float, on: bool) -> HostMetrics:
        points = [MetricPoint(at=NOW, value=percent)]
        return HostMetrics(
            host=name,
            reporting=on,
            cpu=[BandSeries(band=HostBand.USER, points=points)],
            mem=[BandSeries(band=HostBand.USED, points=points)],
        )

    hosts = [host("a", 99.0, False), host("b", 5.0, True), host("c", 9.0, True)]
    for by in (HostSort.CPU, HostSort.MEM):
        assert _names(sorted_hosts(hosts, by)) == ["c", "b", "a"], by
    assert _names(sorted_hosts(hosts, HostSort.NAME)) == ["a", "b", "c"]
