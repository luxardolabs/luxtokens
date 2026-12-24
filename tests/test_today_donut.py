"""Today's "today by": a donut of the day's spend beside the ranked list, as the D1001's TODAY BY.
The four largest values take a slice each, by rank; every value after them is one "other" slice;
the ring starts at twelve o'clock and runs clockwise with a gap between slices; the day's total
sits in the middle. Each case has a control."""

import re
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.core import usage_core_service as core
from app.services.views.chart_view_service import DONUT_GAP, donut
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client

REPO = "vcs.repository.name"


def test_each_of_the_four_largest_takes_a_slice_in_rank_order_from_twelve() -> None:
    ring = donut([60.0, 30.0, 10.0])
    assert [s.rank for s in ring.slices] == [1, 2, 3]
    assert [round(s.start, 6) for s in ring.slices] == [0.0, 60.0, 90.0]
    assert [round(s.length, 6) for s in ring.slices] == [
        60.0 - DONUT_GAP,
        30.0 - DONUT_GAP,
        10.0 - DONUT_GAP,
    ]


def test_every_value_after_the_fourth_is_one_other_slice() -> None:
    ring = donut([40.0, 20.0, 10.0, 10.0, 8.0, 7.0, 5.0])
    assert [s.rank for s in ring.slices] == [1, 2, 3, 4, 5]
    other = ring.slices[-1]
    assert round(other.start, 6) == 80.0
    assert round(other.length, 6) == 20.0 - DONUT_GAP


def test_control_four_values_draw_no_other_slice() -> None:
    assert [s.rank for s in donut([4.0, 3.0, 2.0, 1.0]).slices] == [1, 2, 3, 4]


def test_one_value_is_a_whole_ring_with_no_gap() -> None:
    ring = donut([12.5])
    assert [(s.rank, s.start, s.length) for s in ring.slices] == [(1, 0.0, 100.0)]


@pytest.mark.parametrize(
    "values", [[], [0.0, 0.0], [5.0, None]], ids=["none", "nothing-spent", "unknown"]
)
def test_nothing_spent_or_an_unknown_amount_is_the_bare_track(
    values: list[float | None],
) -> None:
    assert donut(values).slices == []


def test_a_value_of_nothing_takes_no_slice() -> None:
    assert [s.rank for s in donut([5.0, 0.0]).slices] == [1]


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


def _section(html: str) -> str:
    start = html.index('data-section="by"')
    return html[start : html.index("</section>", start)]


async def test_today_by_draws_the_donut_its_total_and_a_swatch_per_row_by_rank(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    rows = [{REPO: f"repo{i}", "_value": float(10 - i)} for i in range(7)]
    reader.answer(core.Q_BREAKDOWN, rows)
    r = await client.get("/")
    assert r.status_code == 200
    by = _section(r.text)
    assert 'class="donut"' in by
    assert by.count('class="donut-slice') == 5
    assert re.findall(r'class="slice-swatch m-(\d)"', by) == [
        "1",
        "2",
        "3",
        "4",
        "5",
        "5",
        "5",
    ]
    assert "$49.00" in by  # the day's spend for the dimension, in the middle


async def test_control_no_spend_today_says_so_with_no_donut(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    reader.answer(core.Q_BREAKDOWN, [])
    r = await client.get("/")
    by = _section(r.text)
    assert "no spend yet today" in by
    assert 'class="donut"' not in by
