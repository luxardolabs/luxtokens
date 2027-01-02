"""The host charts' time frame: 1, 3, 6, 12 or 24 hours, chosen with buttons in the hosts section."""

from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import flux_literal
from app.core.config import settings
from app.models.enum_model import BreakdownDimension, HostSpan
from app.schemas.usage_schema import HostMetrics, MetricPoint
from app.services.core import usage_core_service as core
from app.services.views.dashboard_view_service import HOST_WIDTH, host_panel
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader, signed_in_client
from tests.markup import element


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


def test_each_span_has_about_72_points() -> None:
    every = {s: s.every for s in HostSpan}
    assert every == {
        HostSpan.H1: timedelta(minutes=1),
        HostSpan.H3: timedelta(minutes=2),
        HostSpan.H6: timedelta(
            minutes=5
        ),  # the 6 h chart's bucket before spans existed
        HostSpan.H12: timedelta(minutes=10),
        HostSpan.H24: timedelta(minutes=20),
    }
    assert [s.span for s in HostSpan] == [timedelta(hours=h) for h in (1, 3, 6, 12, 24)]


@pytest.mark.parametrize("span", list(HostSpan))
async def test_the_host_series_read_the_chosen_span(
    reader: FakeReader, span: HostSpan
) -> None:
    seed(reader)
    snap, _ = await core.usage_core_service.snapshot(
        BreakdownDimension.REPO, now=NOW, span=span
    )
    assert snap.host_span == span
    series = [
        f
        for f in reader.sent
        if f.startswith('from(bucket: "system")') and "aggregateWindow" in f
    ]
    assert len(series) == 2  # cpu, mem
    start = flux_literal(NOW - span.span)
    every = flux_literal(span.every)
    assert all(f"range(start: {start})" in f for f in series)
    assert all(f"aggregateWindow(every: {every}, fn: mean" in f for f in series)
    # The spend chart keeps its own 6 h (from the test-data floor), whatever the host span.
    spark_start = max(NOW - core.SPARK_SPAN, core.DATA_FLOOR)
    spark = reader.params_of(core.Q_SPARK)
    assert spark and all(p["start"] == spark_start for p in spark)


def test_a_point_is_placed_across_the_chosen_span() -> None:
    """Half the span back lands mid-chart, for any span; the default stays 6 h."""
    for span in HostSpan:
        metrics = HostMetrics(
            host="host10.example.net",
            swap=[MetricPoint(at=NOW - span.span / 2, value=50.0)],
        )
        x = float(host_panel(metrics, NOW, span).swap_lines[0].split(",")[0])
        assert x == HOST_WIDTH / 2


async def test_the_span_buttons_choose_the_host_span_and_the_refresh_keeps_it(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    r = await client.get("/panel", params={"span": "1h", "detail": "tools"})
    assert r.status_code == 200
    assert "processor · memory, last 1h" in r.text
    assert (
        'hx-get="/panel?by=repo&amp;detail=tools&amp;span=1h&amp;sort=name"' in r.text
    )  # the refresh
    for s in HostSpan:
        button = element(r.text, "button", id=f"span-{s.value}")
        assert button.attrs["hx-get"] == (
            f"/panel?by=repo&detail=tools&span={s.value}&sort=name"
        )
        assert ("on" in button.classes) is (s == HostSpan.H1)
    # The breakdown and detail buttons keep the span.
    assert (
        'hx-get="/panel?by=model&amp;detail=tools&amp;span=1h&amp;sort=name"' in r.text
    )
    assert (
        'hx-get="/panel?by=repo&amp;detail=cache&amp;span=1h&amp;sort=name"' in r.text
    )


async def test_the_page_defaults_to_6h(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    r = await client.get("/")
    assert r.status_code == 200
    assert "processor · memory, last 6h" in r.text
    button = element(r.text, "button", id="span-6h")
    assert "on" in button.classes
    assert button.attrs["hx-get"] == "/panel?by=repo&detail=cache&span=6h&sort=name"


async def test_an_unknown_span_is_refused(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    r = await client.get("/panel", params={"span": "48h"})
    assert r.status_code == 422


async def test_the_page_draws_each_band_in_its_color_with_one_legend(
    client: httpx.AsyncClient, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(reader)
    host = "host10.example.net"
    monkeypatch.setattr(settings, "metric_hosts", [host])

    # The page reads at the real time, and the host is on.
    at = core.utc_now() - timedelta(minutes=5)

    def row(measurement: str, field: str, value: float) -> dict[str, object]:
        return {
            "host": host,
            "_measurement": measurement,
            "_field": field,
            "_time": at,
            "_value": value,
        }

    reader.answer(
        core.Q_HOST_CPU,
        [
            row("cpu", "usage_user", 20.0),
            row("cpu", "usage_system", 5.0),
            row("cpu", "usage_iowait", 1.0),
        ],
    )
    reader.answer(
        core.Q_HOST_MEM,
        [
            row("mem", "used_percent", 30.0),
            row("mem", "cached", 40e9),
            row("swap", "used_percent", 12.0),
        ],
    )
    latest = {**row("mem", "total", 100e9), "_time": core.utc_now()}
    reader.answer(core.Q_HOST_NOW, [latest])
    r = await client.get("/")
    assert r.status_code == 200
    words = {
        "user": "apps",
        "system": "system",
        "iowait": "waiting on disk",
        "used": "in use",
        "cache": "cache",
    }
    for band, word in words.items():
        assert f'<polygon class="b-{band}" points="' in r.text
        assert f'<span class="key b-{band}">{word}</span>' in r.text
    assert '<polyline class="b-swap" points="' in r.text
    assert '<span class="key b-swap">on disk</span>' in r.text
    assert r.text.count('class="legend host-legend"') == 1
    assert ">processor 26% <" in r.text  # user + system + iowait
    assert "· on disk 12%" in r.text


async def test_the_page_says_a_host_that_is_off_is_off(
    client: httpx.AsyncClient, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(reader)
    monkeypatch.setattr(
        settings, "metric_hosts", ["host10.example.net", "host11.example.net"]
    )
    quiet = {
        "host": "host10.example.net",
        "_measurement": "cpu",
        "_field": "usage_user",
        "_time": core.utc_now() - timedelta(hours=1),
        "_value": 97.0,
    }
    reader.answer(core.Q_HOST_CPU, [quiet])
    reader.answer(core.Q_HOST_NOW, [quiet])
    r = await client.get("/")
    assert r.status_code == 200
    host10 = r.text.split('data-host="host10"', 1)[1].split('data-host="', 1)[0]
    assert ">processor off <" in host10 and ">memory off <" in host10
    assert "97%" not in host10
    assert '<polygon class="b-user"' in host10  # what it did while it was on
