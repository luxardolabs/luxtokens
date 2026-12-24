"""
Docs core service: loads the guides in the repo's `docs/` for the in-app Docs page, as
ReleaseNotesCoreService loads app/release_notes/.

The guides are a fixed list: a slug names one of them, never a path, so no request reaches any
other file. The image copies them to /app/docs (Dockerfile). A guide links to another by its
relative path, as GitHub follows it; `link_target` says which guide such a link names, or which
file of the public repository when it names no guide.
"""

import posixpath
from pathlib import Path
from urllib.parse import urlsplit

from app.schemas.docs_schema import Guide, GuideSection

# app/services/core/docs_core_service.py -> <repo or /app>/docs/
DOCS_DIR = Path(__file__).resolve().parents[3] / "docs"

# Where a link to a file that is no guide leads (LICENSE, a script, an ADR).
REPOSITORY = "https://github.com/luxardolabs/luxtokens/blob/main"

# The Docs page's sections and their guides, in order. docs/README.md is the page's first.
SECTIONS: tuple[GuideSection, ...] = (
    GuideSection(
        "Start",
        (
            Guide("", "Overview", "README.md"),
            Guide("quickstart", "Quickstart", "quickstart/quickstart.md"),
            Guide("faq", "FAQ", "user-guide/faq.md"),
        ),
    ),
    GuideSection(
        "Using",
        (
            Guide("today", "Today", "user-guide/today.md"),
            Guide("trends", "Trends", "user-guide/trends.md"),
            Guide("breakdowns", "Breakdowns", "user-guide/breakdowns.md"),
            Guide("report", "Report", "user-guide/report.md"),
            Guide("insights", "Insights", "user-guide/insights.md"),
            Guide("appearance", "Appearance", "user-guide/appearance.md"),
            Guide("displays", "Desk display", "user-guide/displays.md"),
        ),
    ),
    GuideSection(
        "Running",
        (
            Guide("installation", "Installation", "deployment/installation.md"),
            Guide("reverse-proxy", "Reverse proxy", "deployment/reverse-proxy.md"),
            Guide("claude-code", "Claude Code setup", "deployment/claude-code.md"),
            Guide("upgrading", "Upgrades and backup", "deployment/upgrading.md"),
            Guide("admin", "Admin", "ADMIN.md"),
            Guide("troubleshooting", "Troubleshooting", "guides/troubleshooting.md"),
        ),
    ),
    GuideSection(
        "Reference",
        (
            Guide("settings", "Settings", "reference/settings.md"),
            Guide("figures", "Figures", "reference/figures.md"),
            Guide("api", "API", "API.md"),
            Guide("limitations", "Limitations", "reference/limitations.md"),
            Guide("licensing", "Licensing", "reference/licensing.md"),
        ),
    ),
    GuideSection(
        "Internals",
        (
            Guide("architecture", "Architecture", "architecture/overview.md"),
            Guide("database", "Database", "architecture/database.md"),
            Guide("design", "Web design", "DESIGN.md"),
            Guide("hosting", "Deploying a checkout", "HOSTING.md"),
        ),
    ),
)

GUIDES: tuple[Guide, ...] = tuple(g for s in SECTIONS for g in s.guides)


def section_of(guide: Guide) -> GuideSection:
    """The section holding `guide`."""
    return next(s for s in SECTIONS if guide in s.guides)


def link_target(guide: Guide, href: str) -> tuple[Guide | None, str]:
    """Where a link written in `guide` leads: the guide it names with its fragment (`#...` or
    ""), or None with the address to use. A web address, a mail link and an anchor in the same
    guide are left as they are; a relative path is read from the guide's own folder."""
    parts = urlsplit(href)
    if parts.scheme or parts.netloc or not parts.path:
        return None, href
    fragment = f"#{parts.fragment}" if parts.fragment else ""
    folder = posixpath.dirname(f"docs/{guide.filename}")
    path = posixpath.normpath(posixpath.join(folder, parts.path))
    named = next((g for g in GUIDES if f"docs/{g.filename}" == path), None)
    if named is not None:
        return named, fragment
    return None, f"{REPOSITORY}/{path}{fragment}"


class DocsCoreService:
    """Look up a guide and read its markdown."""

    def __init__(self, folder: Path = DOCS_DIR) -> None:
        self.folder = folder

    def get_guide(self, slug: str) -> Guide | None:
        return next((g for g in GUIDES if g.slug == slug), None)

    def read(self, guide: Guide) -> str:
        return (self.folder / guide.filename).read_text(encoding="utf-8")
