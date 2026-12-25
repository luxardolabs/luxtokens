"""Docs DTOs: the Docs page's guides, their sections, headings and pictures."""

from dataclasses import dataclass
from pathlib import Path

from app.models.enum_model import ImageType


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


@dataclass(frozen=True)
class DocImage:
    """One picture of the guides: its file and its media type."""

    path: Path
    media_type: ImageType
