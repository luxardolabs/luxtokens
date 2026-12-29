"""
Docs view service (WEB ONLY): the Docs page's context, a tab per section of guides and a link per
guide of the section shown. Composes DocsCoreService - does NOT access the filesystem directly.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from starlette.requests import Request

from app.core.templates import markdown_outline
from app.schemas.docs_schema import DocHeading, DocImage, Guide
from app.services.core.docs_core_service import (
    IMAGE_TYPES,
    SECTIONS,
    DocsCoreService,
    image_name,
    link_target,
    section_of,
)
from app.services.views.navigation_view_service import NavItem


def guide_url(request: Request, guide: Guide) -> str:
    """A guide's page: /docs for the overview, /docs/<slug> for the rest."""
    if not guide.slug:
        return str(request.app.url_path_for("docs.index"))
    return str(request.app.url_path_for("docs.guide", slug=guide.slug))


def guide_links(request: Request, guide: Guide) -> Callable[[str], str]:
    """How the page writes a link of `guide`: another guide's page here, else its address."""

    def link(href: str) -> str:
        named, rest = link_target(guide, href)
        return rest if named is None else guide_url(request, named) + rest

    return link


def guide_images(request: Request, guide: Guide) -> Callable[[str], str]:
    """How the page writes a picture of `guide`: its address here, else as it is."""

    def image(src: str) -> str:
        name = image_name(guide, src)
        if name is None:
            return src
        return str(request.app.url_path_for("docs.image", name=name))

    return image


def contents(outline: list[DocHeading]) -> list[NavItem]:
    """The page's jump bar: its top, then each ## heading with its ### headings beneath it."""
    items = [NavItem("Top", "#docs-top")]
    for heading in outline:
        item = NavItem(heading.label, f"#{heading.id}")
        if heading.level == 2 or len(items) == 1:
            items.append(item)
        else:
            items[-1] = replace(items[-1], children=(*items[-1].children, item))
    return items


class DocsViewService:
    """Prepare a guide for the Docs page - WEB ONLY."""

    def __init__(self) -> None:
        self.docs_service = DocsCoreService()

    def get_context(self, request: Request, slug: str) -> dict[str, Any] | None:
        """The page for the guide `slug` names, or None when it names none."""
        guide = self.docs_service.get_guide(slug)
        if guide is None:
            return None
        markdown = self.docs_service.read(guide)
        shown = section_of(guide)
        return {
            "guide": guide,
            "section": shown.label,
            # A section's tab opens its first guide.
            "docs_tabs": [
                NavItem(
                    label=s.label,
                    url=guide_url(request, s.guides[0]),
                    active=s == shown,
                )
                for s in SECTIONS
            ],
            "guide_tabs": [
                NavItem(label=g.label, url=guide_url(request, g), active=g == guide)
                for g in shown.guides
            ],
            "markdown": markdown,
            "links": guide_links(request, guide),
            "images": guide_images(request, guide),
            "contents": contents(markdown_outline(markdown)),
        }

    def get_image(self, name: str) -> DocImage | None:
        """The picture `name` under docs/images/ and its media type, or None when it is none."""
        path = self.docs_service.get_image(name)
        if path is None:
            return None
        return DocImage(path=path, media_type=IMAGE_TYPES[path.suffix])
