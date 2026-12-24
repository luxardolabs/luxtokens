"""Markdown for the release notes and change log pages, with the release notes' surface badges
(luxwx's `markdown` filter, app/web/template_filters.py; app/release_notes/writing-guide.md,
"Product surface badges").

A surface badge is inline code naming a surface (`` `Today` ``) after a release-notes line's
title. It is styled only when registered in two places: SURFACE_BADGES here, which gives its
code span the class, and that class's rule in app/static/css/input.css (".markdown-content").
An unregistered label renders as plain inline code.

Raw HTML in a document is shown as text, never rendered (markdown-it's commonmark preset with
`html` off).

Every ## and ### heading gets an id from its text (`heading_id`), unique within its document and
the one GitHub gives it, so a link to a section works on both; `markdown_outline` lists them in
order for the Docs page's jump bar.
"""

import re
from collections.abc import Callable
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore

from app.schemas.docs_schema import DocHeading

# Each surface luxtokens' release notes name, and its badge's class.
SURFACE_BADGES: dict[str, str] = {
    "Today": "badge-today",
    "Trends": "badge-trends",
    "Admin": "badge-admin",
    "Display": "badge-display",
    "Page": "badge-page",
    "Setup": "badge-setup",
}

# Initialize markdown parser with tables and strikethrough (GFM-like without linkify)
_markdown = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


def _mark_badge_code(state: StateCore) -> None:
    """Give a badge's inline code token its class, so the renderer writes the markup."""
    for token in state.tokens:
        for child in token.children or ():
            if child.type == "code_inline" and child.content in SURFACE_BADGES:
                child.attrSet("class", SURFACE_BADGES[child.content])


_markdown.core.ruler.push("badge_code", _mark_badge_code)

# The headings a page can jump to.
_LINKED_HEADINGS = {"h2": 2, "h3": 3}
_NOT_SLUG = re.compile(r"[^\w\- ]")


def heading_id(label: str, taken: set[str]) -> str:
    """The id of a heading reading `label`, as GitHub makes it: lowercased, its punctuation
    dropped and each space a hyphen ("section" when nothing is left), then -1, -2, ... when
    `taken` already holds it."""
    base = _NOT_SLUG.sub("", label.strip().lower()).replace(" ", "-") or "section"
    found, n = base, 1
    while found in taken:
        found, n = f"{base}-{n}", n + 1
    taken.add(found)
    return found


def _mark_heading_ids(state: StateCore) -> None:
    """Give each ## and ### heading its id, and list it in the document's outline."""
    taken: set[str] = set()
    outline: list[DocHeading] = state.env.setdefault("outline", [])
    for opening, inline in zip(state.tokens, state.tokens[1:], strict=False):
        level = _LINKED_HEADINGS.get(opening.tag)
        if opening.type != "heading_open" or level is None:
            continue
        label = "".join(child.content for child in inline.children or ())
        found = heading_id(label, taken)
        opening.attrSet("id", found)
        outline.append(DocHeading(level=level, id=found, label=label))


_markdown.core.ruler.push("heading_ids", _mark_heading_ids)


def _write_links(state: StateCore) -> None:
    """Give each link the address the page's own rule (`env["link"]`) writes for it."""
    link: Callable[[str], str] | None = state.env.get("link")
    if link is None:
        return
    for token in state.tokens:
        for child in token.children or ():
            if child.type == "link_open":
                child.attrSet("href", link(str(child.attrGet("href") or "")))


_markdown.core.ruler.push("page_links", _write_links)


def _write_images(state: StateCore) -> None:
    """Give each picture the address the page's own rule (`env["image"]`) writes for it, and let
    the browser fetch it only as it nears the screen."""
    image: Callable[[str], str] | None = state.env.get("image")
    if image is None:
        return
    for token in state.tokens:
        for child in token.children or ():
            if child.type == "image":
                child.attrSet("src", image(str(child.attrGet("src") or "")))
                child.attrSet("loading", "lazy")


_markdown.core.ruler.push("page_images", _write_images)


def render_markdown(
    text: str | None,
    link: Callable[[str], str] | None = None,
    image: Callable[[str], str] | None = None,
) -> str:
    """Convert markdown text to HTML, its registered surfaces as badges. `link` rewrites each
    link's address (the Docs page's: a guide's relative path to that guide's page) and `image`
    each picture's.

    Usage:
        {{ selected.raw_markdown | markdown | safe }}
    """
    if text is None:
        return ""
    return str(_markdown.render(text, {"link": link, "image": image}))


def markdown_outline(text: str) -> list[DocHeading]:
    """The ## and ### headings of `text`, in order, with the ids render_markdown gives them."""
    env: dict[str, Any] = {}
    _markdown.parse(text, env)
    return list(env["outline"])
