"""The user as a dimension (LUXTOKENS-65), wherever repo and host are: a row's user is its
`user.email`, else its `user.id`, else "(none)". It splits Today's breakdown and the usage API's
breakdown, filters and stacks Trends, and is among the trends read's filter values."""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, date, datetime, timedelta
from html import unescape

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import usage_crud
from app.main import app
from app.models.enum_model import BreakdownDimension, HistoryDimension, StackBy
from app.services.core import history_core_service as history
from app.services.core import trends_core_service as trends_core
from app.services.core import usage_trends_core_service as api_trends
from app.services.views import trends_view_service as trends_view
from tests.conftest import FakeReader, claimed_device_key, signed_in_client
from tests.store_rows import cost as stored_cost
from tests.test_history_core import HistoryReader, cost
from tests.test_trends import NOW, TODAY
from tests.test_usage_api import _data, client

__all__ = ["client"]  # the usage reads' fixture, used here

USER_A = "owner@example.com"
USER_B = "partner@example.com"


async def test_a_rows_user_is_its_email_else_its_id_else_none(db: AsyncSession) -> None:
    at = datetime(2026, 12, 1, 15, tzinfo=UTC)
    db.add_all(
        [
            stored_cost(at, 1.0, **{"user.email": USER_A, "user.id": "id-a"}),
            stored_cost(at, 2.0, **{"user.id": "id-only"}),
            stored_cost(at, 4.0, **{"user.email": "", "user.id": "id-only"}),
            stored_cost(at, 8.0),
        ]
    )
    await db.flush()
    rows = await usage_crud.metric_sums(
        db,
        (usage_crud.COST,),
        ("user",),
        at - timedelta(hours=1),
        at + timedelta(hours=1),
    )
    assert {r["user"]: r["_value"] for r in rows} == {
        USER_A: 1.0,
        "id-only": 6.0,
        None: 8.0,
    }


def test_user_is_a_dimension_of_today_trends_and_the_stacks() -> None:
    assert BreakdownDimension.USER == "user"
    assert HistoryDimension.USER == "user"
    assert StackBy.USER == "user"
    assert history.TAGS[HistoryDimension.USER] == "user"
    assert trends_core.STACK_DIMENSIONS[StackBy.USER] is HistoryDimension.USER


@pytest.fixture
def two_users(
    monkeypatch: pytest.MonkeyPatch, reader: FakeReader
) -> Iterator[HistoryReader]:
    fake = HistoryReader()
    monkeypatch.setattr(history, "store", fake)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(trends_view, "utc_now", lambda: NOW)
    monkeypatch.setattr(api_trends, "utc_now", lambda: NOW)
    d = date(2026, 12, 1)
    fake.cost = [
        cost(d, 30.0, repo="luxtokens", user=USER_A),
        cost(d, 5.0, repo="luxtokens", user=USER_B),
        cost(TODAY, 1.0, repo="luxwx", user=USER_A),
    ]
    yield fake


@pytest.fixture
async def device(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        yield c


async def test_the_trends_read_offers_and_applies_a_user_filter(
    two_users: HistoryReader, device: httpx.AsyncClient
) -> None:
    every = (await device.get("/api/v1/usage/trends", params={"range": "7d"})).json()[
        "data"
    ]
    assert every["filter_values"]["user"] == [USER_A, USER_B]
    one = (
        await device.get("/api/v1/usage/trends", params={"range": "7d", "user": USER_B})
    ).json()["data"]
    assert one["filters"] == {"user": [USER_B]}
    assert one["cards"]["spend"]["value"] == 5.0
    stacked = (
        await device.get(
            "/api/v1/usage/trends", params={"range": "7d", "stack": "user"}
        )
    ).json()["data"]
    assert {s["label"] for s in stacked["series"]} == {USER_A, USER_B}


async def test_the_breakdown_read_takes_by_user(client: httpx.AsyncClient) -> None:
    data = await _data(client, "breakdown", by="user")
    assert data["by"] == "user"
    # The canned rows carry no user attributes, so every row is "(none)" (the store groups by
    # the user itself: test_a_rows_user_is_its_email_else_its_id_else_none).
    assert {r["label"] for r in data["rows"]} == {"(none)"}


async def test_the_trends_page_filters_and_stacks_by_user(
    two_users: HistoryReader, db: AsyncSession
) -> None:
    async with signed_in_client(db) as web:
        page = unescape((await web.get("/trends", params={"range": "7d"})).text)
        assert f"user={USER_B.replace('@', '%40')}" in page  # the user filter's link
        assert "stack=user" in page  # the stack-by choice
        filtered = unescape(
            (await web.get("/trends", params={"range": "7d", "user": USER_B})).text
        )
        assert USER_B in filtered
