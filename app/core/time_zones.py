"""Whether two time zone names mean the same days."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

# Their offsets are compared four times a day from FIRST, over years enough for any rule in force.
FIRST = datetime(2026, 1, 1, tzinfo=UTC)
CHECKS = 4 * 366 * 5


def same_days(one: str, other: str) -> bool:
    """Whether the zones keep the same clock (US/Central is America/Chicago)."""
    if one == other:
        return True
    a, b = ZoneInfo(one), ZoneInfo(other)
    return all(
        at.astimezone(a).utcoffset() == at.astimezone(b).utcoffset()
        for at in (FIRST + timedelta(hours=6 * n) for n in range(CHECKS))
    )
