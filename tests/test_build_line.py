"""The gear menu's foot names the running build (LUXTOKENS-109, luxwx's build line): the version,
the commit and the build time, each only when the image set it."""

from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.views.layout_view_service import LayoutViewService
from app.web.templates import templates
from tests.conftest import signed_in_client


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def test_the_gear_menu_shows_the_running_build(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        templates.env.globals,
        "build",
        LayoutViewService.build_stamp(
            "2026.12.9", "4a6f5ec0a989", "2026-12-08T08:20:11Z"
        ),
    )
    page = (await admin.get("/docs")).text
    assert (
        '<p class="settings-build" title="commit 4a6f5ec0a989">'
        "v2026.12.9 &middot; 2026-12-08 08:20 UTC</p>"
    ) in page


async def test_an_unknown_commit_and_time_are_left_out(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        templates.env.globals,
        "build",
        LayoutViewService.build_stamp("dev", "unknown", "unknown"),
    )
    page = (await admin.get("/docs")).text
    assert '<p class="settings-build">vdev</p>' in page
