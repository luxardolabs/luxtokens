"""
Change Logs core service (luxwx's ChangeLogsCoreService).

Loads the technical change logs from `app/change_logs/`. Each release is a markdown file named
for its version (e.g. `2026.12.5.md`), written by the release process
(app/change_logs/writing-guide.md). Mirrors `ReleaseNotesCoreService` but covers commits,
refactors, infra and the deploy runbook, not what a user notices.
"""

import logging
import re
from pathlib import Path

from app.schemas.change_logs_schema import ChangeLogEntry

logger = logging.getLogger(__name__)

# app/services/core/change_logs_core_service.py -> app/change_logs/
CHANGE_LOGS_DIR = Path(__file__).resolve().parents[2] / "change_logs"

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


class ChangeLogsCoreService:
    """Load and look up the technical change logs."""

    def __init__(self, folder: Path = CHANGE_LOGS_DIR) -> None:
        self.folder = folder

    def list_entries(self) -> list[ChangeLogEntry]:
        """Every change log entry, newest version first."""
        if not self.folder.is_dir():
            return []
        entries = [
            ChangeLogEntry(version=md.stem, raw_markdown=md.read_text(encoding="utf-8"))
            for md in self.folder.glob(_VERSION_GLOB)
            if _VERSION_PATTERN.match(md.stem)
        ]
        entries.sort(key=lambda e: _version_sort_key(e.version), reverse=True)
        return entries

    def get_entry(self, version: str) -> ChangeLogEntry | None:
        # Defense-in-depth: reject anything that doesn't look like a version BEFORE touching
        # disk. The directory glob already constrains what's loadable, but explicit input
        # validation makes the contract obvious to future readers and callers (and to security
        # audits).
        if not _VERSION_PATTERN.match(version):
            return None
        for entry in self.list_entries():
            if entry.version == version:
                return entry
        return None
