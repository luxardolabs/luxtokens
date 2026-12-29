"""What the glow and motion pass needs from the server: each figure carries its value for the
count-up, each bar and heatmap square its place in the stagger, the average line a unit length
to trace, "auto" as the default finish, and the count-up script loaded deferred. The animations
themselves are CSS and app/static/js/count-up.js, probed in a real browser."""

import re
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.core import history_core_service as history
from app.services.views import trends_view_service as trends
from tests.conftest import FakeReader, signed_in_client
from tests.markup import elements
from tests.test_history_core import HistoryReader, cost

NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)
STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


@pytest.fixture
def seeded(
    monkeypatch: pytest.MonkeyPatch, reader: FakeReader
) -> Iterator[HistoryReader]:
    fake = HistoryReader()
    monkeypatch.setattr(history, "store", fake)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(trends, "utc_now", lambda: NOW)
    for n in range(14):
        day = date(2026, 11, 20 + n) if n < 11 else date(2026, 12, n - 10)
        fake.cost.append(cost(day, 10.0 + n, repo="luxpm", model="claude-opus-5-5"))
    fake.answer(
        history.Q_HOURLY_COST,
        [{"_time": datetime(2026, 12, 1, 15, tzinfo=UTC), "_value": 3.0}],
    )
    yield fake


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


async def test_figures_carry_their_value_for_the_count_up(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/trends", params={"range": "all"})).text
    # The cards: the value and its unit, the server's own text inside.
    assert (
        '<span class="card-value" data-count="231.0" data-unit="usd">$231.00</span>'
        in html
    )
    # The pulse rows' figures too.
    assert re.search(
        r'<strong data-count="[0-9.]+" data-unit="usd">\$[0-9,.]+</strong>', html
    )
    # An unknown figure (–) carries no value, so it is never counted.
    for value in re.findall(r'data-count="([^"]*)"', html):
        float(value)


async def test_bars_and_squares_carry_their_place_in_the_stagger(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/trends", params={"range": "all"})).text
    cols = re.findall(r'<g class="col(?: partial)?" style="--i: (\d+)">', html)
    assert cols == [str(n) for n in range(len(cols))] and len(cols) == 14
    cells = re.findall(
        r'<rect class="cell l-?\d(?: s\d)?" style="--i: (\d+); --t: [0-9.]+%"', html
    )
    assert len(cells) >= 7 * 24 and cells[:3] == ["0", "1", "2"]
    assert '<polyline class="avg" pathLength="1" points="' in html


async def test_auto_is_the_default_finish_and_the_count_up_is_deferred(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/trends")).text
    # Auto is the first of its choices.
    finishes = elements(html, "button", data_display="finish")
    assert [b.attrs["data-value"] for b in finishes] == ["auto", "flat", "glow"]
    assert re.search(
        r'<script src="/static/js/count-up\.js\?v=[^"]*" defer></script>', html
    )
    display = (STATIC / "js" / "display.js").read_text()
    assert 'finish: ["auto", "flat", "glow"]' in display


def test_the_glow_reaches_every_surface() -> None:
    css = (STATIC / "css" / "input.css").read_text()
    glow = "\n".join(line for line in css.splitlines() if 'data-finish="glow"' in line)
    for surface in (
        ".card",
        ".pulse-row",
        ".settings-menu",
        ".drop-menu",
        ".appbar",
        ".cell.l4",
    ):
        assert surface in glow, surface
    assert "background-attachment: fixed" in css
    # Every animation of the history pages is under full motion, and none is on the Today panel.
    for name in ("rise", "trace", "pop-in", "lift"):
        uses = [line for line in css.splitlines() if f"animation: {name} " in line]
        assert uses and all(
            'data-motion="full"' in u and ".history" in u for u in uses
        ), name
