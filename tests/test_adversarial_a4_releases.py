"""The Releases page: Back past htmx's own history cache, the version picker's odd values, the
sign-in in front of every route, and every document as it is drawn."""

import re
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.templates import SURFACE_BADGES, render_markdown
from app.main import app
from app.services.core.change_logs_core_service import ChangeLogsCoreService
from app.services.core.release_notes_core_service import ReleaseNotesCoreService
from tests.conftest import signed_in_client
from tests.stalls import loop_held

PAGES = ("/releases", "/releases/change-logs")
FRAGMENTS = tuple(f"{page}/content" for page in PAGES)
TAB_ROW = 'aria-label="Releases"'
# What htmx 2.0.4 sends when Back reaches an address its history cache (10 pages) has dropped.
# It puts the whole answer in the page with no out-of-band swap (vendor/htmx.min.js, `Gt`).
RESTORE = {"HX-Request": "true", "HX-History-Restore-Request": "true"}


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db, raise_app_exceptions=False) as client:
        yield client


# ---- breaks ----------------------------------------------------------------------------------


@pytest.mark.parametrize("path", PAGES)
async def test_back_past_the_history_cache_draws_one_tab_row(
    admin: httpx.AsyncClient, path: str
) -> None:
    page = await admin.get(path, params={"v": "2026.12.4"}, headers=RESTORE)
    assert page.status_code == 200 and "<html" in page.text
    assert page.text.count(TAB_ROW) == 1, page.text.count(TAB_ROW)


@pytest.mark.parametrize("path", (*PAGES, *FRAGMENTS))
async def test_a_long_unknown_version_shows_the_latest_as_a_short_one_does(
    admin: httpx.AsyncClient, path: str
) -> None:
    page = await admin.get(path, params={"v": "2026.12.30-and-more-text"})
    assert page.status_code == 200, page.status_code


# ---- controls --------------------------------------------------------------------------------


@pytest.mark.parametrize("path", PAGES)
async def test_control_the_page_opened_plainly_has_one_tab_row(
    admin: httpx.AsyncClient, path: str
) -> None:
    page = await admin.get(path, params={"v": "2026.12.4"})
    assert page.text.count(TAB_ROW) == 1


@pytest.mark.parametrize("path", (*PAGES, *FRAGMENTS))
@pytest.mark.parametrize(
    "query",
    (
        "v=",
        "v=..%2f..%2fetc%2fpasswd",
        "v=%252e%252e%252f",
        "v=writing-guide",
        "v=2026.12.4%0a",
        "v=2026.12.4%00",
        "v=%ff%fe",
        "v=2026.12.04",
        "v=%E0%A5%A8026.12.4",
        "v=99999999999.9.9",
        "v=<img src=x>",
        "v=%22%3E%3Csvg%3E",
        "v=2026.12.4&v=1.1.1",
        "v[]=1",
    ),
)
async def test_control_an_odd_version_shows_the_latest_and_is_escaped(
    admin: httpx.AsyncClient, path: str, query: str
) -> None:
    page = await admin.get(f"{path}?{query}")
    latest = ReleaseNotesCoreService().list_entries()[0].version
    assert page.status_code == 200, page.text[:300]
    assert f"<h1>{latest} " in page.text
    assert "Writing Guide" not in page.text
    assert "<img src=x" not in page.text and '"><svg>' not in page.text


@pytest.mark.parametrize("method", ("GET", "HEAD", "POST"))
@pytest.mark.parametrize(
    "path",
    (*PAGES, *FRAGMENTS, "/releases/", "//releases", "/Releases", "/releases/%2e%2e/"),
)
@pytest.mark.parametrize("headers", ({}, {"HX-Request": "true"}))
async def test_control_nothing_is_read_signed_out(
    method: str, path: str, headers: dict[str, str]
) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        answer = await client.request(
            method, f"http://localhost{path}", headers=headers
        )
    assert "markdown-content" not in answer.text and "2026.12." not in answer.text
    assert answer.status_code != 200 or "HX-Redirect" in answer.headers


@pytest.mark.parametrize("service", (ReleaseNotesCoreService, ChangeLogsCoreService))
def test_control_versions_order_across_a_month_and_a_year(
    tmp_path: Path,
    service: type[ReleaseNotesCoreService] | type[ChangeLogsCoreService],
) -> None:
    order = ["2027.10.0", "2027.1.10", "2027.1.0", "2026.12.30", "2026.12.9"]
    for name in (*sorted(order), "writing-guide", "2026.12.9.bak", "2026.12"):
        (tmp_path / f"{name}.md").write_text(f"# {name}\n")
    assert [e.version for e in service(tmp_path).list_entries()] == order


def test_control_every_release_has_both_documents_and_each_draws_whole() -> None:
    notes = ReleaseNotesCoreService().list_entries()
    logs = ChangeLogsCoreService().list_entries()
    assert [e.version for e in notes] == [e.version for e in logs]
    broken: list[str] = []
    for kind, entries in (("notes", notes), ("log", logs)):
        for entry in entries:
            html = render_markdown(entry.raw_markdown)
            ids = Counter(re.findall(r' id="([^"]+)"', html))
            prose = re.sub(r"<code[^>]*>.*?</code>", "", html, flags=re.S)
            codes = re.findall(r"<code>([^<]*)</code>", html)
            where = f"{kind} {entry.version}"
            if not html.startswith(f"<h1>{entry.version} "):
                broken.append(f"{where}: title")
            if [i for i, n in ids.items() if n > 1]:
                broken.append(f"{where}: ids")
            broken += [
                f"{where}: {m}" for m in re.findall(r".{20}(?:\*\*|`).{20}", prose)
            ]
            if kind == "notes":
                broken += [f"{where}: unstyled {c}" for c in codes]
    assert not broken, "\n".join(broken)


def test_control_no_link_or_badge_carries_markup() -> None:
    html = render_markdown(
        "- [a](javascript:alert(1)) [b](data:text/html,x) ![c](javascript:x) "
        '[d](https://x.example/"onclick=1) `<b>Today</b>` <a onclick=x>e</a>'
    )
    assert not re.search(r'(?:href|src)="(?:javascript|data):', html)
    assert "<b>" not in html and "<a onclick" not in html and '"onclick' not in html
    assert set(SURFACE_BADGES) >= {"Today", "Page"}


async def test_control_a_page_does_not_hold_the_loop(admin: httpx.AsyncClient) -> None:
    async with loop_held() as held:
        assert (
            await admin.get("/releases/change-logs?v=2026.12.11")
        ).status_code == 200
    assert held.longest < 0.5, held.longest


def test_control_no_document_names_a_private_host_address_or_secret() -> None:
    """172.30.0/1.x are the compose's own networks, documented for every install."""
    private = re.compile(
        r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2,3}\b"
        r"|[\w.+-]+@[\w-]+\.[a-z]{2,}|\.(?:lan|local|internal)\b"
        r"|\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b|\bltd_\w{8,}|\bghp_\w+|\bAKIA\w+",
        re.I,
    )
    found = [
        f"{e.version}: {m}"
        for e in (
            *ReleaseNotesCoreService().list_entries(),
            *ChangeLogsCoreService().list_entries(),
        )
        for m in private.findall(e.raw_markdown)
        if not m.startswith(("172.30.0.", "172.30.1.")) and m != ".local"
    ]
    assert not found, found
