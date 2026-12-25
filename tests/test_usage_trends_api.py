"""The trends read (docs/API.md, "Usage reads"): the Trends page's figures for a preset range, in
the shape the D1001 parses (firmware/d1001/common/d1001/fetch_trends.yaml)."""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.services.core import history_core_service as history
from app.services.core import usage_trends_core_service as api_trends
from tests.conftest import claimed_device_key
from tests.test_history_core import HistoryReader
from tests.test_trends import NOW, seeded

API = "/api/v1/usage/trends"
__all__ = ["seeded"]  # the page tests' history, used as a fixture here


@pytest.fixture
async def client(
    seeded: HistoryReader, monkeypatch: pytest.MonkeyPatch, db: AsyncSession
) -> AsyncIterator[httpx.AsyncClient]:
    """Reads by a claimed device's key."""
    monkeypatch.setattr(api_trends, "utc_now", lambda: NOW)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        yield c


async def _data(client: httpx.AsyncClient, **params: str | list[str]) -> dict:
    answer = await client.get(API, params=params)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert list(body) == ["data"]
    data: dict = body["data"]
    return data


async def test_a_week_of_spend_by_day(client: httpx.AsyncClient) -> None:
    data = await _data(client, range="7d")
    assert data["range"] == {"start": "2026-11-27", "end": "2026-12-03", "days": 7}
    assert data["period_label"] == "Nov 27 – Dec 3 · 7 days"
    assert (data["measure"], data["group"], data["stack"], data["unit"]) == (
        "usd",
        "day",
        "parts",
        "usd",
    )
    assert data["filters"] == {}
    assert data["series"] == [
        {"key": "opus", "label": "opus", "color": "m-1"},
        {"key": "haiku", "label": "haiku", "color": "m-3"},
    ]
    bars = data["bars"]
    assert [b["start"] for b in bars] == [f"2026-11-{d}" for d in (27, 28, 29, 30)] + [
        f"2026-12-0{d}" for d in (1, 2, 3)
    ]
    # Every series' part, by its key (the page's no-model part, spend with no model, rides along).
    assert bars[4]["total"] == 42.0
    assert (bars[4]["parts"]["opus"], bars[4]["parts"]["haiku"]) == (40.0, 2.0)
    assert bars[-1]["total"] == 10.0 and bars[-1]["partial"] is True
    assert not any(b["partial"] for b in bars[:-1])
    assert len(data["avg7"]) == 7 and data["line_label"] == "7-day average"
    # Seven days with data are behind the last one: (42 + 10) / 7.
    assert data["avg7"][-1] == round(52 / 7, 4)
    assert [d["date"] for d in data["calendar"]["days"]][0] == "2026-11-27"
    assert data["calendar"]["days"][-1] == {
        "date": "2026-12-03",
        "value": 10.0,
        "has_data": True,
    }
    # The month's spend so far (Dec 1-3: 52) carried to the month's end, whatever the range.
    assert data["run_rate"] is not None and data["run_rate"] > 52.0


async def test_cards_compare_with_the_period_before(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The data starts the day before the period compared with, so all of that period is whole.
    monkeypatch.setattr(history, "first_day", lambda: date(2026, 11, 19))
    cards = (await _data(client, range="7d"))["cards"]
    assert set(cards) == {
        "spend",
        "tokens",
        "sessions",
        "lines_added",
        "commits",
        "cache_hit_percent",
        "cache_saved_usd",
    }
    # The seeded week has output tokens only: no prompt, so no hit rate; nothing cached, so
    # caching saved nothing.
    assert cards["cache_hit_percent"]["value"] is None
    assert cards["cache_saved_usd"]["value"] == 0.0
    # Nov 20-26 holds the 100 spent on Nov 26: 52 against 100.
    assert cards["spend"] == {"value": 52.0, "previous": 100.0, "change_percent": -48.0}
    assert cards["tokens"]["value"] == 5000.0 and cards["sessions"]["value"] == 3.0


async def test_the_pulse_rows_name_their_days(client: httpx.AsyncClient) -> None:
    week, month = (await _data(client))["pulse"]
    assert (week["label"], week["start"], week["end"]) == (
        "this week",
        "2026-11-30",
        "2026-12-03",
    )
    assert (week["previous_start"], week["previous_end"]) == (
        "2026-11-23",
        "2026-11-26",
    )
    assert week["cards"]["spend"]["value"] == 52.0
    assert week["cards"]["spend"]["previous"] == 100.0
    assert (month["label"], month["start"], month["previous_start"]) == (
        "this month",
        "2026-12-01",
        "2026-11-01",
    )


async def test_weeks_have_no_average_and_month_to_date_has_a_run_rate(
    client: httpx.AsyncClient,
) -> None:
    data = await _data(client, range="mtd", group="week")
    assert [b["start"] for b in data["bars"]] == ["2026-11-30"]
    assert data["bars"][0]["partial"] is True
    assert (data["avg7"], data["line_label"]) == ([], "")
    assert data["run_rate"] is not None and data["run_rate"] > 52.0


async def test_stacked_by_repo_with_a_filter(client: httpx.AsyncClient) -> None:
    data = await _data(client, range="7d", stack="repo", host=["host11.example.net"])
    assert data["filters"] == {"host": ["host11.example.net"]}
    assert [s["key"] for s in data["series"]] == ["luxwx"]
    assert data["cards"]["spend"]["value"] == 12.0


async def test_tokens_are_counted_by_type(client: httpx.AsyncClient) -> None:
    data = await _data(client, range="7d", measure="tokens")
    assert data["unit"] == "count"
    assert [s["key"] for s in data["series"]] == [
        "cache_read_tokens",
        "cache_write_tokens",
        "input_tokens",
        "output_tokens",
    ]
    assert data["bars"][4]["parts"]["output_tokens"] == 5000.0


async def test_the_hour_week_is_seven_rows_of_24(client: httpx.AsyncClient) -> None:
    week = (await _data(client, range="7d"))["hour_week"]
    assert week is not None
    assert len(week["values"]) == 7 and all(len(row) == 24 for row in week["values"])
    assert isinstance(week["clipped"], bool)


@pytest.mark.parametrize(
    "params",
    [
        {"range": "custom"},
        {"range": "1y"},
        {"measure": "lines"},
        {"group": "hour"},
        {"stack": "skill"},
    ],
)
async def test_a_choice_the_page_does_not_offer_is_refused(
    client: httpx.AsyncClient, params: dict[str, str]
) -> None:
    answer = await client.get(API, params=params)
    assert answer.status_code == 422
    assert answer.json()["error"] == "VALIDATION_ERROR"


async def test_with_the_history_unreadable_the_read_is_503(
    client: httpx.AsyncClient, seeded: HistoryReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded.error = ConnectionError("InfluxDB is down")
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    answer = await client.get(API)
    assert answer.status_code == 503
    assert answer.headers["Retry-After"] == "30"


async def test_a_long_history_sends_the_newest_bars_and_days_a_display_draws(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All of it, a year and a half in: the answer stops growing, its newest day still last."""
    monkeypatch.setattr(
        api_trends, "utc_now", lambda: datetime(2028, 6, 15, 18, tzinfo=UTC)
    )
    data = await _data(client, range="all")
    assert data["range"]["days"] > 420  # control: the range itself is whole
    assert len(data["bars"]) == len(data["avg7"]) == 400
    assert data["bars"][-1]["start"] == "2028-06-15" and data["bars"][-1]["partial"]
    days = data["calendar"]["days"]
    assert len(days) == 420 and days[-1]["date"] == "2028-06-15"
