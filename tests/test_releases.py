"""The Releases page (LUXTOKENS-64, bb-boutique's): one page behind the sign-in, two tabs
(release notes from app/release_notes/, change log from app/change_logs/), a version picker that
swaps the document in place, reached from the gear menu, with the release notes' surfaces drawn
as badges."""

import re
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.templates import SURFACE_BADGES, render_markdown
from app.main import app
from app.services.core.release_notes_core_service import ReleaseNotesCoreService
from tests.conftest import signed_in_client
from tests.markup import Link, links

APP_DIR = Path(__file__).resolve().parent.parent / "app"
VERSION = (APP_DIR.parent / "VERSION").read_text().strip()


def _versions(folder: str) -> list[str]:
    found = [p.stem for p in (APP_DIR / folder).glob("*.md") if p.stem[0].isdigit()]
    return sorted(
        found, key=lambda v: tuple(int(x) for x in v.split(".")), reverse=True
    )


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


async def test_releases_opens_on_the_latest_notes_with_both_tabs_and_badges(
    admin: httpx.AsyncClient,
) -> None:
    page = await admin.get("/releases")
    assert page.status_code == 200
    latest = _versions("release_notes")[0]
    assert latest == VERSION
    assert f"<h1>{latest} " in page.text  # the latest notes' own title
    assert Link("Release notes", "/releases", True) in links(page.text, "Releases")
    assert 'href="/releases/change-logs"' in page.text
    for version in _versions("release_notes"):
        assert f'<option value="{version}"' in page.text, version
    assert re.search(r'<code class="badge-[a-z]+">', page.text)


async def test_the_change_log_tab_shows_the_technical_log(
    admin: httpx.AsyncClient,
) -> None:
    page = await admin.get("/releases/change-logs?v=2026.12.4")
    assert page.status_code == 200
    assert "<h1>2026.12.4 " in page.text
    assert "Deploy runbook" in page.text
    assert Link("Change log", "/releases/change-logs?v=2026.12.4", True) in links(
        page.text, "Releases"
    )


async def test_the_picker_swaps_the_document_and_pushes_its_url(
    admin: httpx.AsyncClient,
) -> None:
    page = (await admin.get("/releases")).text
    assert 'hx-get="/releases/content"' in page
    part = await admin.get("/releases/content?v=2026.12.4")
    assert part.status_code == 200
    assert "<h1>2026.12.4 " in part.text and "<html" not in part.text
    assert part.headers["HX-Push-Url"] == "/releases?v=2026.12.4"
    changes = await admin.get("/releases/change-logs/content?v=2026.12.4")
    assert changes.headers["HX-Push-Url"] == "/releases/change-logs?v=2026.12.4"


async def test_older_and_newer_buttons_step_through_the_versions(
    admin: httpx.AsyncClient,
) -> None:
    """◀ Older and Newer ▶ either side of the dropdown each load the next version along, and
    the one at an end of the list is disabled."""
    versions = _versions("release_notes")
    middle = versions[1]
    part = (await admin.get("/releases/content", params={"v": middle})).text
    assert f'hx-get="/releases/content?v={versions[2]}"' in part
    assert f'hx-get="/releases/content?v={versions[0]}"' in part
    assert f'<option value="{middle}" selected' in part
    newest = (await admin.get("/releases")).text
    assert "This is the newest release" in newest
    assert f'hx-get="/releases/content?v={versions[1]}"' in newest
    oldest = (await admin.get("/releases", params={"v": versions[-1]})).text
    assert "This is the oldest release" in oldest
    changes = (await admin.get("/releases/change-logs/content?v=2026.12.4")).text
    assert 'hx-get="/releases/change-logs/content?v=2026.12.3"' in changes


async def test_an_unknown_version_shows_the_latest_under_a_notice(
    admin: httpx.AsyncClient,
) -> None:
    for asked in ("1999.1.1", "writing-guide", "../../VERSION"):
        page = await admin.get("/releases", params={"v": asked})
        assert page.status_code == 200, asked
        assert f"Release {asked} not found" in page.text.replace("&#39;", "'"), asked
        assert f"<h1>{VERSION} " in page.text, asked


async def test_the_gear_menu_links_releases_and_the_top_bar_does_not(
    admin: httpx.AsyncClient,
) -> None:
    page = (await admin.get("/")).text
    assert Link("Releases", "/releases", False) in links(page, "About luxtokens")
    assert "/releases" not in {a.url for a in links(page, "Pages")}


async def test_the_pages_need_the_sign_in() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        for path in ("/releases", "/releases/change-logs/content?v=2026.12.4"):
            answer = await client.get(path)
            assert answer.status_code in (302, 303), path
            assert "/login" in answer.headers["location"]


def test_registered_surfaces_are_badges_and_raw_html_is_text() -> None:
    html = render_markdown("- **New** `Display` `Unknown` — <script>alert(1)</script>")
    assert f'<code class="{SURFACE_BADGES["Display"]}">Display</code>' in html
    assert "<code>Unknown</code>" in html
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_versions_sort_by_number_and_the_writing_guide_is_not_one(
    tmp_path: Path,
) -> None:
    for name in ("2026.12.9.md", "2026.12.10.md", "2026.11.0.md", "writing-guide.md"):
        (tmp_path / name).write_text(f"# {name}\n")
    service = ReleaseNotesCoreService(tmp_path)
    assert [e.version for e in service.list_entries()] == [
        "2026.12.10",
        "2026.12.9",
        "2026.11.0",
    ]
    assert service.get_entry("writing-guide") is None
