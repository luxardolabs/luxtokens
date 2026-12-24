"""Release-notes DTO (luxwx's app/schemas/release_notes_schema.py)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ReleaseEntry:
    version: str
    raw_markdown: str
