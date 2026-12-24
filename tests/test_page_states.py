"""Each page in the states its other tests leave undrawn: nothing to list, a first run, a failure,
a notice after a redirect. A template body no test draws can read a value its view never gives."""

import re
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import limiter
from app.crud import database_crud
from app.models.enum_model import DeviceStatus
from app.services.core import breakdowns_core_service as bd
from app.services.core import history_core_service as history
from app.services.core.insights_core_service import (
    InsightsCoreService,
    InsightsUnavailableError,
)
from app.services.core.release_notes_core_service import ReleaseNotesCoreService
from app.services.views import breakdowns_view_service as bd_view
from app.services.views import report_view_service as report_view
from app.services.views import trends_view_service as trends
from tests.conftest import signed_in_client
from tests.store_rows import insert, job_ran
from tests.test_admin_claim import CLAIM, VERIFY, device, register
from tests.test_admin_device import FACTORY, playlist_form
from tests.test_firmware import NEW, OLD, build
from tests.test_history_core import HistoryReader
from tests.test_insights import _ev
from tests.test_trends import NOW

OTHER_MAC = "70:B8:F6:C1:A1:02"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


@pytest.fixture
def empty_history(monkeypatch: pytest.MonkeyPatch) -> HistoryReader:
    """The history with no row at all, read at the fixed NOW."""
    reader = HistoryReader()
    monkeypatch.setattr(history, "store", reader)
    monkeypatch.setattr(bd, "store", reader)
    monkeypatch.setattr(history, "history_core_service", history.HistoryCoreService())
    monkeypatch.setattr(bd, "breakdowns_core_service", bd.BreakdownsCoreService())
    for module in (trends, bd_view, report_view, bd):
        monkeypatch.setattr(module, "utc_now", lambda: NOW)
    return reader


async def test_a_claim_lands_on_the_displays_naming_the_one_claimed(
    admin: httpx.AsyncClient,
) -> None:
    await register(admin, OTHER_MAC)  # with one display, the landing is its own page
    code = (await register(admin))["claim_code"]
    claimed = await admin.post(CLAIM, data={"claim_code": code, "name": "Desk"})
    assert claimed.status_code == 303
    page = await admin.get(claimed.headers["location"])
    assert page.status_code == 200
    assert '<p role="status" class="notice">' in page.text and "Desk" in page.text


async def test_a_display_never_seen_says_never(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    await register(admin, OTHER_MAC)
    await register(admin)
    (await device(db)).last_seen_at = None
    await db.flush()
    page = await admin.get("/admin/")
    assert '<span class="text-neutral-400">never</span>' in page.text


async def test_a_claimed_display_that_registers_again_is_told_apart(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    first = (await register(admin))["claim_code"]
    await admin.post(CLAIM, data={"claim_code": first, "name": "Desk"})
    again = (await register(admin))["claim_code"]
    assert (await device(db)).status is not DeviceStatus.UNCLAIMED
    step_two = await admin.post(VERIFY, data={"claim_code": again})
    assert step_two.status_code == 200
    assert "was claimed before and registered again" in step_two.text


async def test_only_the_newest_build_is_offered(
    admin: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "firmware_dir", str(tmp_path))
    build(tmp_path, OLD, mtime=1_800_000_000)
    build(tmp_path, NEW, mtime=1_800_000_100)
    page = (await admin.get("/admin/firmware")).text
    assert page.index(NEW) < page.index(OLD)
    assert len(re.findall(r">\s*offered\s*</span>", page)) == 1
    assert '<span class="text-neutral-400">–</span>' in page


async def test_the_usb_page_opened_over_http_asks_for_the_https_address(
    admin: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "firmware_dir", str(tmp_path))
    build(tmp_path, NEW, factory=FACTORY)
    page = await admin.get("/admin/install")
    assert page.status_code == 200
    assert "this page was opened at http://localhost" in page.text


async def test_the_playlists_after_a_delete_and_one_on_no_display(
    admin: httpx.AsyncClient,
) -> None:
    made = await admin.post("/admin/playlists", data=playlist_form(name="spare"))
    assert made.status_code == 303
    page = await admin.get("/admin/playlists?deleted=1")
    assert '<p role="status" class="notice">Deleted.</p>' in page.text
    assert '<span class="text-neutral-400">none</span>' in page.text


async def test_a_job_that_failed_is_marked(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    await job_ran(
        db,
        next_start="2026-12-23 06:00+00",
        last_success="2026-12-22 06:00+00",
        succeeded=False,
    )
    page = await admin.get("/admin/database")
    assert page.status_code == 200 and re.search(
        r"text-red-400[^>]*>\s*failed\s*</span>", page.text, re.IGNORECASE
    )


async def test_a_database_with_no_job_says_so(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def none(_db: AsyncSession) -> list[database_crud.Job]:
        return []

    monkeypatch.setattr(database_crud, "jobs", none)
    page = await admin.get("/admin/database")
    assert "No TimescaleDB job is scheduled." in page.text


async def test_breakdowns_and_a_report_with_nothing_spent(
    admin: httpx.AsyncClient, empty_history: HistoryReader
) -> None:
    breakdowns = await admin.get("/breakdowns", params={"range": "7d"})
    assert breakdowns.status_code == 200
    assert breakdowns.text.count("Nothing in this range.") == 2
    report = await admin.get("/report/2026-12")
    assert report.status_code == 200
    assert "Nothing this month." in report.text
    assert "Nothing spent this month." in report.text


async def test_a_failed_compaction_is_marked(
    admin: httpx.AsyncClient, db: AsyncSession
) -> None:
    await insert(
        db,
        _ev(
            "compaction",
            30,
            trigger="auto",
            success="false",
            pre_tokens=9,
            post_tokens="9",
        ),
    )
    page = await admin.get("/insights")
    assert page.status_code == 200
    assert re.search(r'<span class="hot">[a-z ]+ · failed</span>', page.text)


async def test_insights_with_the_store_down_says_so(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down(*_args: object, **_kwargs: object) -> None:
        raise InsightsUnavailableError("no answer")

    monkeypatch.setattr(InsightsCoreService, "read", down)
    page = await admin.get("/insights")
    assert page.status_code == 200
    assert "The usage database is not answering (no answer)" in page.text


async def test_a_server_with_no_release_notes_says_so(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ReleaseNotesCoreService, "list_entries", lambda _self: [])
    page = await admin.get("/releases")
    assert page.status_code == 200 and "No release notes yet." in page.text
