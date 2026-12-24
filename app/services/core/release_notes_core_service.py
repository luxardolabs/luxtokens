"""
Release Notes core service (luxwx's ReleaseNotesCoreService).

Loads the user-facing release notes from `app/release_notes/`. Each release is a markdown file
named for its version (e.g. `2026.12.5.md`), written by the release process
(app/release_notes/writing-guide.md).
"""

import logging
import re
from pathlib import Path

from app.schemas.release_notes_schema import ReleaseEntry

logger = logging.getLogger(__name__)

# app/services/core/release_notes_core_service.py -> app/release_notes/
RELEASE_NOTES_DIR = Path(__file__).resolve().parents[2] / "release_notes"

# Version filename pattern (CalVer 2026.12.5); _VERSION_PATTERN below validates the stem so
# writing-guide.md is excluded.
_VERSION_GLOB = "[0-9]*.md"
_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")


def _version_sort_key(version: str) -> tuple[int, ...]:
    parts = []
    for piece in version.split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    return tuple(parts)


class ReleaseNotesCoreService:
    """Load and look up the user-facing release notes."""

    def __init__(self, folder: Path = RELEASE_NOTES_DIR) -> None:
        self.folder = folder

    def list_entries(self) -> list[ReleaseEntry]:
        """Every release note, newest version first."""
        if not self.folder.is_dir():
            return []
        entries = [
            ReleaseEntry(version=md.stem, raw_markdown=md.read_text(encoding="utf-8"))
            for md in self.folder.glob(_VERSION_GLOB)
            if _VERSION_PATTERN.match(md.stem)
        ]
        entries.sort(key=lambda e: _version_sort_key(e.version), reverse=True)
        return entries

    def get_entry(self, version: str) -> ReleaseEntry | None:
        # Defense-in-depth: reject anything that doesn't look like a version BEFORE touching
        # disk. The directory glob already constrains what's loadable, but explicit input
        # validation makes the contract obvious.
        if not _VERSION_PATTERN.match(version):
            return None
        for entry in self.list_entries():
            if entry.version == version:
                return entry
        return None
