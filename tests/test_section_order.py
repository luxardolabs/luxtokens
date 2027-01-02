"""A page's sections in the reader's order (section-order.js, macros/ui.html section(move=...)):
on Today, Trends and Insights, each a column marked `data-section-order`, each movable section
names itself and carries an up and a down arrow; the settings menu resets the page's order, and a
page with no such column draws no arrows."""

import re
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.core import insights_core_service as insights
from tests.canned_rows import seed
from tests.conftest import FakeReader, signed_in_client
from tests.markup import element

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as c:
        yield c


async def test_today_s_sections_carry_their_keys_and_arrows(
    client: httpx.AsyncClient, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(insights, "store", reader)
    seed(reader)
    html = (await client.get("/")).text
    keys = re.findall(
        r'<section class="section[^"]*" data-section="([a-z]+)"[^>]*>', html
    )
    # The canned board has no alert: the other six, in the page's order.
    assert keys == ["hosts", "share", "active", "by", "detail", "requests"]
    for title in (
        "servers",
        "main vs subagent",
        "active now",
        "today by",
        "today",
        "last requests",
    ):
        assert f'aria-label="Move {title} up"' in html, title
        assert f'aria-label="Move {title} down"' in html, title
    # The header, the figures and the footer stay where they are.
    assert '<header class="top">' in html and '<footer class="foot">' in html
    assert "/static/js/section-order.js" in html


SECTION_KEY = (
    r'<section class="section[^"]*" (?:id="[a-z]+" )?data-section="([a-z-]+)"[^>]*>'
)


def column(html: str) -> str:
    """The page's ordered column, named by its `data-section-order`."""
    found = re.findall(r'data-section-order="([a-z]+)"', html)
    assert len(found) == 1, found
    return found[0]


async def test_trends_sections_carry_their_keys_and_arrows(
    client: httpx.AsyncClient, reader: FakeReader
) -> None:
    seed(reader)
    html = (await client.get("/trends")).text
    assert column(html) == "trends"
    assert re.findall(SECTION_KEY, html) == ["chart", "when", "calendar"]
    assert 'aria-label="Move when up"' in html
    assert 'aria-label="Move when down"' in html
    tokens = (await client.get("/trends", params={"measure": "tokens"})).text
    keys = re.findall(SECTION_KEY, tokens)
    assert keys == [
        "chart",
        "saved",
        "per-dollar",
        "tokens-by-repo",
        "tokens-by-model",
        "tokens-by-host",
        "when",
        "calendar",
    ]
    # The figure cards stand between sections and are no section: they keep their place.
    assert tokens.count('<div class="cards">') == 2


async def test_insights_sections_carry_their_keys_and_arrows(
    client: httpx.AsyncClient, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(insights, "store", reader)
    seed(reader)
    html = (await client.get("/insights")).text
    assert column(html) == "insights"
    keys = re.findall(SECTION_KEY, html)
    for key in (
        "context",
        "compactions",
        "hooks",
        "tools",
        "speed",
        "subagents",
        "permissions",
        "compaction-kinds",
        "mcp",
        "errors",
        "skills",
        "commands",
    ):
        assert key in keys, key
    assert len(keys) == len(set(keys)), keys
    assert 'aria-label="Move slash commands down"' in html


async def test_the_settings_menu_resets_the_order(client: httpx.AsyncClient) -> None:
    html = (await client.get("/admin/")).text
    reset = element(html, "button", data_section_order_reset="")
    assert reset.text.strip() == "Reset order"
    # A page with no ordered column draws no arrows.
    assert "data-section-order=" not in html
    assert "data-section-up" not in html


def test_the_script_keeps_each_page_s_order_in_this_browser() -> None:
    script = (STATIC / "js" / "section-order.js").read_text()
    # Today's order keeps its key; every other page has one of its own.
    assert 'const ORDER_PREFIX = "luxtokens.section-order";' in script
    assert 'page === "today" ? ORDER_PREFIX : `${ORDER_PREFIX}.${page}`' in script
    assert "htmx:afterSwap" in script and "insertBefore" in script
