"""Display edges: a count near a unit boundary keeps the four-character form, and a share never prints "-0%"; with a control on
a real day's footer. Each case has a control."""

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.core import usage_core_service as core
from app.web.template_filters import compact
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client
from tests.test_shares_and_counts import _bars

LINES = "claude_code.lines_of_code.count"


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


def _activity(added: int, removed: int) -> list[dict[str, object]]:
    return [
        {"_measurement": LINES, "type": "added", "_value": added},
        {"_measurement": LINES, "type": "removed", "_value": removed},
        {"_measurement": "claude_code.commit.count", "_value": 66},
        {"_measurement": "claude_code.session.count", "_value": 3},
    ]


async def test_real_today_footer_control(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    """Today's real Q_ACTIVITY sums (2026-11-21 21:19Z probe): 36,418 added, 2,103 removed."""
    seed(reader)
    reader.answer(core.Q_ACTIVITY, _activity(36418, 2103))
    r = await client.get("/panel")
    assert "+36.4k −2.1k lines · 66 commits · 3 sessions started today" in r.text


@pytest.mark.parametrize(
    ("added", "shown"),
    [(99_940, "+99.9k "), (99_960, "+100k "), (999_960, "+1.0M ")],
    ids=["control-99940", "99960-is-100k", "999960-is-1.0M"],
)
async def test_lines_near_a_unit_boundary_keep_the_four_character_form(
    client: httpx.AsyncClient, reader: FakeReader, added: int, shown: str
) -> None:
    """compact rounds after choosing its form: 99,960 shows as 100.0k, 999,960 as 1000k."""
    seed(reader)
    reader.answer(core.Q_ACTIVITY, _activity(added, 2103))
    r = await client.get("/panel")
    foot = r.text.split('<footer class="foot">', 1)[1]
    assert shown in foot, foot


@pytest.mark.parametrize(
    "x_value",
    [0.0, -5e-324],
    ids=["control-zero", "negative-subnormal-is-0"],
)
async def test_a_share_that_is_negative_zero_is_not_shown_as_minus_0(
    client: httpx.AsyncClient, reader: FakeReader, x_value: float
) -> None:
    """A share that comes out as -0.0 (max(-0.0, 0.0) keeps it) still prints "0%"."""
    seed(reader)
    reader.answer(
        core.Q_BREAKDOWN,
        [
            {"vcs.repository.name": "luxpm", "_value": 1e6},
            {"vcs.repository.name": "x", "_value": x_value},
        ],
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    bars = {label: pct for label, _usd, pct in _bars(r.text)}
    assert bars["x"] == "0%", _bars(r.text)


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (999, "999"),
        (999.4, "999"),
        (99_940, "99.9k"),
        (99_960, "100k"),
        (999_400, "999k"),
        (999_960, "1.0M"),
        (999_950_000, "1.0B"),
        (1_338_299_997, "1.3B"),
        (55_534_265, "55.5M"),
    ],
)
def test_compact_picks_its_form_after_rounding(value: float, shown: str) -> None:
    assert compact(value) == shown
