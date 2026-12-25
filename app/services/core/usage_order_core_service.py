"""How the page and the usage reads name a model's family and order the hosts: one rule for both."""

import json
import re
from collections.abc import Collection
from datetime import datetime

from app.crud import usage_crud
from app.models.enum_model import HostBand, HostSort
from app.schemas.usage_schema import BandSeries, HostMetrics, MetricPoint

OTHER_LABEL = "other"
# A name in a display's answer is cut to this many characters, and to NAME_BYTES as the answer
# writes it (JSON, a control character six bytes): a display holds an answer of 16 to 128 KB.
NAME_SHOWN = 80
NAME_BYTES = 120
# The model of a chart point that sums the models its read did not keep apart.
MERGED_MODEL = usage_crud.MERGED


def shown_name(name: str, shown: int = NAME_SHOWN, written: int = NAME_BYTES) -> str:
    """`name` as a display's answer holds it: whole, or cut and ending in "…"."""
    size = 0
    for i, char in enumerate(name):
        size += len(json.dumps(char, ensure_ascii=False).encode()) - 2
        if i >= shown or size > written:
            return name[: i - 1] + "…"
    return name


def merged_label(shown: Collection[str], merged: int) -> str:
    """The label of `merged` values drawn as one: the first of "other", "others", "<n> others"
    that no value shown beside it already has (then "+" added until none has it)."""
    for label in (OTHER_LABEL, OTHER_LABEL + "s", f"{merged} {OTHER_LABEL}s"):
        if label not in shown:
            return label
    label = f"{merged} {OTHER_LABEL}s+"
    while label in shown:
        label += "+"
    return label


def model_family(model: str) -> str:
    """`claude-opus-5-5` -> `opus`; anything else is shown as given."""
    for family in ("opus", "sonnet", "haiku", "fable"):
        if family in model:
            return family
    return model


def latest_sum(bands: list[BandSeries], since: datetime | None = None) -> float | None:
    """The bands' sum at their latest time (CPU busy: user + system + iowait), or None when
    the host sent none (since `since`, when given: an older figure is not how it is now)."""
    times = [p.at for b in bands for p in b.points if since is None or p.at >= since]
    if not times:
        return None
    last = max(times)
    return sum(p.value for b in bands for p in b.points if p.at == last)


def _name_key(host: str) -> tuple[tuple[int, int | str], ...]:
    """A host name's natural order: its digit runs compare as numbers (host9 before host10)."""
    return tuple(
        (0, int(part)) if part.isdecimal() else (1, part)
        for part in re.findall(r"\d+|\D+", host)
    )


def _latest_use(
    metrics: HostMetrics, by: HostSort, since: datetime | None
) -> float | None:
    """What `by` ranks a host on: CPU busy, or memory in use, at the latest time; None for a
    host that is not reporting, or whose latest figure of that kind is from before `since`."""
    if not metrics.reporting:
        return None
    if by == HostSort.CPU:
        return latest_sum(metrics.cpu, since)
    used = band_points(metrics.mem, HostBand.USED)
    if not used or (since is not None and used[-1].at < since):
        return None
    return used[-1].value


def sorted_hosts(
    hosts: list[HostMetrics], by: HostSort, since: datetime | None = None
) -> list[HostMetrics]:
    """The hosts in `by`'s order: by name, or the busiest first, with a host that is not
    reporting, or sent nothing of that kind since `since`, last; ties go by name."""
    by_name = sorted(hosts, key=lambda h: _name_key(h.host))
    if by == HostSort.NAME:
        return by_name

    def busiest(h: HostMetrics) -> tuple[bool, float]:
        use = _latest_use(h, by, since)
        return (use is None, -(use or 0.0))

    return sorted(by_name, key=busiest)  # stable: ties keep name order


def band_points(bands: list[BandSeries], band: HostBand) -> list[MetricPoint]:
    """One band's points (none when the host did not send it)."""
    return next((b.points for b in bands if b.band == band), [])


# Each model family has one color everywhere it appears (chart band, legend, names, bars): the
# index of its `--m-N` token in app.css. Anything else, the chart's "other" band included, is grey.
MODEL_COLORS: dict[str, int] = {"opus": 1, "sonnet": 2, "haiku": 3, "fable": 4}
OTHER_COLOR = 5


def model_color(model: str | None) -> int:
    """The color index of a model's family: `claude-opus-5-5` -> 1 (opus)."""
    return MODEL_COLORS.get(model_family(model or ""), OTHER_COLOR)
