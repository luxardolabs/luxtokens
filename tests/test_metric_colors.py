"""Each figure wears its metric's color, and a change reads as good or bad by what it measures:
more spend or tokens is bad, more sessions, lines or commits is good."""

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
from tests.test_history_core import HistoryReader, activity, cost

NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("change", "metric", "want"),
    [
        (12.0, "spend", "bad"),
        (-12.0, "spend", "good"),
        (30.0, "tokens", "bad"),
        (30.0, "sessions", "good"),
        (-8.0, "commits", "bad"),
        (5.0, "lines", "good"),
        (0.4, "spend", "flat"),
        (None, "commits", "flat"),
    ],
)
def test_a_change_is_good_or_bad_by_what_it_measures(
    change: float | None, metric: str, want: str
) -> None:
    assert trends.trend(change, metric) == want


@pytest.fixture
def seeded(
    monkeypatch: pytest.MonkeyPatch, reader: FakeReader
) -> Iterator[HistoryReader]:
    fake = HistoryReader()
    monkeypatch.setattr(history, "store", fake)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(trends, "utc_now", lambda: NOW)
    # Last week's Tuesday against this week's: spend up, commits down.
    fake.cost = [
        cost(date(2026, 11, 24), 10.0, repo="a", model="m"),
        cost(date(2026, 12, 1), 20.0, repo="a", model="m"),
    ]
    fake.activity = [
        activity(date(2026, 11, 24), history.COMMITS, 10, repo="a"),
        activity(date(2026, 12, 1), history.COMMITS, 5, repo="a"),
    ]
    yield fake


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db) as c:
        yield c


async def test_cards_and_pulse_figures_wear_their_metric(
    client: httpx.AsyncClient, seeded: HistoryReader
) -> None:
    html = (await client.get("/trends", params={"range": "7d"})).text
    cards = re.findall(r'<div class="card metric-([a-z]+)">', html)
    assert cards == ["spend", "tokens", "sessions", "lines", "commits"]
    figures = re.findall(r'<span class="pulse-figure metric-([a-z]+)">', html)
    assert figures[:5] == ["spend", "tokens", "sessions", "lines", "commits"]
    # This week's spend doubled (bad); its commits halved (also bad, the other way).
    week = html.split('<div class="pulse-row">')[1]
    assert re.search(r'metric-spend">.*?<span class="card-change bad">▲ 100%', week)
    assert re.search(r'metric-commits">.*?<span class="card-change bad">▼ 50%', week)


def test_every_use_of_the_metric_color_falls_back_to_the_accent() -> None:
    # A figure with no metric class (Today's today / week / month) has no --mc. A bare
    # var(--mc) makes its declaration invalid, so gradient text painted transparent shows nothing.
    css = Path("app/static/css/input.css").read_text()
    assert "var(--mc)" not in css
    assert "var(--mc, var(--accent))" in css
