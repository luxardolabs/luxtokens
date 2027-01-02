"""The Docs page: every guide in docs/ rendered in the app behind the sign-in, grouped in sections,
the markdown escaped, reached from the gear menu's foot. The guides link to each other by relative
path, and every such link and its anchor must work on the page and in the repository. Their pictures
are served from docs/images/ and nowhere else."""

import re
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import InfluxSettings, Settings
from app.core.templates import markdown_outline, render_markdown
from app.main import app
from app.services.core.docs_core_service import (
    DOCS_DIR,
    GUIDES,
    REPOSITORY,
    SECTIONS,
    DocsCoreService,
    image_name,
    link_target,
)
from tests.conftest import signed_in_client
from tests.markup import Link, links

ROOT = DOCS_DIR.parent
# Each guide's page and file.
PAGES = {f"/docs/{g.slug}".rstrip("/"): g.filename for g in GUIDES}
# Guides kept out of the app: they are for whoever changes the code, and are linked to on GitHub.
NOT_SHOWN = "adrs"


def _links(filename: str) -> list[str]:
    """Every link's address in a guide, as the renderer reads it."""
    found: list[str] = []

    def keep(href: str) -> str:
        found.append(href)
        return href

    render_markdown((DOCS_DIR / filename).read_text(encoding="utf-8"), keep)
    return found


def _images(path: Path) -> list[str]:
    """Every picture's address in a markdown file, as the renderer reads it."""
    found: list[str] = []

    def keep(src: str) -> str:
        found.append(src)
        return src

    render_markdown(path.read_text(encoding="utf-8"), None, keep)
    return found


def _anchors(path: Path) -> set[str]:
    return {h.id for h in markdown_outline(path.read_text(encoding="utf-8"))}


@pytest_asyncio.fixture
async def admin(db: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async with signed_in_client(db) as client:
        yield client


def _title(markdown: str) -> str:
    return markdown.splitlines()[0].removeprefix("# ").strip()


@pytest.mark.parametrize(("path", "filename"), PAGES.items())
async def test_each_guide_is_a_tab_drawn_from_its_file(
    admin: httpx.AsyncClient, path: str, filename: str
) -> None:
    text = (DocsCoreService().folder / filename).read_text(encoding="utf-8")
    page = await admin.get(path)
    assert page.status_code == 200
    assert f"<h1>{_title(text)}</h1>" in page.text
    shown = next(s for s in SECTIONS if filename in {g.filename for g in s.guides})
    assert [a.url for a in links(page.text, shown.label) if a.active] == [path]
    assert [a.label for a in links(page.text, "Docs") if a.active] == [shown.label]
    for guide in shown.guides:
        assert f'href="{f"/docs/{guide.slug}".rstrip("/")}"' in page.text, guide
    for section in SECTIONS:
        first = f"/docs/{section.guides[0].slug}".rstrip("/")
        assert f'href="{first}"' in page.text, section.label


def test_every_guide_in_docs_is_in_the_app_and_in_the_index() -> None:
    files = {
        p.relative_to(DOCS_DIR).as_posix()
        for p in DOCS_DIR.rglob("*.md")
        if p.relative_to(DOCS_DIR).parts[0] != NOT_SHOWN
    }
    assert files == {g.filename for g in GUIDES}
    assert len({g.slug for g in GUIDES}) == len(GUIDES)
    assert files - {"README.md"} <= set(_links("README.md"))


@pytest.mark.parametrize("filename", [g.filename for g in GUIDES])
def test_every_link_in_a_guide_leads_to_a_file_and_a_heading(filename: str) -> None:
    here = DOCS_DIR / filename
    for href in _links(filename):
        if "://" in href:
            continue
        path, _, anchor = href.partition("#")
        target = (here.parent / path).resolve() if path else here
        assert target.is_relative_to(ROOT), href
        assert target.exists(), href
        if anchor:
            assert anchor in _anchors(target), href


@pytest.mark.parametrize(("path", "filename"), PAGES.items())
async def test_the_page_turns_a_guides_links_into_pages_that_answer(
    admin: httpx.AsyncClient, path: str, filename: str
) -> None:
    html = (await admin.get(path)).text
    article = html[html.index("<article") : html.index("</article>")]
    ids = set(re.findall(r'id="([^"]+)"', article))
    for href in re.findall(r'href="([^"]+)"', article):
        if href.startswith("#"):
            assert href[1:] in ids, href
        elif not href.startswith("https://"):
            assert href.partition("#")[0] in PAGES, href


def test_a_link_leads_to_the_guide_it_names_or_to_the_repository() -> None:
    quickstart = next(g for g in GUIDES if g.slug == "quickstart")
    admin_guide = next(g for g in GUIDES if g.slug == "admin")
    assert link_target(quickstart, "../ADMIN.md#signing-in") == (
        admin_guide,
        "#signing-in",
    )
    assert link_target(admin_guide, "../LICENSE") == (None, f"{REPOSITORY}/LICENSE")
    assert link_target(admin_guide, "adrs/") == (None, f"{REPOSITORY}/docs/adrs")
    for left in ("#here", "https://example.net/x.md", "mailto:a@example.net"):
        assert link_target(admin_guide, left) == (None, left)


def test_the_settings_guide_names_every_setting() -> None:
    text = (DOCS_DIR / "reference/settings.md").read_text(encoding="utf-8")
    named = set(re.findall(r"`([A-Z][A-Z0-9_]+)`", text))
    groups = {"influx": InfluxSettings}
    for name, field in Settings.model_fields.items():
        group = groups.get(name) or field.annotation
        inner = getattr(group, "model_fields", None)
        wanted = (
            [f"{name}__{key}".upper() for key in inner] if inner else [name.upper()]
        )
        for setting in wanted:
            assert setting in named, setting
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for setting in re.findall(r"^([A-Z][A-Z0-9_]+)=", example, re.M):
        # The backup of our own production is offered to nobody (docs/HOSTING.md).
        ours = setting.startswith(("BACKUP_", "S3_"))
        assert (setting in named) is not ours, setting


def test_the_public_guides_name_no_make_target_or_dev_lane() -> None:
    """Whoever runs the published images has no Makefile, dev stack or registry of ours."""
    # Read by whoever changes the code or builds on the API, from a checkout.
    ours = {"HOSTING.md", "DESIGN.md", "API.md", "architecture/overview.md"}
    for guide in GUIDES:
        if guide.filename not in ours:
            text = (DOCS_DIR / guide.filename).read_text(encoding="utf-8")
            found = re.findall(
                r"`make [a-z-]+|devhost|\.env\.(?:dev|prod)|FLEET-", text
            )
            assert not found, (guide.filename, found)


async def test_an_unknown_guide_is_not_found(admin: httpx.AsyncClient) -> None:
    for slug in ("nope", "..%2FVERSION", "adrs"):
        assert (await admin.get(f"/docs/{slug}")).status_code == 404, slug


async def test_markup_in_a_guide_is_escaped(
    admin: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "README.md").write_text("# Admin guide\n\n<script>alert(1)</script>\n")
    monkeypatch.setattr(
        "app.services.views.docs_view_service.DocsCoreService",
        lambda: DocsCoreService(folder=tmp_path),
    )
    page = await admin.get("/docs")
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;" in page.text


async def test_the_gear_menu_links_the_docs(admin: httpx.AsyncClient) -> None:
    # Every page's shell draws the gear menu; the Releases page's is read here.
    page = await admin.get("/releases")
    assert Link("Docs", "/docs", False) in links(page.text, "About luxtokens")


async def test_the_docs_are_behind_the_sign_in() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost"
    ) as client:
        for path in PAGES:
            response = await client.get(path)
            assert response.status_code in (302, 303), path
            assert "/login" in response.headers["location"]


@pytest.mark.parametrize(("path", "filename"), PAGES.items())
async def test_every_section_has_a_link_in_the_sticky_contents(
    admin: httpx.AsyncClient, path: str, filename: str
) -> None:
    text = (DocsCoreService().folder / filename).read_text(encoding="utf-8")
    headings = [line for line in text.splitlines() if line.startswith(("## ", "### "))]
    page = (await admin.get(path)).text
    contents = links(page, "On this page")
    assert contents, "the page has no contents bar"
    targets = [a.url.removeprefix("#") for a in contents]
    assert len(targets) == len(headings) + 1  # every heading, and Top
    assert len(set(targets)) == len(targets)
    for target in targets[1:]:
        assert re.search(rf'<h[23] id="{re.escape(target)}">', page), target


def test_heading_ids_are_unique_and_the_outline_escapes_nothing_itself() -> None:
    outline = markdown_outline("## Setup\n\n### Setup\n\n## Setup\n\n## <b>x</b> `y`\n")
    assert [(h.level, h.id) for h in outline] == [
        (2, "setup"),
        (3, "setup-1"),
        (2, "setup-2"),
        (2, "bxb-y"),
    ]
    assert outline[3].label == "<b>x</b> y"
    html = render_markdown("## Setup\n\n### Setup\n")
    assert '<h2 id="setup">' in html and '<h3 id="setup-1">' in html


@pytest.mark.parametrize(
    ("heading", "anchor"),
    [
        ("Claude Code's OTLP intake", "claude-codes-otlp-intake"),
        ("Installing a display over USB (page)", "installing-a-display-over-usb-page"),
        ("(none) and –", "none-and-"),
        ("claude_event_daily", "claude_event_daily"),
    ],
)
def test_a_headings_id_is_the_one_github_gives_it(heading: str, anchor: str) -> None:
    assert [h.id for h in markdown_outline(f"## {heading}\n")] == [anchor]


async def test_heading_text_in_the_contents_is_escaped(
    admin: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "README.md").write_text(
        "# Admin guide\n\n## <img src=x onerror=alert(1)>\n"
    )
    monkeypatch.setattr(
        "app.services.views.docs_view_service.DocsCoreService",
        lambda: DocsCoreService(folder=tmp_path),
    )
    page = (await admin.get("/docs")).text
    assert "<img src=x" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


def test_the_upgrade_stops_the_app_before_it_migrates() -> None:
    """`compose run app` takes the app's fixed address on the proxy's network, so Docker refuses
    it while the app runs."""
    upgrade = (
        (Path(__file__).resolve().parent.parent / "docs/deployment/upgrading.md")
        .read_text(encoding="utf-8")
        .split("## Upgrade", 1)[1]
        .split("### Going back", 1)[0]
    )
    steps = [line.strip() for line in upgrade.splitlines() if "--profile prod" in line]
    commands = [s.split("--profile prod ", 1)[1].split()[0] for s in steps[:4]]
    assert commands == ["pull", "stop", "run", "up"]


@pytest.mark.parametrize("filename", [g.filename for g in GUIDES])
async def test_every_picture_in_a_guide_is_shown_on_its_page(
    admin: httpx.AsyncClient, filename: str
) -> None:
    guide = next(g for g in GUIDES if g.filename == filename)
    html = (await admin.get(f"/docs/{guide.slug}".rstrip("/"))).text
    article = html[html.index("<article") : html.index("</article>")]
    shown = re.findall(r'<img src="([^"]+)" alt="([^"]*)"', article)
    assert len(shown) == len(_images(DOCS_DIR / filename))
    for src, alt in shown:
        assert alt, src
        picture = await admin.get(src)
        assert picture.status_code == 200, src
        assert picture.headers["content-type"] in ("image/png", "image/webp"), src


def test_every_picture_is_used_and_every_use_has_its_picture() -> None:
    used: set[Path] = set()
    for page in [ROOT / "README.md", *DOCS_DIR.rglob("*.md")]:
        text = page.read_text(encoding="utf-8")
        # GitHub's own markup too: the README lays its pictures out in HTML.
        sources = [*_images(page), *re.findall(r'<img [^>]*src="([^"]+)"', text)]
        used |= {(page.parent / s).resolve() for s in sources if "://" not in s}
    held = {p.resolve() for p in (DOCS_DIR / "images").rglob("*") if p.is_file()}
    assert used, "no guide shows a picture"
    assert used == held


async def test_a_picture_is_served_from_its_folder_alone(
    admin: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "images" / "web").mkdir(parents=True)
    (tmp_path / "images" / "web" / "a.png").write_bytes(b"picture")
    (tmp_path / "images" / "notes.txt").write_text("not a picture")
    (tmp_path / "secret.png").write_bytes(b"outside")
    monkeypatch.setattr(
        "app.services.views.docs_view_service.DocsCoreService",
        lambda: DocsCoreService(folder=tmp_path),
    )
    found = await admin.get("/docs/images/web/a.png")
    assert (found.status_code, found.content) == (200, b"picture")
    assert found.headers["content-type"] == "image/png"
    for name in ("notes.txt", "web", "nope.png", "..%2Fsecret.png", "%2Fetc%2Fpasswd"):
        assert (await admin.get(f"/docs/images/{name}")).status_code == 404, name


async def test_the_pictures_are_behind_the_sign_in() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost"
    ) as client:
        response = await client.get("/docs/images/web/today.webp")
    assert response.status_code in (302, 303)
    assert "/login" in response.headers["location"]


def test_a_picture_is_named_by_its_path_under_the_images_folder() -> None:
    today = next(g for g in GUIDES if g.slug == "today")
    assert image_name(today, "../images/web/today.webp") == "web/today.webp"
    for other in ("today.png", "../../LICENSE", "https://example.net/x.png"):
        assert image_name(today, other) is None, other
