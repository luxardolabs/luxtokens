"""What the Breakdowns page and the monthly report render. Every URL and figure is computed in the
view services; the templates only place them, and format each figure by its unit with the app's
template filters."""

from datetime import datetime

from pydantic import BaseModel

from app.schemas.trends_schema import (
    CustomRange,
    FilterChip,
    FilterGroup,
    Heatmap,
    LinkOption,
    StatCard,
)


class SortHead(BaseModel):
    """A column of the breakdowns table: its label, the URL that sorts by it (empty: it does not
    sort), whether it is the sort, and whether it holds figures (right-aligned)."""

    label: str
    url: str
    selected: bool
    num: bool = True


class BreakdownViewRow(BaseModel):
    """One row of the breakdowns table. `drill_url` filters the page to its value (and pair) and
    splits by the next dimension (empty: it opens nothing); `change` is the percent change in spend against the period
    before (None: not comparable), `trend` whether that is good or bad; `spark` the points of its
    spend per day in a 100 x 24 box."""

    value: str
    then: str | None
    drill_url: str
    usd: float | None
    change: float | None
    trend: str
    tokens: int | None
    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    cache_write_tokens: int | None
    sessions: int | None
    requests: int | None
    lines_added: int | None
    lines_removed: int | None
    commits: int | None
    spark: str


class ShareRow(BaseModel):
    """One part of the share chart: its name, its spend and its percent of the whole."""

    label: str
    usd: float | None
    percent: float | None


class BreakdownsView(BaseModel):
    """The Breakdowns page."""

    available: bool = True
    period_label: str
    compare_label: str
    coverage_note: str
    range_options: list[LinkOption]
    custom: CustomRange
    chips: list[FilterChip]
    clear_url: str
    repo_filter: FilterGroup | None
    filter_groups: list[FilterGroup]
    filters_open: bool
    stats: list[StatCard]
    by_options: list[LinkOption]
    then_options: list[LinkOption]
    title: str
    heads: list[SortHead]
    rows: list[BreakdownViewRow]
    share: list[ShareRow]
    requests_note: str
    read_at: datetime
    stale: bool


class ReportLine(BaseModel):
    """One of a report's largest repos, models or hosts (or busiest days): its name, the page it
    opens (Trends over the month, filtered to it; empty: none), its spend and its share of the month's."""

    label: str
    url: str
    usd: float | None
    percent: float | None


class ReportTop(BaseModel):
    title: str
    lines: list[ReportLine]


class ReportView(BaseModel):
    """The monthly report. `note` says what the month's days cover (to date, or where the data
    starts); `before_data`: the month ends before the data starts, so it shows nothing else."""

    available: bool = True
    title: str
    period_label: str
    previous_url: str
    next_url: str
    note: str
    before_data: bool
    compare_label: str
    stats: list[StatCard]
    tops: list[ReportTop]
    busiest: list[ReportLine]
    calendar: Heatmap | None
    breakdowns_url: str
    trends_url: str
    read_at: datetime | None
    stale: bool
