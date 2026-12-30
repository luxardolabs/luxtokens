"""Adversarial probes of the pages' shell and the stack: the macro library, the one navigation registry and the
compose file's own database address. A `control` passes; the others state what should hold."""

import re
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.web.templates import templates
from tests.conftest import signed_in_client
from tests.markup import elements, links

ROOT = Path(__file__).resolve().parent.parent
EVIL = """a"b'><img src=x onerror=alert(1)> {{7*7}} &amp;"""


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/admin/playlists", id="control"),
        pytest.param("/account/password", id="password"),
    ],
)
async def test_every_page_with_the_admin_tabs_marks_admin_in_the_top_bar(
    admin: httpx.AsyncClient, path: str
) -> None:
    page = (await admin.get(path)).text
    assert links(page, "Admin"), "the page draws the admin's tabs"
    assert [a.label for a in links(page, "Pages") if a.active] == ["Admin"]


def _url_for(password: str) -> str:
    """The app's DATABASE__URL as compose.yml builds it from POSTGRES_PASSWORD."""
    found = re.search(r'&database-url "([^"]+)"', (ROOT / "compose.yml").read_text())
    assert found
    return re.sub(r"\$\{POSTGRES_PASSWORD[^}]*\}", lambda _: password, found[1])


GUIDES = sorted((ROOT / "docs").rglob("*.md"))
SAFE = "letters, digits, `-`, `_`, `.` and `~`"


def test_no_guide_has_a_password_encoded_for_a_url() -> None:
    """compose writes POSTGRES_PASSWORD as it is into the database and into the app's URL, so an
    encoded one is two passwords. The guides name the characters that need no encoding."""
    assert make_url(_url_for("p_ss-w.rd~1")).password == "p_ss-w.rd~1"
    assert make_url(_url_for("p%40ss-word")).password == "p@ss-word"
    told = [p.name for p in GUIDES if "%40" in p.read_text()]
    assert told == []
    for name in ("installation.md", "troubleshooting.md", "upgrading.md"):
        (guide,) = (p for p in GUIDES if p.name == name)
        assert SAFE in guide.read_text(), name


def test_a_nested_list_in_a_guide_is_indented_and_a_link_underlined() -> None:
    """Tailwind's reset takes both away, and nothing else says a list's level or, but for its
    colour, a link in bold."""
    css = Path("/app/app/static/css/app.css").read_text()
    lists = r"\.markdown-content :is\(ul, ?ol\)"
    wide = re.search(lists + r"\{padding-left:40px\}", css)
    narrow = re.search(lists + r"\{padding-left:\.25rem\}", css)
    assert wide and narrow
    assert wide.start() < narrow.start()  # the phone's rule is the later one
    assert re.search(lists + r" :is\(ul, ?ol\)\{margin-top:0\}", css)
    assert re.search(r"\.markdown-content a\{text-decoration:underline\}", css)


def test_a_buttons_hidden_words_stay_inside_it() -> None:
    """An absolutely placed word hangs from the nearest positioned box: outside a table that
    scrolls sideways, that is the page, which then slides sideways on a phone."""
    css = Path("/app/app/static/css/app.css").read_text()
    rule = r":is\(button, ?a, ?summary\):has\(> ?\.sr-only\)\{position:relative\}"
    assert re.search(rule, css)


def test_a_machine_that_still_sets_prod_url_is_told_what_to_set() -> None:
    makefile = (ROOT / "Makefile").read_text()
    told = makefile.index("$(warning Makefile.local sets PROD_URL")
    assert makefile.index("\n-include Makefile.local\n") < told
    assert told < makefile.index("\nPROD_URL = $(if $(PROD_DOMAIN)")


@pytest.mark.parametrize(
    "call",
    [
        "host_toggle(evil)",
        'toggle(evil, "/panel?x=" ~ evil, true, "by")',
        "popout(evil)",
        "display_option(evil, evil, evil)",
        "theme_swatch(evil, evil)",
    ],
)
def test_a_hostile_name_stays_text_in_every_button(call: str) -> None:
    html = templates.env.from_string(
        '{% from "macros/ui.html" import host_toggle, toggle, popout, display_option,'
        " theme_swatch %}{{ " + call + " }}"
    ).render(evil=EVIL)
    assert not elements(html, "img")
    (button,) = elements(html, "button")
    assert not {a for a in button.attrs if a.startswith("on")}


async def test_production_offers_no_component_catalogue(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    control = (await admin.get("/admin/playlists")).text
    assert "Components" in {a.label for a in links(control, "Admin")}
    monkeypatch.setattr(settings, "environment", "production")
    for path, status in (("/admin/playlists", 200), ("/admin/components", 404)):
        page = await admin.get(path)
        assert page.status_code == status
        assert "/admin/components" not in page.text
