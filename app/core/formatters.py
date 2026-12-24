# luxarch:formatters asset v4 - DO NOT edit this marker line; it is how repo.emitted_assets_current knows your copy is current. Re-emit with `luxarch --emit formatters`.
"""Shared display formatters (dates, times, relative time) — the fleet-canonical display EDGE.

Emitted by `luxarch --emit formatters`; drop it in at `app/core/formatters.py`. This is the ONE home
for datetime display formatting across the fleet — the reference every repo copied by hand and then let
drift (seven repos each grew a variant). Re-emit to
update instead of hand-editing, so it stops drifting.

WHY it lives in core, not web: these are pure presentation helpers used by BOTH the web template filters
AND email/LLM template rendering, so they must be importable by `email_core` (and any core service)
WITHOUT importing the web layer (`fw.core_no_outbound_deps`). `app/web/template_filters.py` re-imports
and registers them as Jinja filters.

THE STANDARD (enforced by `fw.datetime_display_via_filter`): a template NEVER hand-rolls
`{{ x.strftime('…') }}` — datetime display goes through a registered, tz-converting filter. Convert the
zone at the edge (`localtime`), then format with a NAMED format (`format_datetime('medium')`), so the
format vocabulary is shared and no template welds its own strftime string + implicit UTC.

Register in `app/web/template_filters.py` (the web layer re-exports these as filters):

    from app.core.formatters import (
        format_date, format_datetime, format_datetime_local, format_time,
        localtime, number_format, timeago, tzname,
    )

    def register_filters(templates) -> None:
        templates.env.filters["localtime"] = localtime
        templates.env.filters["format_datetime"] = format_datetime
        templates.env.filters["date"] = format_date
        templates.env.filters["time"] = format_time
        templates.env.filters["timeago"] = timeago
        templates.env.filters["tzname"] = tzname
        templates.env.filters["number_format"] = number_format
        # server-side, configured-zone display (no per-viewer context — admin tables, jobs):
        templates.env.filters["local"] = format_datetime_local

Usage in templates:

    {{ dt | format_datetime('medium') }}                 UTC, verbatim (machine-ish)
    {{ dt | localtime(tz) | format_datetime('medium') }} viewer/target zone, then formatted
    {{ dt | format_datetime_local('medium') }}           the app's configured business zone
    {{ dt | timeago }}                                    "5m ago"

Dependency: `humanize` (relative time). `format_datetime_local` reads `settings.default_timezone` — add
that setting when you adopt. Currency/number formatting beyond `number_format` (e.g. Decimal-precise
money) is a repo addition alongside this file, not part of the shared datetime edge.
"""

import re
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import humanize

# `app.` is FIRST-PARTY in the repo this lands in (and third-party from luxarch's tree, which is why
# luxarch's own ruff read the unseparated form as correct). The blank line is what
# makes the section split right where it actually runs.
from app.core.config import settings

# A NAMED tuple: at `target = "py314"` ruff rewrites an inline `except (A, B)` to PEP 758's
# `except A, B:`, so the same emitted file would have two canonical forms and every py314 adopter
# would deadlock `lint.format` against `repo.hooks_current`. A name is target-stable.
_BAD_ZONE = (ZoneInfoNotFoundError, ValueError)

DATE_FORMATS = {
    "default": "%Y-%m-%d",  # 2024-01-15
    "short": "%-m/%-d/%y",  # 1/15/24
    "medium": "%b %-d, %Y",  # Jan 15, 2024
    "long": "%B %-d, %Y",  # January 15, 2024
    "full": "%A, %B %-d, %Y",  # Monday, January 15, 2024
    "iso": "%Y-%m-%d",  # 2024-01-15
    "us": "%m/%d/%Y",  # 01/15/2024
    "eu": "%d/%m/%Y",  # 15/01/2024
    "compact": "%Y%m%d",  # 20240115
}

TIME_FORMATS = {
    "default": "%-I:%M %P",  # 2:30 pm
    "short": "%-I:%M %P",  # 2:30 pm
    "medium": "%-I:%M:%S %P",  # 2:30:45 pm
    "long": "%H:%M:%S",  # 14:30:45
    "24h": "%H:%M",  # 14:30
    "12h": "%-I:%M %P",  # 2:30 pm
    "iso": "%H:%M:%S",  # 14:30:45
    "compact": "%H%M",  # 1430
}

DATETIME_FORMATS = {
    "default": "%Y-%m-%d %H:%M",  # 2024-01-15 14:30
    "short": "%-m/%-d/%y, %-I:%M %P",  # 1/15/24, 2:30 pm
    "medium": "%b %-d, %Y, %-I:%M %P",  # Jan 15, 2024, 2:30 pm
    "long": "%B %-d, %Y at %-I:%M:%S %P",  # January 15, 2024 at 2:30:45 pm
    "full": "%A, %B %-d, %Y at %-I:%M %P",  # Monday, January 15, 2024 at 2:30 pm
    "iso": "%Y-%m-%dT%H:%M:%S",  # 2024-01-15T14:30:45
    "iso_tz": "%Y-%m-%dT%H:%M:%S%z",  # 2024-01-15T14:30:45-0600
    "us": "%m/%d/%Y %I:%M %P",  # 01/15/2024 02:30 pm
    "eu": "%d/%m/%Y %H:%M",  # 15/01/2024 14:30
    "compact": "%Y%m%d_%H%M%S",  # 20240115_143045
    "log": "%Y-%m-%d %H:%M:%S",  # 2024-01-15 14:30:45
    "friendly": "%b %-d at %-I:%M %P",  # Jan 15 at 2:30 pm
}

_TIME_ABBREVIATIONS = [
    (" seconds", "s"),
    (" second", "s"),
    (" minutes", "m"),
    (" minute", "m"),
    (" hours", "h"),
    (" hour", "h"),
    (" days", "d"),
    (" day", "d"),
    (" weeks", "w"),
    (" week", "w"),
    (" months", "mo"),
    (" month", "mo"),
    (" years", "y"),
    (" year", "y"),
]


def get_format(fmt: str, format_dict: dict[str, str]) -> str:
    """A named format from the table, or the string as-is if it's a custom strftime pattern."""
    return format_dict.get(fmt, fmt)


def localtime(
    dt: datetime | date | None, tz: str | None = None
) -> datetime | date | None:
    """Convert a UTC/aware datetime to `tz` (e.g. 'America/Chicago'). Naive input is assumed UTC. A
    `date` is returned as-is (no zone). None → None. Usage: `{{ dt | localtime(station.timezone) }}`."""
    if dt is None:
        return None
    if isinstance(dt, date) and not isinstance(dt, datetime):
        return dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    if tz:
        try:
            return dt.astimezone(ZoneInfo(tz))
        except _BAD_ZONE:
            # swallowed-exceptions: a bad IANA zone degrades ONE timestamp cell to UTC rather than
            # 500-ing the page; the misconfiguration is caught at startup by the app's settings
            # validator, where it is actually fixable. Narrowed from bare `Exception` so a genuine
            # bug here still propagates. This disposition lives in the EMITTED asset on purpose —
            # the decision belongs to whoever owns the asset, not to each adopting repo, which
            # otherwise had to choose between hand-editing a DO-NOT-EDIT file and a permanent
            # TRIAGE item.
            return dt
    return dt


def format_datetime(dt: datetime | None, fmt: str = "default") -> str:
    """Format a datetime with a NAMED format (default/short/medium/long/full/iso/us/eu/log/friendly) or
    a custom strftime string. `'relative'` → `timeago`. None → '--'. Usage: `{{ dt | format_datetime }}`,
    `{{ dt | format_datetime('medium') }}`. Convert the zone FIRST with `localtime` for a viewer zone."""
    if dt is None:
        return "--"
    if fmt == "relative":
        return timeago(dt)
    return dt.strftime(get_format(fmt, DATETIME_FORMATS))


def format_date(dt: datetime | date | None, fmt: str = "default") -> str:
    """Format a date/datetime as a DATE. Named formats: default/short/medium/long/full/us/eu/compact.
    None → '--'. Usage: `{{ dt | date('medium') }}`."""
    if dt is None:
        return "--"
    return dt.strftime(get_format(fmt, DATE_FORMATS))


def format_time(dt: datetime | None, fmt: str = "default") -> str:
    """Format a datetime as a TIME. Named formats: default/short/medium/long/24h/12h/iso/compact.
    None → '--'. Usage: `{{ dt | time('24h') }}`."""
    if dt is None:
        return "--"
    return dt.strftime(get_format(fmt, TIME_FORMATS))


_ARTICLE = re.compile(r"\ban? (?=(?:second|minute|hour|day|week|month|year)s?\b)")


def abbreviate_time(text: str) -> str:
    """'5 minutes ago' → '5m ago' (compact relative time). v4: humanize writes one unit with an
    article ('a minute ago', 'an hour ago'), which v3 abbreviated to 'am ago' / 'anh ago'; the article
    becomes '1' first. Every unit is abbreviated, so '1 year, 1 month ago' → '1y, 1mo ago'."""
    text = _ARTICLE.sub("1 ", text)
    for long_unit, short_unit in _TIME_ABBREVIATIONS:
        text = text.replace(long_unit, short_unit)
    return text


def timeago(
    dt: datetime | None, style: str = "short", now: datetime | None = None
) -> str:
    """Relative time via humanize. style: 'short' ('5m ago'), 'long' ('5 minutes ago'), 'minimal'
    ('5m'). None → '--'; future → 'in the future'. Usage: `{{ obj.updated_at | timeago }}`."""
    if dt is None:
        return "--"
    if now is None:
        now = datetime.now(UTC)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    if dt > now:
        return "in the future"
    if style == "long":
        return str(humanize.naturaltime(dt, when=now))
    result = abbreviate_time(humanize.naturaltime(dt, when=now))
    if style == "minimal":
        result = result.replace(" ago", "")
    return result


def tzname(dt: datetime | None) -> str:
    """The timezone abbreviation ('CST'/'UTC') of an aware datetime. Naive/None → 'UTC'/'--'.
    Usage: `{{ obs.time | localtime(tz) | tzname }}`."""
    if dt is None:
        return "--"
    if dt.tzinfo is None:
        return "UTC"
    return dt.tzinfo.tzname(dt) or "UTC"


def format_datetime_local(dt: datetime | None, fmt: str = "medium") -> str:
    """Format a UTC datetime in the app's CONFIGURED business zone (`settings.default_timezone`) — for
    admin displays / scheduler jobs with no per-viewer context. None → '--'. Usage:
    `{{ job.last_run_at | format_datetime_local('medium') }}`."""
    if dt is None:
        return "--"
    if fmt == "relative":
        return timeago(dt)
    local_dt = localtime(dt, settings.default_timezone)
    if local_dt is None:
        return "--"
    return local_dt.strftime(get_format(fmt, DATETIME_FORMATS))


def number_format(value: int | float | None) -> str:
    """A number with thousands separators. None → '0'. Usage: `{{ export.row_count | number_format }}`."""
    if value is None:
        return "0"
    return f"{int(value):,}"


# --- EDIT THIS: this app's own display formats go below this line, in this one module ---------------
# Everything above is the fleet's and is compared line for line (`repo.emitted_assets_current`); what
# follows is yours and is never compared. Keep app formats HERE rather than in a second module: this is
# the one display home `fw.strftime_is_display_only` points at.
