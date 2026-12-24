"""Flipping between Release notes and Change log keeps the version shown: each tab's link
carries the selected version (`?v=`), on the page and after the picker swaps the document (the
swap redraws the tab row out of band, so its links follow the picker)."""

import re
from collections.abc import AsyncIterator
from html import unescape

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import signed_in_client
from tests.test_releases import _versions


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


def _tab_hrefs(html: str) -> dict[str, str]:
    nav = re.search(
        r'<nav class="toggle tabs" aria-label="Releases">(.*?)</nav>', html, re.S
    )
    assert nav is not None, html[:500]
    return {
        label: unescape(href)
        for href, label in re.findall(r'href="([^"]*)"[^>]*>([^<]+)</a>', nav.group(1))
    }


def _older() -> str:
    shared = [v for v in _versions("release_notes") if v in _versions("change_logs")]
    return shared[1]  # one before the newest both tabs have


async def test_a_page_opened_on_a_version_links_the_other_tab_to_it(
    admin: httpx.AsyncClient,
) -> None:
    v = _older()
    notes = await admin.get("/releases", params={"v": v})
    assert _tab_hrefs(notes.text)["Change log"] == f"/releases/change-logs?v={v}"
    changes = await admin.get("/releases/change-logs", params={"v": v})
    assert _tab_hrefs(changes.text)["Release notes"] == f"/releases?v={v}"


async def test_the_pickers_swap_redraws_the_tabs_on_its_version(
    admin: httpx.AsyncClient,
) -> None:
    v = _older()
    swap = await admin.get(
        "/releases/content", params={"v": v}, headers={"HX-Request": "true"}
    )
    assert swap.status_code == 200
    assert 'id="release-tabs" hx-swap-oob="true"' in swap.text
    assert _tab_hrefs(swap.text)["Change log"] == f"/releases/change-logs?v={v}"


async def test_the_page_holds_the_tab_row_the_swap_replaces(
    admin: httpx.AsyncClient,
) -> None:
    page = await admin.get("/releases")
    assert '<div id="release-tabs">' in page.text
    assert "hx-swap-oob" not in page.text  # only a swap redraws it out of band
    # No version chosen: the tabs open each one's newest.
    assert _tab_hrefs(page.text)["Change log"] == "/releases/change-logs"
