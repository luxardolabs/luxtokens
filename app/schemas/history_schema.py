"""The usage history: per-day totals read from the store, and what is made of them, as typed DTOs.

Days are Chicago calendar days (`settings.default_timezone`). Every figure is a sum of the
per-60 s deltas the metrics carry. A figure is None when a dirty point (NaN, out of range, a
negative count) was summed into it: shown as –, never as a number.
"""

from collections.abc import Mapping
from datetime import date, datetime
from typing import NamedTuple

from pydantic import BaseModel

from app.models.enum_model import (
    Coverage,
    HistoryDimension,
    RangePreset,
    StackBy,
    TrendGroup,
    TrendMeasure,
)


class Measures(BaseModel):
    """Everything summed for one slice of the history: spend, tokens by type and code output."""

    usd: float | None = 0.0
    input_tokens: int | None = 0
    output_tokens: int | None = 0
    cache_read_tokens: int | None = 0
    cache_write_tokens: int | None = 0
    # Tokens of any other type, or of none.
    other_tokens: int | None = 0
    lines_added: int | None = 0
    lines_removed: int | None = 0
    commits: int | None = 0
    sessions: int | None = 0

    @property
    def tokens(self) -> int | None:
        """Every token of every type; None when any type is unknown."""
        parts = (
            self.input_tokens,
            self.output_tokens,
            self.cache_read_tokens,
            self.cache_write_tokens,
            self.other_tokens,
        )
        if any(p is None for p in parts):
            return None
        return sum(p for p in parts if p is not None)


class PeriodTotals(BaseModel):
    """A period's totals, and its totals per model (what caching saved is priced per model)."""

    totals: Measures
    by_model: dict[str, Measures]


class DayFact(BaseModel):
    """One Chicago day's totals for one combination of tag values. `tags` holds one value per
    HistoryDimension, in the enum's order; a missing tag is NONE_LABEL."""

    day: date
    tags: tuple[str, ...]
    measures: Measures


# The tag values a crowded day keeps apart, per HistoryDimension in the enum's order; every
# other value of the day is REST_LABEL (history_core_service.DayNames).
type Names = tuple[frozenset[str], ...]


class HistoryFacts(BaseModel):
    """Every day fact of a span of days. `days` holds each day of the span that has data
    (a day with none maps to an empty list). `stale`: some days' figures are from an earlier
    read, because the latest one failed; `read_at` is then the oldest of those reads."""

    days: dict[date, list[DayFact]]
    read_at: datetime
    stale: bool = False
    # The history's state they were taken from (history_core_service._VERSIONS): two facts of
    # one version, for the same days, hold the same figures. 0: not taken from a history.
    version: int = 0
    # The kept values of each day that is crowded.
    names: dict[date, Names] = {}


class DayPoint(BaseModel):
    """One day of a daily series: its totals, and, when the series is split, its totals per
    value of the split dimension. `has_data` is False for a day before the first day with data."""

    day: date
    measures: Measures
    split: dict[str, Measures] = {}
    has_data: bool = True


class BreakdownLine(BaseModel):
    """One value of a breakdown (and, split by a second dimension, one pair of values)."""

    value: str
    then: str | None = None
    measures: Measures


class Change(BaseModel):
    """A figure against the same figure for the previous period. `delta` is None when either is
    unknown; `percent` is None also when the previous figure is zero."""

    current: float | None
    previous: float | None
    delta: float | None
    percent: float | None


class Period(BaseModel):
    """A span of Chicago days, first and last included."""

    first: date
    last: date


class PeriodSummary(BaseModel):
    """A period's totals with the previous period's for comparison, and how much of each the
    data covers. `previous_totals` is None unless the data covers all of the previous period."""

    period: Period
    coverage: Coverage
    totals: Measures
    previous: Period
    previous_coverage: Coverage
    previous_totals: Measures | None
    filters: dict[HistoryDimension, list[str]] = {}


class HourCell(BaseModel):
    """The spend in one hour of one weekday (0 Monday .. 6 Sunday) of the display zone, summed
    over every such hour of a period."""

    weekday: int
    hour: int
    usd: float | None


class HourGrid(BaseModel):
    """Spend by weekday and hour over `period` (an hour with none has no cell). `clipped`: the
    period was longer than the grid reads, so `period` is its last days only."""

    period: Period
    cells: list[HourCell]
    read_at: datetime
    clipped: bool


DEFAULT_RANGE = RangePreset.D30


class HistoryChoice(NamedTuple):
    """Everything the viewer chose on a history page."""

    range: RangePreset = DEFAULT_RANGE
    first: date | None = None
    last: date | None = None
    measure: TrendMeasure = TrendMeasure.USD
    filters: Mapping[HistoryDimension, tuple[str, ...]] = {}
    group: TrendGroup = TrendGroup.DAY
    stack: StackBy = StackBy.PARTS


class Series(NamedTuple):
    """One stacked part of every bar: the key its values are found by, its label and its color
    class."""

    key: str
    label: str
    color: str


class Bucket(NamedTuple):
    """One bar: its first day, each part summed over its days, and whether it holds only a part
    of its day, week or month (today is in it, or the range starts or ends inside it)."""

    start: date
    values: dict[str, float | None]
    partial: bool


class TokenBar(NamedTuple):
    """One bar of the tokens view's charts: its first day, the bar's totals and what caching
    saved at least over it."""

    start: date
    totals: Measures
    saved: float | None
    partial: bool


class TokenRow(NamedTuple):
    """One value of a dimension over the period: its totals and its tokens per day."""

    value: str
    totals: Measures
    daily: list[int | None]
