"""Whole percents are rounded once (62.54% is 63%; the share amounts are a real day's
query_source sums), and lines added and removed are shown apart."""

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.core import usage_core_service as core
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client
from tests.test_shares_and_counts import _bars, _share_legend

# Today's real sums (2026-11-21, Chicago day, read 21:10Z): main is 62.537% of the total.
REAL_SHARE = [
    {"query_source": "main", "_value": 295.77686739999996},
    {"query_source": "subagent", "_value": 170.7604221},
    {"query_source": "auxiliary", "_value": 6.429328100000002},
]


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


@pytest.mark.parametrize(
    ("source", "shown"),
    [("subagent", "36%"), ("auxiliary", "1%"), ("main", "63%")],
    ids=["control-subagent-36.10", "control-auxiliary-1.36", "main-62.54"],
)
async def test_real_share_legend_shows_each_whole_percent_rounded_once(
    client: httpx.AsyncClient, reader: FakeReader, source: str, shown: str
) -> None:
    """main is 62.537% of today: one rounding gives 63%, the page shows 62% (62.5 to even)."""
    seed(reader)
    reader.answer(core.Q_SHARE, REAL_SHARE)
    r = await client.get("/panel")
    assert r.status_code == 200
    legend = _share_legend(r.text)
    assert f"{source} {shown}<" in legend, legend


@pytest.mark.parametrize(
    ("amount", "shown"),
    [(3.40, "3%"), (3.46, "3%")],
    ids=["control-3.40", "3.46-is-3"],
)
async def test_breakdown_bar_whole_percent_is_rounded_once(
    client: httpx.AsyncClient, reader: FakeReader, amount: float, shown: str
) -> None:
    """x is 3.46% of today: 3% rounded once; rounded to 3.5 first, the bar shows 4%."""
    seed(reader)
    reader.answer(
        core.Q_BREAKDOWN,
        [
            {"vcs.repository.name": "luxpm", "_value": 100.0 - amount},
            {"vcs.repository.name": "x", "_value": amount},
        ],
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    bars = {label: pct for label, _usd, pct in _bars(r.text)}
    assert bars["x"] == shown, _bars(r.text)


async def test_lines_added_and_removed_are_shown_apart(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    """A real day: 35,340 lines added and 2,066 removed, never one "+37.4k lines"."""
    seed(reader)
    reader.answer(
        core.Q_ACTIVITY,
        [
            {
                "_measurement": "claude_code.lines_of_code.count",
                "type": "added",
                "_value": 35340,
            },
            {
                "_measurement": "claude_code.lines_of_code.count",
                "type": "removed",
                "_value": 2066,
            },
            {"_measurement": "claude_code.commit.count", "_value": 63},
        ],
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert "+35.3k −2.1k lines · 63 commits" in r.text
