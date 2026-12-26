"""Fourth audit, slice docs: the Docs page's paths, sign-in, rendering, and what its guides say
against the code. Each test names what it holds; the controls sit beside the attacks."""

import re
from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.templates import render_markdown
from app.main import app
from app.services.core import device_core_service
from app.services.core import usage_core_service as usage
from app.services.core.docs_core_service import DOCS_DIR, GUIDES, link_target
from tests.conftest import NOW, FakeReader, signed_in_client


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


def _guide(filename: str) -> str:
    return (DOCS_DIR / filename).read_text(encoding="utf-8")


# ── paths ────────────────────────────────────────────────────────────────────────────────────


async def test_control_a_short_unknown_guide_or_picture_is_not_found(
    admin: httpx.AsyncClient,
) -> None:
    for path in ("/docs/nope", "/docs/images/nope.webp"):
        assert (await admin.get(path)).status_code == 404, path


@pytest.mark.parametrize(
    "path", ["/docs/" + "a" * 21, "/docs/images/" + "a" * 101 + ".webp"]
)
async def test_a_long_unknown_name_is_not_found_too(
    admin: httpx.AsyncClient, path: str
) -> None:
    """docs_router: "anything else is not found"."""
    answer = await admin.get(path)
    assert answer.status_code == 404, answer.text[:200]


@pytest.mark.parametrize(
    "name",
    [
        "../../VERSION",
        "%2e%2e/%2e%2e/app/main.py",
        "..%2F..%2Fapp%2Fmain.py",
        "%252e%252e%252fREADME.md",
        "web/../web/today.webp",
        "web//today.webp",
        "web%5Ctoday.webp",
        "web/today.webp%00",
        "web/today.webp%00.png",
        "WEB/today.webp",
        "web/TODAY.WEBP",
        "/app/docs/images/web/today.webp",
        "",
        ".",
    ],
)
async def test_no_other_spelling_reaches_a_file(
    admin: httpx.AsyncClient, name: str
) -> None:
    answer = await admin.get(f"/docs/images/{name}", follow_redirects=False)
    # httpx folds plain dot segments, so those may name the real picture or another route.
    if str(answer.request.url.path) == "/docs/images/web/today.webp":
        assert answer.status_code == 200
    else:
        assert answer.status_code in (404, 307), answer.status_code


async def test_every_docs_address_needs_the_sign_in() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost"
    ) as client:
        for path in (
            "/docs",
            "/docs/",
            "//docs",
            "/docs/api",
            "/docs%2Fapi",
            "/DOCS",
            "/docs/images/web/today.webp",
            "/docs/images/../../static/../docs/api",
            "/static/..%2fdocs/api",
            "/docs/oauth2-redirect",
            "/redoc",
            "/openapi.json",
        ):
            answer = await client.get(path)
            assert answer.status_code in (302, 303, 400, 401, 404), path
            assert "markdown-content" not in answer.text, path
            assert not answer.headers.get("content-type", "").startswith("image/"), path


async def test_pictures_carry_the_security_headers(admin: httpx.AsyncClient) -> None:
    answer = await admin.get("/docs/images/web/today.webp")
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["cache-control"] == "no-store"


# ── rendering ────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "written",
    [
        "[x](javascript:alert(1))",
        "[x](JaVaScRiPt:alert(1))",
        "[x](java&#x73;cript:alert(1))",
        "[x](data:text/html,<script>alert(1)</script>)",
        "[x](vbscript:x)",
        "[x](./javascript:alert(1))",
        "[x][r]\n\n[r]: javascript:alert(1)",
        "<javascript:alert(1)>",
        "![x](javascript:alert(1))",
    ],
)
def test_no_link_becomes_a_script(written: str) -> None:
    guide = GUIDES[0]

    def link(href: str) -> str:
        named, rest = link_target(guide, href)
        return rest if named is None else "/docs/" + named.slug + rest

    html = render_markdown(written, link)
    for address in re.findall(r'(?:href|src)="([^"]*)"', html):
        assert address.startswith("https://github.com/"), html


# ── the guides against the code ──────────────────────────────────────────────────────────────


def _queries() -> list[str]:
    return re.findall(r"```sql\n(.*?)```", _guide("architecture/database.md"), re.S)


async def test_the_database_guides_queries_run(db: AsyncSession) -> None:
    queries = _queries()
    assert len(queries) == 3
    for query in queries:
        await db.execute(text(query.strip().rstrip(";").replace(":", r"\:")))


async def test_the_database_guides_tables_and_columns_exist(db: AsyncSession) -> None:
    guide = _guide("architecture/database.md")
    metric = guide.split("### claude_metric", 1)[1].split("A value is", 1)[0]
    columns = {
        name
        for row in re.findall(r"^\| (`.*?) +\|", metric, re.M)
        for name in re.findall(r"`(\w+)`", row)
    }
    assert "series_key" in columns
    await db.execute(text(f"SELECT {', '.join(sorted(columns))} FROM claude_metric"))
    tables = re.findall(r"^\| `(\w+)` ", guide.split("## Everything else", 1)[1], re.M)
    assert "users" in tables
    for table in tables:
        await db.execute(text(f"SELECT 1 FROM {table} LIMIT 1"))


async def test_a_host_the_app_does_not_answer_for_is_400() -> None:
    """reverse-proxy.md, "Check it"."""
    transport = httpx.ASGITransport(app=app, client=("172.30.1.2", 1))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://other.example.net"
    ) as client:
        assert (await client.get("/health/live")).status_code == 400


def test_the_guides_give_the_reports_window() -> None:
    assert timedelta(hours=1) == device_core_service.READINGS_SINCE
    assert "**Reports, the last hour**" in _guide("ADMIN.md")
    assert "last hour's reports" in _guide("API.md")


async def _day_reads(reader: FakeReader, after: timedelta) -> int:
    """How many day reads two views of Today `after` apart make."""
    service = usage.usage_core_service
    start = NOW.replace(hour=6, minute=0)
    await service._day_rows(start, NOW)
    first = len(reader.sent)
    assert first
    await service._day_rows(start, NOW + after)
    running = service._day_read
    if running is not None:
        await running[1]
    return len(reader.sent) - first


async def test_control_the_day_figures_are_read_again_after_five_minutes(
    reader: FakeReader,
) -> None:
    assert await _day_reads(reader, timedelta(minutes=5, seconds=1)) > 0


async def test_todays_figures_are_as_fresh_as_the_guide_says(
    reader: FakeReader,
) -> None:
    """figures.md, "How fresh it is": Today reads again every 15 seconds, but its cache, speed,
    tools and hooks figures every 5 minutes."""
    row = re.search(r"^\| Today +\| (.*?) *\|$", _guide("reference/figures.md"), re.M)
    assert row
    assert "every 15 seconds while someone is looking" in row.group(1)
    assert "cache, speed, tools and hooks figures every 5 minutes" in row.group(1)
    assert timedelta(minutes=5) == usage.DAY_TTL
    assert await _day_reads(reader, timedelta(minutes=4)) == 0


def test_the_public_guides_name_no_private_repository() -> None:
    """A reader outside cannot open luxcapital's docs/DESIGN.md or its tests."""
    for guide in GUIDES:
        found = re.findall(r"luxcapital|luxwx|bb-boutique", _guide(guide.filename))
        assert not found, (guide.filename, found)
