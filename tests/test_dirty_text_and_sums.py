"""Dirty text and dirty sums: a lone surrogate escape in an api_request's attributes never reaches the page's UTF-8 encoding,
a total that comes back out of range is shown as –, and the cache read drops an absurd request
before its sums. Each case has a control."""

from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.otlp_types import AttributeValue
from app.services.core import usage_core_service as core
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader, answer_once, signed_in_client, snapshot_with
from tests.store_rows import cost, event, insert
from tests.test_shared_cache_read import REPO


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """Signed in through the real /login: every page needs a session."""
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c


# --- a lone surrogate escape in an api_request's attributes JSON -------------------------------
# JSON.stringify writes a lone surrogate (a string cut inside an emoji's pair) as `\udXXX`, which
# is valid JSON; json.loads turns it into a str the response body cannot be encoded from.

TICKER = (
    '{"model": "MODEL", "cost_usd": 0.06, "output_tokens": 555, "duration_ms": 6106,'
    ' "input_tokens": 2, "cache_read_tokens": 140000, "cache_creation_tokens": 3000}'
)


@pytest.mark.parametrize(
    "model",
    ["claude-opus-5-5\\ud83d", "claude-opus-5-5"],
    ids=["lone-surrogate", "control-clean"],
)
async def test_a_lone_surrogate_in_a_request_model_is_not_a_500(
    client: httpx.AsyncClient, reader: FakeReader, model: str
) -> None:
    seed(reader)
    reader.answer(
        core.Q_REQUESTS,
        [
            {
                "_time": NOW - timedelta(minutes=1),
                "host.name": "host10.example.net",
                "_value": TICKER.replace("MODEL", model),
            }
        ],
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200, r.status_code


@pytest.mark.parametrize(
    "model",
    ["claude-opus-5-5\\udc00", "claude-opus-5-5"],
    ids=["lone-surrogate", "control-clean"],
)
async def test_a_lone_surrogate_in_a_live_session_model_is_not_a_500(
    client: httpx.AsyncClient, reader: FakeReader, model: str
) -> None:
    """The same through Q_CONTEXTS: the active session's main-agent model (15-minute lookback)."""
    seed(reader)
    reader.answer(
        core.Q_CONTEXTS,
        [
            {
                "_time": NOW - timedelta(minutes=1),
                "session.id": "s1",
                "_value": (
                    '{"query_source": "repl_main_thread", "model": "MODEL",'
                    ' "input_tokens": 2, "cache_read_tokens": 140000}'
                ).replace("MODEL", model),
            }
        ],
    )
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200, r.status_code


# --- a dirty point summed in: the total is unknown (–), never a figure ---------------------------


@pytest.mark.parametrize(
    ("dirty", "today"),
    [(0.5, 1.5), (2e9, None), (float("nan"), None)],
    ids=["control", "past-max-usd", "nan"],
)
async def test_a_dirty_point_makes_its_sum_unknown(
    db: AsyncSession, hosts: FakeReader, dirty: float, today: float | None
) -> None:
    await insert(
        db,
        cost(NOW - timedelta(minutes=5), 1.0),
        cost(NOW - timedelta(minutes=4), dirty),
    )
    snap, _ = await core.usage_core_service.snapshot(REPO, now=NOW)
    assert snap.spend.today == today
    assert [(b.label, b.usd) for b in snap.breakdown] == [("(none)", today)]


@pytest.mark.parametrize(
    ("month", "shown"),
    [(2e9 + 12.5, "–"), (519.2, "$519.20")],
    ids=["one-2e9-point", "control-real-519"],
)
async def test_an_out_of_range_total_is_shown_as_a_dash(
    client: httpx.AsyncClient, reader: FakeReader, month: float, shown: str
) -> None:
    seed(reader)
    # Q_TOTAL runs for today, the week, then the month (the windows all start at the test-data
    # cutoff here, so the answer goes by call order).
    totals = iter(
        [12.5, 12.5, month, 1.0]
    )  # ... then the last hour's (the "/h now" rate)
    reader.answer(core.Q_TOTAL, lambda _p: [{"_value": next(totals)}])
    r = await client.get("/panel", params={"by": "repo"})
    assert r.status_code == 200
    assert 'stat-label">today</span>' in r.text and "$12.50" in r.text
    month_stat = r.text.split('stat-label">month</span>', 1)[1].split("</span>", 2)[0]
    assert month_stat.endswith(shown), month_stat


async def test_an_out_of_range_share_or_breakdown_row_is_a_dash_at_zero_percent(
    reader: FakeReader,
) -> None:
    seed(reader)
    reader.answer(
        core.Q_BREAKDOWN,
        [
            {"vcs.repository.name": "luxpm", "_value": 8.0},
            {"vcs.repository.name": "x", "_value": 5e9},
        ],
    )
    snap, _ = await core.usage_core_service.snapshot(REPO, now=NOW)
    assert [(b.label, b.usd) for b in snap.breakdown] == [("luxpm", 8.0), ("x", None)]


# --- Q_CACHE: one absurd request is dropped before its sums --------------------------------------
# 3 x 150k reads beside one 2e15, one 1e30, one -9e14 and one "7" sum to 450000 + 7 (the absurd
# three dropped, the string kept).


async def test_q_cache_bounds_each_count_before_its_sum(
    db: AsyncSession, hosts: FakeReader
) -> None:
    reads: list[AttributeValue] = [
        150_000,
        150_000,
        150_000,
        2 * 10**15,
        10**30,
        -9 * 10**14,
        "7",
    ]
    await insert(
        db,
        *(
            event(
                "api_request",
                NOW - timedelta(minutes=10 + i),
                {"model": "claude-opus-5-5", "cache_read_tokens": r},
            )
            for i, r in enumerate(reads)
        ),
    )
    snap, _ = await core.usage_core_service.snapshot(REPO, now=NOW)
    assert snap.cache is not None
    assert [(c.model, c.read) for c in snap.cache] == [("claude-opus-5-5", 450_007)]


@pytest.mark.parametrize(
    ("read", "saved_known"),
    [(450_000, True), (900_000_000_450_000, False)],
    ids=["control-real", "one-in-bound-dirty-request"],
)
async def test_dollars_saved_past_max_usd_are_unknown(
    reader: FakeReader, read: int, saved_known: bool
) -> None:
    """9e14 cache-read tokens (inside MAX_COUNT) price to $3.4e9 saved: shown as –."""
    real = {
        "model": "claude-opus-5-5",
        "tier": "long",
        "input": 30,
        "w5": 6000,
        "w1": 0,
    }
    snap = await snapshot_with(
        reader, {core.Q_CACHE: answer_once([{**real, "read": read}])}
    )
    assert snap.cache is not None
    assert (snap.cache[0].saved_usd is not None) is saved_known
