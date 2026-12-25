"""The usage reads (docs/API.md, "Usage reads"): the page's board as raw values, in the shapes the
D1001 firmware parses (firmware/d1001/common/d1001/fetch_*.yaml)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import InfluxAnswerError, Row
from app.main import app
from app.services.core import usage_core_service as core
from tests.canned_rows import seed
from tests.conftest import NOW, FakeReader, answer_once, claimed_device_key

API = "/api/v1/usage"
HOST = "host10.example.net"


@pytest.fixture
async def client(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, db: AsyncSession
) -> AsyncIterator[httpx.AsyncClient]:
    """The board is read at NOW from the seeded rows, by a claimed device's key."""
    monkeypatch.setattr(core, "utc_now", lambda: NOW)
    seed(reader)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        c.headers["Authorization"] = f"Bearer {await claimed_device_key(c, db)}"
        yield c
    await core.usage_core_service.close()


async def _data(client: httpx.AsyncClient, path: str, **params: str) -> dict:
    answer = await client.get(f"{API}/{path}", params=params)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert list(body) == ["data"]
    data: dict = body["data"]
    assert data["read_at"] == "2026-11-20T22:00:00Z"
    assert data["stale"] is False
    return data


async def test_overview_has_the_page_s_figures_and_windows(
    client: httpx.AsyncClient,
) -> None:
    data = await _data(client, "overview")
    assert data["spend"] == {
        "today": 12.5,
        "week": 12.5,
        "month": 12.5,
        "rate_hour": 12.5,
    }
    # The instants the sums start at: Chicago midnight, Monday and the 1st, none before the
    # data's first instant (core.DATA_FLOOR, after all three at NOW).
    assert data["windows"] == {
        "today": "2026-11-20T20:38:00Z",
        "week": "2026-11-20T20:38:00Z",
        "month": "2026-11-20T20:38:00Z",
    }
    assert data["tokens"] == {
        "input": 0,
        "output": 1200,
        "cache_read": 5_000_000,
        "cache_creation": 0,
        "other": 0,
    }
    assert data["activity"] == {
        "lines_added": 340,
        "lines_removed": 25,
        "commits": 2,
        "sessions": 0,
    }
    assert data["share"] == [
        {"source": "main", "usd": 10.0},
        {"source": "subagent", "usd": 2.5},
    ]


async def test_overview_spark_is_by_model_family_over_5_minute_buckets(
    client: httpx.AsyncClient,
) -> None:
    spark = (await _data(client, "overview"))["spark"]
    assert spark["bucket_seconds"] == 300
    # The earliest bucket ends 10 min before NOW, so the series starts 15 min before it.
    assert spark["start"] == "2026-11-20T21:45:00Z"
    assert spark["models"] == [
        {"model": "opus", "usd": [1.0, 0.0]},
        {"model": "(none)", "usd": [0.5, 0.0]},
    ]


async def test_requests_are_newest_first_and_limited(client: httpx.AsyncClient) -> None:
    rows = (await _data(client, "requests"))["requests"]
    assert len(rows) == 1  # the second seeded event is not JSON
    assert rows[0] == {
        "at": "2026-11-20T22:00:00Z",
        "model": "claude-opus-5-5",
        "host": HOST,
        "repo": "(none)",
        "usd": 0.06,
        "output_tokens": 555,
        "duration_ms": 6106,
        "context_tokens": 143_002,
    }
    assert (await _data(client, "requests", limit="1"))["requests"] == rows


@pytest.mark.parametrize("limit", ["0", "101", "x"])
async def test_a_limit_outside_1_to_100_is_refused(
    client: httpx.AsyncClient, limit: str
) -> None:
    answer = await client.get(f"{API}/requests", params={"limit": limit})
    assert answer.status_code == 422
    assert answer.json()["error"] == "VALIDATION_ERROR"


async def test_breakdown_names_its_dimension_and_rows(
    client: httpx.AsyncClient,
) -> None:
    data = await _data(client, "breakdown", by="host")
    assert data["by"] == "host"
    data = await _data(client, "breakdown")
    assert data["by"] == "repo"
    assert data["rows"] == [
        {"label": "luxpm", "usd": 8.0, "merged": 0},
        {"label": "(none)", "usd": 4.5, "merged": 0},
    ]
    assert (
        await client.get(f"{API}/breakdown", params={"by": "nope"})
    ).status_code == 422


async def test_sessions_carry_cost_and_context(client: httpx.AsyncClient) -> None:
    sessions = (await _data(client, "sessions"))["sessions"]
    assert [s["session_id"] for s in sessions] == ["s1"]
    s1 = sessions[0]
    assert (s1["host"], s1["repo"], s1["usd"]) == (HOST, "luxpm", 3.0)
    assert s1["last_seen"] == "2026-11-20T21:59:00Z"
    assert set(s1) == {
        "session_id",
        "host",
        "repo",
        "model",
        "usd",
        "last_seen",
        "context_tokens",
        "hook_ms",
        "subagents",
        "context",
    }
    assert s1["subagents"] == []


async def test_host_bands_are_equal_buckets_ending_with_the_read(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    """A point lands in the bucket it ends (the last one, labelled by the read's instant, in the
    last bucket); a bucket with no point is null."""
    every = timedelta(minutes=5)
    reader.answer(
        core.Q_HOST_CPU,
        [
            {
                "_time": NOW,
                "host": HOST,
                "_measurement": "cpu",
                "_field": "usage_user",
                "_value": 20.0,
            },
            {
                "_time": NOW - every,
                "host": HOST,
                "_measurement": "cpu",
                "_field": "usage_user",
                "_value": 10.0,
            },
            {
                "_time": NOW - 3 * every,
                "host": HOST,
                "_measurement": "cpu",
                "_field": "usage_system",
                "_value": 5.0,
            },
        ],
    )
    reader.answer(
        core.Q_HOST_NOW,
        [
            {
                "_time": NOW,
                "host": HOST,
                "_measurement": "system",
                "_field": "n_cpus",
                "_value": 32,
            },
            {
                "_time": NOW,
                "host": HOST,
                "_measurement": "mem",
                "_field": "total",
                "_value": 64 * 2**30,
            },
        ],
    )
    await core.usage_core_service.read_now()
    data = await _data(client, "hosts", sort="cpu")
    assert (data["span"], data["sort"]) == ("6h", "cpu")
    host10 = data["hosts"][0]
    assert host10["host"] == HOST  # the only host with CPU, so first by CPU
    assert [h["reporting"] for h in data["hosts"][:2]] == [True, False]
    assert (host10["cores"], host10["mem_total_bytes"], host10["mem_used_bytes"]) == (
        32,
        64 * 2**30,
        None,
    )
    user = host10["cpu"]["user"]
    assert user["bucket_seconds"] == 300 and len(user["values"]) == 72
    assert user["start"] == "2026-11-20T16:00:00Z"
    assert user["values"][-2:] == [10.0, 20.0]
    assert user["values"][:-2] == [None] * 70
    assert host10["cpu"]["system"]["values"][-4:] == [5.0, None, None, None]
    assert host10["cpu"]["iowait"]["values"] == [None] * 72
    assert host10["swap"]["values"] == [None] * 72
    assert set(host10["mem"]) == {"used", "cache"}
    one_hour = await _data(client, "hosts", span="1h")
    band = one_hour["hosts"][0]["cpu"]["user"]
    assert (one_hour["span"], band["bucket_seconds"], len(band["values"])) == (
        "1h",
        60,
        60,
    )
    assert (await client.get(f"{API}/hosts", params={"span": "2h"})).status_code == 422


async def test_today_cache_hit_percent_is_read_over_every_prompt_token(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    reader.answer(
        core.Q_CACHE,
        answer_once(
            [
                {
                    "model": "claude-opus-5-5",
                    "tier": "short",
                    "input": 100,
                    "read": 600,
                    "w5": 200,
                    "w1": 100,
                },
                {
                    "model": "claude-mystery-1",
                    "tier": "short",
                    "input": 0,
                    "read": 0,
                    "w5": 0,
                    "w1": 0,
                },
            ]
        ),
    )
    await core.usage_core_service.read_now()
    data = await _data(client, "today")
    opus, mystery = data["cache"]
    assert opus["model"] == "claude-opus-5-5"
    assert opus["hit_percent"] == 60.0 and opus["saved_usd"] is not None
    assert (opus["input"], opus["read"], opus["write_5m"], opus["write_1h"]) == (
        100,
        600,
        200,
        100,
    )
    # No prompt tokens: no hit rate (null, never 0); no prices: nothing saved.
    assert (mystery["hit_percent"], mystery["saved_usd"]) == (None, None)
    total = data["cache_total"]
    assert (total["input"], total["read"], total["write_5m"], total["write_1h"]) == (
        100,
        600,
        200,
        100,
    )
    assert total["hit_percent"] == 60.0 and total["saved_usd"] == opus["saved_usd"]
    assert "model" not in total
    assert set(data) >= {"latency", "tools", "hooks", "code"}


async def test_today_names_a_section_it_could_not_read_null(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    def broken(_params: object) -> list[Row]:
        raise InfluxAnswerError("FluxCsvParserException")

    reader.answer(core.Q_TOOLS, broken)
    reader.answer(core.Q_HOOKS, broken)
    await core.usage_core_service.read_now()
    data = await _data(client, "today")
    assert (data["tools"], data["hooks"]) == (None, None)
    assert data["cache"] == [] and data["cache_total"] is not None


async def test_a_read_needs_a_claimed_device_s_key(client: httpx.AsyncClient) -> None:
    """No key or a wrong one is 401; an unclaimed device's own key is 403; the claimed
    device's key (the fixture's) reads."""
    anonymous = await client.get(f"{API}/overview", headers={"Authorization": ""})
    assert anonymous.status_code == 401
    wrong = await client.get(
        f"{API}/overview", headers={"Authorization": "Bearer ltd_" + "x" * 43}
    )
    assert wrong.status_code == 401
    unclaimed = await client.post(
        "/api/v1/devices/register",
        json={
            "mac_address": "70:B8:F6:0D:7E:58",
            "hardware_model": "d1001",
            "firmware_version": "test",
        },
    )
    key = unclaimed.json()["data"]["api_key"]
    refused = await client.get(
        f"{API}/overview", headers={"Authorization": f"Bearer {key}"}
    )
    assert refused.status_code == 403
    assert (await client.get(f"{API}/overview")).status_code == 200


async def test_with_no_board_the_read_is_503_with_retry_after(
    reader: FakeReader, monkeypatch: pytest.MonkeyPatch, db: AsyncSession
) -> None:
    reader.error = ConnectionError("InfluxDB is down")
    monkeypatch.setattr(core, "utc_now", lambda: datetime(2026, 11, 20, 22, tzinfo=UTC))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        key = await claimed_device_key(c, db)
        answer = await c.get(
            f"{API}/overview", headers={"Authorization": f"Bearer {key}"}
        )
    await core.usage_core_service.close()
    assert answer.status_code == 503
    assert answer.headers["Retry-After"] == "30"
    assert answer.json()["error"] == "SERVICE_UNAVAILABLE"
