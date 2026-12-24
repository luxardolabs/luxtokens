"""Docs DTOs: the Docs page's guides, their sections and their headings."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Guide:
    """One guide: its URL slug ("" is the Docs page's own address), its label and its file under
    `docs/`."""

    slug: str
    label: str
    filename: str


@dataclass(frozen=True)
class GuideSection:
    """The guides for one kind of reader or task, in reading order."""

    label: str
    guides: tuple[Guide, ...]


@dataclass(frozen=True)
class DocHeading:
    """One ## or ### heading of a rendered document: its level, the id the renderer gave it, and
    its text (plain: the page escapes it)."""

    level: int
    id: str
    label: str
