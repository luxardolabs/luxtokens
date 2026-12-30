"""Today's live reads: readiness beside a viewer who comes back and at midnight, how old a failed day
query's kept figures can get, each query keeping its own, the checks' reads when a display and a
page ask in turn, callers of a kept read that go away, and the edit page gone back to. Each has a
control."""

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.influx_client import Row
from app.models.enum_model import BreakdownDimension
from app.schemas.usage_schema import Kept
from app.services.core import insights_core_service as insights
from app.services.core import usage_core_service as core
from app.services.core.insights_core_service import InsightsCoreService
from app.services.core.kept_read_core_service import KeptReadCoreService
from app.services.core.usage_store_core_service import StoreRead
from tests.conftest import (
    FakeReader,
    board_windows,
    serve_reads,
    signed_in_client,
    store_down,
)
from tests.test_admin_device import display

svc = core.usage_core_service
REPO = BreakdownDimension.REPO
NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)  # 14:00 in Chicago


@pytest.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    InsightsCoreService.forget()
    async with signed_in_client(db, raise_app_exceptions=False) as c:
        yield c
    InsightsCoreService.forget()


# --- readiness while a healthy store is being read ---------------------------------------------


class Slow(FakeReader):
    """Every read is right and takes `store_s`."""

    store_s = 0.0

    async def query(
        self, query: str | StoreRead, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        await asyncio.sleep(self.store_s)
        return await super().query(query, params)


@pytest.mark.parametrize("viewer", [False, True], ids=["control-idle", "viewer-back"])
async def test_a_viewer_coming_back_does_not_make_a_healthy_app_unready(
    reader: FakeReader,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    viewer: bool,
) -> None:
    """Idle for 5 minutes, the store and InfluxDB well; the healthcheck asks 50 ms after the page
    does, while the cycle that page woke (0.4 s) runs."""
    fake = Slow()
    serve_reads(monkeypatch, fake)
    board_windows(monkeypatch, 15.0, 120.0)
    svc.start_keeping_warm()
    first = svc._first_done
    assert first is not None
    await first.wait()
    assert (await client.get("/health/ready")).status_code == 200
    held = svc._board
    assert held is not None
    monkeypatch.setattr(svc, "_board", held._replace(began=held.began - 300))
    fake.store_s = 0.4
    page = asyncio.create_task(client.get("/panel")) if viewer else None
    await asyncio.sleep(0.05)
    ready = (await client.get("/health/ready")).status_code
    if page is not None:
        assert 'live-word">live<' in (await page).text
    await svc.close()
    assert ready == 200


@pytest.mark.parametrize("midnight", [False, True], ids=["control", "midnight"])
async def test_midnight_does_not_make_a_healthy_viewed_app_unready(
    reader: FakeReader,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    midnight: bool,
) -> None:
    """The page is being viewed; the probe comes while the new day's first cycle runs, the board
    held being seconds old."""
    fake = Slow()
    serve_reads(monkeypatch, fake)
    board_windows(monkeypatch, 15.0, 120.0)
    assert 'live-word">live<' in (await client.get("/panel")).text
    held = svc._board
    assert held is not None
    if midnight:
        yesterday = held.day - timedelta(days=1)
        monkeypatch.setattr(svc, "_board", held._replace(day=yesterday))
    fake.store_s = 0.4
    svc._wake_loop()
    await asyncio.sleep(0.05)
    ready = (await client.get("/health/ready")).status_code
    await svc.close()
    assert ready == 200


async def test_a_store_too_slow_for_the_viewer_who_came_back_is_not_ready(
    reader: FakeReader, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Time scaled: BOARD_MAX_S is 0.3 s. The viewer's cycle is still running past it."""
    fake = Slow()
    serve_reads(monkeypatch, fake)
    board_windows(monkeypatch, 3600.0, 0.3)
    svc.start_keeping_warm()
    first = svc._first_done
    assert first is not None
    await first.wait()
    held = svc._board
    assert held is not None
    monkeypatch.setattr(svc, "_board", held._replace(began=held.began - 300))
    fake.store_s = 5.0
    svc._seen()
    soon = (await client.get("/health/ready")).status_code
    await asyncio.sleep(0.4)
    late = (await client.get("/health/ready")).status_code
    await svc.close()
    assert (soon, late) == (200, 503)


# --- how long a failed query's earlier figures stand -------------------------------------------


def _down(_: Mapping[str, object]) -> list[Row]:
    raise store_down()


TOOL = {
    "tool": "Bash",
    "decided": 1,
    "rejected": 0,
    "ran": 1,
    "failed": 0,
    "ms": 10,
    "slowest": 10,
}


@pytest.mark.parametrize("second", [5, 9], ids=["control-at-5-min", "at-9-min"])
async def test_kept_figures_are_never_shown_past_ten_minutes(
    reader: FakeReader, second: int
) -> None:
    """docs/HOSTING.md: "keeps its last good figures until they are 10 minutes old, then shows
    unavailable". The day is read, then nobody looks until minute `second`, when the tools' query
    fails, once."""
    reader.answer(core.Q_TOOLS, [TOOL])
    await svc.snapshot(REPO, now=NOW)
    reader.answer(core.Q_TOOLS, _down)
    shown = {}
    for minute in (second, second + 0.5, 10.5, 12, 13.5):
        snap, stale = await svc.snapshot(REPO, now=NOW + timedelta(minutes=minute))
        await asyncio.sleep(0.02)
        assert not stale
        shown[minute] = snap.tools is not None
    old = [m for m, there in shown.items() if there and m >= 10]
    assert not old, f"tools read at minute 0 still shown, unmarked, at minutes {old}"


@pytest.mark.parametrize(
    "tools_failed", [False, True], ids=["control", "tools-failed-before"]
)
async def test_a_query_keeps_its_own_last_figures_whatever_another_did(
    reader: FakeReader, tools_failed: bool
) -> None:
    """The cache's query is read at minute 5 and fails at minute 10.2: its figures are 5 minutes
    old. With `tools_failed` the tools' query, another one, failed at minute 5."""
    reader.answer(core.Q_TOOLS, [TOOL])
    await svc.snapshot(REPO, now=NOW)
    if tools_failed:
        reader.answer(core.Q_TOOLS, _down)
    await svc.snapshot(REPO, now=NOW + timedelta(minutes=5))
    await asyncio.sleep(0.02)
    reader.answer(core.Q_TOOLS, [TOOL])
    reader.answer(core.Q_CACHE, _down)
    late = NOW + timedelta(minutes=10, seconds=12)
    await svc.snapshot(REPO, now=late)
    await asyncio.sleep(0.02)
    snap, _ = await svc.snapshot(REPO, now=late + timedelta(seconds=15))
    assert snap.tools is not None
    assert snap.cache is not None, "cache figures read 5 minutes ago are 'unavailable'"


async def test_a_failed_query_logs_what_its_sections_show(
    reader: FakeReader, caplog: pytest.LogCaptureFixture
) -> None:
    reader.answer(core.Q_TOOLS, [TOOL])
    await svc.snapshot(REPO, now=NOW)
    reader.answer(core.Q_TOOLS, _down)
    with caplog.at_level(logging.WARNING, logger=core.logger.name):
        for minutes in (6, 12):
            await svc.snapshot(REPO, now=NOW + timedelta(minutes=minutes))
            await asyncio.sleep(0.02)
    said = [m for m in caplog.messages if m.startswith("tools query failed")]
    assert [m.partition("its sections show ")[2] for m in said] == [
        "what it last read",
        "unavailable",
    ]


# --- the checks' one read a minute, a display and a page asking ---------------------------------


@pytest.mark.parametrize("display_too", [False, True], ids=["control", "display-too"])
async def test_a_display_and_a_page_share_the_checks_read(
    monkeypatch: pytest.MonkeyPatch, display_too: bool
) -> None:
    """A page asks as of its board's read time, 10 s before a display's now. The board stays
    where it is, as it does while its base cannot be read."""
    sent: list[str] = []

    class Store:
        async def query(
            self, read: StoreRead, params: Mapping[str, object] | None = None
        ) -> list[Row]:
            sent.append(read.name)
            return []

    monkeypatch.setattr(insights, "store", Store())
    InsightsCoreService.forget()
    for i in range(3):
        if display_too:
            await InsightsCoreService.today(NOW + timedelta(seconds=61 * i))
        await InsightsCoreService.today(NOW - timedelta(seconds=10))
    InsightsCoreService.forget()
    reads = sent.count(insights.TODAY_TIMINGS.name)
    # Three display reads a minute apart are due; the page needs none of its own past the first.
    assert reads <= 4, f"{reads} reads for 3 minutes"


# --- callers of a kept read that go away ---------------------------------------------


async def test_control_a_cancelled_caller_neither_stops_nor_swallows() -> None:
    kept: KeptReadCoreService[str, int] = KeptReadCoreService(timedelta(minutes=1))
    go = asyncio.Event()
    begun = 0

    async def read() -> int:
        nonlocal begun
        begun += 1
        await go.wait()
        return 7

    gone, stays = (asyncio.create_task(kept.get("k", NOW, read)) for _ in range(2))
    await asyncio.sleep(0.01)
    gone.cancel()
    with pytest.raises(asyncio.CancelledError):
        await gone
    go.set()
    assert await stays == Kept(NOW, 7) and begun == 1
    assert not kept._running


async def test_an_answer_newer_than_the_caller_is_read_again_after_its_time() -> None:
    """A clock 20 minutes fast that stepped back does not freeze what was read before the step."""
    kept: KeptReadCoreService[str, int] = KeptReadCoreService(timedelta(seconds=0.2))
    reads = iter((1, 2))

    async def read() -> int:
        return next(reads)

    fast = NOW + timedelta(minutes=20)
    assert await kept.get("k", fast, read) == Kept(fast, 1)
    assert await kept.get("k", NOW, read) == Kept(fast, 1)
    await asyncio.sleep(0.25)
    assert await kept.get("k", NOW, read) == Kept(NOW, 2)


async def test_control_a_new_day_starts_with_nothing_and_holds_one_entry() -> None:
    kept: KeptReadCoreService[str, int] = KeptReadCoreService(timedelta(minutes=1))
    go = asyncio.Event()

    async def old() -> int:
        await go.wait()
        return 1

    async def fails() -> int:
        raise store_down()

    slow = asyncio.create_task(kept.get("monday", NOW, old))
    await asyncio.sleep(0.01)
    assert await kept.get("tuesday", NOW, fails) is None
    go.set()
    assert await slow == Kept(NOW, 1)
    assert await kept.get("tuesday", NOW, fails) is None
    assert list(kept._entries) == ["tuesday"]


# --- the edit page the browser's Back fetches again -------------------------------------------


async def test_back_does_not_put_an_old_value_into_a_freshly_drawn_edit_form(
    db: AsyncSession, client: httpx.AsyncClient
) -> None:
    """The page is `no-store`, so Back fetches it: the hidden fields say what is saved now, and
    Chromium and WebKit then put back what was typed before, unless the form says autocomplete
    off. A save of another field would write that too."""
    client.base_url = httpx.URL("https://localhost")
    device_id, _ = await display(client, db)
    page = await client.get(f"/admin/devices/{device_id}/edit")
    assert page.headers["cache-control"] == "no-store"
    forms = [
        tag
        for tag in re.findall(r"<form[^>]*>", page.text)
        if f"/admin/devices/{device_id}" in tag
    ]
    assert len(forms) == 1
    assert 'autocomplete="off"' in forms[0], forms[0]
