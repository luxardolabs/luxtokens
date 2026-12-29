"""Every route renders: the page, the panel partial for each breakdown, and the probes."""

from collections.abc import AsyncIterator

import httpx
import pytest
from influxdb_client.client.exceptions import InfluxDBError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum_model import BreakdownDimension
from app.services.core import usage_core_service as core
from tests.canned_rows import req, seed
from tests.conftest import FakeReader, answer_once, signed_in_client
from tests.markup import element


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


async def test_the_page_renders_the_panel(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    r = await client.get("/")
    assert r.status_code == 200
    assert 'id="panel"' in r.text and 'hx-trigger="every 30s"' in r.text
    assert "Spend at API prices" in r.text and "$12.50" in r.text and "(none)" in r.text
    for name in ("host10", "host11", "host30", "host20", "host21", "host22"):
        # Each host's charts, and its show/hide button at the top of the section (on by default).
        assert f'<div class="host" data-host="{name}">' in r.text
        assert f'class="host-name">{name}<' in r.text
        shown = element(r.text, "button", data_host_toggle=name)
        assert "on" in shown.classes and shown.attrs["aria-pressed"] == "true"
    assert r.text.index("data-host-toggle=") < r.text.index('class="host"')
    assert "/static/js/host-toggles.js" in r.text
    assert 'data-popout="/"' in r.text
    assert 'rel="manifest"' in r.text and "/static/js/popout.js" in r.text
    assert "$0.060" in r.text  # the ticker's request, three places
    assert "$3.00" in r.text  # the active session's roll-up, two places
    # Every list has a header row; models show with their version, without `claude-`.
    # active and the ticker; today's detail table (cache) has no row in the seed.
    assert r.text.count('class="row head"') == 2
    assert ">opus-5-5<" in r.text and ">claude-opus-5-5<" not in r.text
    assert (
        ">143.0k<" in r.text
    )  # the ticker request's context (input + cache read + write)
    assert ">host10<" in r.text  # the ticker request's host
    assert '<span class="model m-1">opus-5-5</span>' in r.text  # opus wears its color


async def test_every_breakdown_colors_its_rows_by_rank(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    """The donut's colours go by rank whatever the dimension: a model breakdown's haiku, ranked
    second, is the second colour, not its family's."""
    seed(reader)
    reader.answer(
        core.Q_BREAKDOWN,
        [
            {"model": "claude-opus-5-5", "_value": 8.0},
            {"model": "claude-haiku-5-5", "_value": 1.0},
        ],
    )
    for by in ("model", "repo"):
        r = await client.get("/panel", params={"by": by})
        assert 'class="slice-swatch m-1"' in r.text, by
        assert 'class="slice-swatch m-2"' in r.text, by
        assert 'class="slice-swatch m-3"' not in r.text, by


async def test_the_cache_section_and_a_hot_context_render(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    reader.answer(
        core.Q_CACHE,
        answer_once(
            [
                {
                    "model": "claude-opus-5-5",
                    "tier": "long",
                    "input": 0,
                    "read": 9_000_000,
                    "w5": 0,
                    "w1": 1_000_000,
                }
            ]
        ),
    )
    reader.answer(
        core.Q_CONTEXTS,
        [req(1, "s1", core.MAIN_SOURCE, 900_000, model="claude-opus-5-5")],
    )
    r = await client.get("/")
    # 9M of 10M prompt tokens read from cache; 9M x 3.80 - 1M x 4.00 per MTok = $30.20 saved.
    assert "90.0% from cache · $30.20 saved" in r.text
    assert '<ul class="rows cache">' in r.text
    assert r.text.count('class="row head"') == 3
    assert 'class="num hot">900.0k<' in r.text  # the main agent, past 850k
    reader.answer(
        core.Q_CONTEXTS,
        [req(1, "s1", core.MAIN_SOURCE, 849_949, model="claude-opus-5-5")],
    )
    await (
        core.usage_core_service.read_now()
    )  # InfluxDB answers anew: the board's next cycle
    r = await client.get("/")
    assert (
        ">849.9k<" in r.text and "hot" not in r.text
    )  # just under the warning as shown


@pytest.mark.parametrize(
    ("path", "media"),
    [
        ("/static/manifest.webmanifest", "application/manifest+json"),
        ("/static/icons/icon-192.png", "image/png"),
        ("/static/js/popout.js", "javascript"),
        ("/static/js/host-toggles.js", "javascript"),
    ],
)
async def test_the_app_window_assets_are_served(
    client: httpx.AsyncClient, reader: FakeReader, path: str, media: str
) -> None:
    r = await client.get(path)
    assert r.status_code == 200
    assert media in r.headers["content-type"]


@pytest.mark.parametrize("by", list(BreakdownDimension))
async def test_the_panel_renders_for_each_breakdown(
    client: httpx.AsyncClient, reader: FakeReader, by: BreakdownDimension
) -> None:
    seed(reader)
    r = await client.get("/panel", params={"by": by.value})
    assert r.status_code == 200
    assert (
        f'hx-get="/panel?by={by.value}&amp;detail=cache&amp;span=6h&amp;sort=name"'
        in r.text
    )


async def test_an_unknown_breakdown_is_refused(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    r = await client.get("/panel", params={"by": "user.email"})
    assert r.status_code == 422


async def test_influx_down_with_nothing_to_show_says_so(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    reader.error = InfluxDBError(message="down")
    r = await client.get("/")
    assert r.status_code == 200
    assert "not answering" in r.text
    # The top bar still holds the pop-out button and the display settings.
    assert 'data-popout="/"' in r.text and 'class="settings"' in r.text


async def test_the_probes(client: httpx.AsyncClient, reader: FakeReader) -> None:
    assert (await client.get("/health/live")).status_code == 200
    assert (await client.get("/health/ready")).status_code == 200
    reader.error = InfluxDBError(message="down")
    assert (await client.get("/health/ready")).status_code == 503


async def test_a_foreign_host_is_refused(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    r = await client.get("/health/live", headers={"Host": "evil.example"})
    assert r.status_code == 400
