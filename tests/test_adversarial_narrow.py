"""Adversarial probe (LUXTOKENS-135): a repo or model value carrying HTML, rendered in the changed
breakdown pair cells (name-part spans) and the Trends heatmap wrapper, stays text."""

from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.core import breakdowns_core_service as bd
from app.services.core import history_core_service as history
from app.services.views import breakdowns_view_service as bd_view
from app.services.views import report_view_service as report_view
from app.services.views import trends_view_service as trends
from tests.conftest import signed_in_client
from tests.test_breakdowns import DEC_1, _requests, _within
from tests.test_history_core import HistoryReader, cost
from tests.test_trends import NOW, TODAY

EVIL_REPO = '<img src=x onerror=alert(1)>"repo'
EVIL_MODEL = "</span><script>alert(2)</script>"


@pytest.fixture
def hostile(monkeypatch: pytest.MonkeyPatch) -> Iterator[HistoryReader]:
    fake = HistoryReader()
    monkeypatch.setattr(history, "store", fake)
    monkeypatch.setattr(bd, "store", fake)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(bd, "breakdowns_core_service", bd.BreakdownsCoreService())
    for module in (trends, bd_view, report_view, bd):
        monkeypatch.setattr(module, "utc_now", lambda: NOW)
    fake.cost = [
        cost(DEC_1, 40.0, repo=EVIL_REPO, host="h", model=EVIL_MODEL),
        cost(TODAY, 10.0, repo="plain", host="h", model="m"),
    ]
    requests = [_requests(DEC_1, 7, "h", EVIL_REPO, EVIL_MODEL, "main")]
    fake.answer(bd.Q_REQUEST_DAYS, lambda p: _within(requests, p))
    yield fake


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


async def test_a_hostile_pair_is_text_in_the_breakdown_rows(
    client: httpx.AsyncClient, hostile: HistoryReader
) -> None:
    r = await client.get("/breakdowns", params={"range": "mtd", "then": "model"})
    assert r.status_code == 200
    table = r.text.split('class="rows breakdown-rows"')[1].split("</ul>")[0]
    # Green control: the plain row renders in its name-part span.
    assert '<span class="name-part">plain</span>' in table
    # The attack: neither value's markup reaches the page as markup.
    assert "<img src=x" not in r.text and "<script>alert(2)" not in r.text
    assert (
        '<span class="name-part">&lt;img src=x onerror=alert(1)&gt;&#34;repo</span>'
        in table
    )


async def test_a_hostile_repo_is_text_on_trends_with_its_heatmaps(
    client: httpx.AsyncClient, hostile: HistoryReader
) -> None:
    r = await client.get("/trends", params={"range": "mtd"})
    assert r.status_code == 200
    assert '<div class="heat-scroll">' in r.text
    assert "<img src=x" not in r.text and "<script>alert(2)" not in r.text
