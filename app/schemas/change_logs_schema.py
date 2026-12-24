"""Change-log DTO (luxwx's app/schemas/change_logs_schema.py)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ChangeLogEntry:
    version: str
    raw_markdown: str
