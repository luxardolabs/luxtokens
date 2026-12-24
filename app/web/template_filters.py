"""Registers the shared display formatters (app/core/formatters.py) as Jinja filters."""

from datetime import UTC, datetime

from fastapi.templating import Jinja2Templates

from app.core.formatters import (
    format_date,
    format_datetime,
    format_datetime_local,
    format_time,
    localtime,
    number_format,
    timeago,
    tzname,
)
from app.core.templates import render_markdown
from app.services.views.database_view_service import size as filesize

# An amount or count the data could not give (a dirty point summed in): never shown as a figure.
UNKNOWN = "–"


def usd(value: float | None) -> str:
    """API-equivalent dollars to the cent, for totals and roll-ups: $0.06, $1,234.50, and a
    negative amount (cache writes outweighing reads) as -$0.12; None (unknown) as –."""
    if value is None:
        return UNKNOWN
    return f"-${-value:,.2f}" if round(value, 2) < 0 else f"${abs(value):,.2f}"


def usd_fine(value: float | None) -> str:
    """One request's dollars to a tenth of a cent, the same three places on every row so a
    right-aligned column lines up on the decimal point: $0.098, $1.204; None (unknown) as –."""
    if value is None:
        return UNKNOWN
    return f"-${-value:,.3f}" if round(value, 3) < 0 else f"${abs(value):,.3f}"


def compact(value: int | float | None) -> str:
    """A count in at most four characters: 238077 -> 238k, 55534265 -> 55.5M; None as –."""
    if value is None:
        return UNKNOWN
    n = float(value)
    for size, suffix in ((1e15, "P"), (1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "k")):
        scaled = n / size
        # The form is chosen after rounding: 999,960 would show as "1000k" in the unit below,
        # so it takes this one ("1.0M"); 99,960 is "100k", never "100.0k".
        if abs(scaled) >= 0.9995:
            one_place = round(abs(scaled), 1) < 100
            return f"{scaled:.1f}{suffix}" if one_place else f"{scaled:.0f}{suffix}"
    return f"{n:.0f}"


def signed(value: int | float | None, sign: str) -> str:
    """A compact count after its sign: +1.2k, −340; None (unknown) as – alone, never "+–"."""
    return UNKNOWN if value is None else sign + compact(value)


def ktokens(value: int | float | None) -> str:
    """Tokens in thousands to one decimal on every row, so a right-aligned column lines up on the
    decimal point: 145000 -> 145.0k, 93600 -> 93.6k, 1234567 -> 1,234.6k."""
    return UNKNOWN if value is None else f"{value / 1000:,.1f}k"


def pct(value: float | None) -> str:
    """A percent to one place: 94.3%; None (unknown) as –."""
    return UNKNOWN if value is None else f"{value:.1f}%"


def pct0(value: float | None) -> str:
    """A whole percent: 67%; None (unknown) as –."""
    return UNKNOWN if value is None else f"{value:.0f}%"


def secs(value: float | None) -> str:
    """Seconds to one place as given: 6.1; None (unknown) as –."""
    return UNKNOWN if value is None else f"{value}"


def duration(ms: int | float | None) -> str:
    """Milliseconds in the largest unit that keeps them readable: 640ms, 6.1s, 12.4m, 1.5h; the
    unit is chosen after rounding, so 59,960 ms is 1.0m, never 60.0s. None (unknown) as –."""
    if ms is None:
        return UNKNOWN
    if round(ms) < 1000:
        return f"{ms:.0f}ms"
    for size, unit, top in ((1000, "s", 60), (60_000, "m", 60)):
        if round(ms / size, 1) < top:
            return f"{ms / size:.1f}{unit}"
    return f"{ms / 3_600_000:.1f}h"


def age(at: datetime, now: datetime | None = None) -> str:
    """How long ago `at` was, in its largest whole unit and nothing else: 36s, 4m, 2h, 3d. Short
    enough for a narrow column; a time ahead of `now` (a host clock running fast) is 0s."""
    seconds = max(((now or datetime.now(UTC)) - at).total_seconds(), 0.0)
    for size, unit in ((86_400, "d"), (3_600, "h"), (60, "m")):
        if seconds >= size:
            return f"{int(seconds // size)}{unit}"
    return f"{int(seconds)}s"


def count(value: int | float | None) -> str:
    """A whole count with thousands separators: 1124 -> 1,124; None (unknown) as –."""
    return UNKNOWN if value is None else f"{round(value):,}"


def change_pct(value: float | None) -> str:
    """A change against the previous period as a whole percent with its direction: ▲ 12%,
    ▼ 8%, ±0% under half a percent; None (nothing to compare, or a previous zero) as –."""
    if value is None:
        return UNKNOWN
    if abs(value) < 0.5:
        return "±0%"
    return f"{'▲' if value > 0 else '▼'} {abs(value):,.0f}%"


def register_filters(templates: Jinja2Templates) -> None:
    templates.env.filters["change_pct"] = change_pct
    templates.env.filters["localtime"] = localtime
    templates.env.filters["format_datetime"] = format_datetime
    templates.env.filters["date"] = format_date
    templates.env.filters["time"] = format_time
    templates.env.filters["timeago"] = timeago
    templates.env.filters["tzname"] = tzname
    templates.env.filters["number_format"] = number_format
    templates.env.filters["local"] = format_datetime_local
    templates.env.filters["usd"] = usd
    templates.env.filters["usd_fine"] = usd_fine
    templates.env.filters["compact"] = compact
    templates.env.filters["filesize"] = filesize
    templates.env.filters["ktokens"] = ktokens
    templates.env.filters["count"] = count
    templates.env.filters["pct"] = pct
    templates.env.filters["pct0"] = pct0
    templates.env.filters["secs"] = secs
    templates.env.filters["duration"] = duration
    templates.env.filters["signed"] = signed
    templates.env.filters["age"] = age
    templates.env.filters["markdown"] = render_markdown
