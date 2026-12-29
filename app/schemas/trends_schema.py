"""What the history pages render: navigation, the range and filter controls, figures compared
with the previous period, and charts. Every URL and every chart coordinate is computed in the
view service; the templates only place them, and format each figure by its `unit` ("usd",
"count" or "percent") with the app's template filters."""

from datetime import date, datetime

from pydantic import BaseModel

USD = "usd"
COUNT = "count"
PERCENT = "percent"


class LinkOption(BaseModel):
    """One choice among several, as a link: its label, the URL that chooses it, and whether it
    is the chosen one. The library's `tabs` draws a row of them (an item there may have an icon)."""

    label: str
    url: str
    active: bool
    icon: str = ""


class FilterChip(BaseModel):
    """One active filter value, and the URL without it."""

    dimension: str
    value: str
    remove_url: str


class FilterGroup(BaseModel):
    """A dimension's values in the period, each a link that adds or removes it as a filter."""

    dimension: str
    values: list[LinkOption]


class HiddenField(BaseModel):
    """A query parameter the custom-range form carries along unchanged."""

    name: str
    value: str


class CustomRange(BaseModel):
    """The custom-range form: its action, the chosen days, the days it may pick from, and the
    other choices it keeps."""

    action: str
    first: date
    last: date
    earliest: date
    latest: date
    hidden: list[HiddenField]


class StatCard(BaseModel):
    """One figure for the period and the same figure for the previous period. `metric` names
    its color (spend, tokens, sessions, lines, commits). `change` is the percent change (None
    when either is unknown or the previous is zero); `trend` is "good", "bad" or "flat" by what
    the metric means (more spend is bad, more commits good); `note` replaces the comparison when
    there is none."""

    metric: str
    label: str
    value: float | None
    unit: str
    previous: float | None
    change: float | None
    trend: str
    note: str


class ChartSegment(BaseModel):
    """One stacked part of a bar: its place in the SVG's units, its color class, and what its
    tooltip says."""

    y: float
    height: float
    color: str
    label: str
    value: float | None


class ChartColumn(BaseModel):
    """One bar. `partial`: it holds only a part of its day, week or month."""

    x: float
    width: float
    label: str
    total: float | None
    segments: list[ChartSegment]
    partial: bool = False


class ChartTick(BaseModel):
    """A gridline: its height in percent of the plot (for its HTML label), its y in the SVG's
    units, and the value it marks."""

    percent: float
    y: float
    value: float


class ChartKey(BaseModel):
    """One legend entry: its label and color class."""

    label: str
    color: str


class TableRow(BaseModel):
    """One row of a chart's table: the column's label, its total and each series' value."""

    label: str
    total: float | None
    values: list[float | None]


class BarChart(BaseModel):
    """A stacked bar chart in an SVG of `width` x `height` units with HTML labels around it,
    and the same figures as a table."""

    width: float
    height: float
    unit: str
    columns: list[ChartColumn]
    ticks: list[ChartTick]
    x_labels: list[str]
    keys: list[ChartKey]
    table_heads: list[str]
    table: list[TableRow]
    # Nothing in the range at all; or figures, none of them known and above zero.
    empty: bool
    undrawn: bool = False
    # A line over the bars (a moving average): its SVG points and its legend label.
    line_points: str = ""
    line_label: str = ""


class HeatCell(BaseModel):
    """One square of a heatmap: its place in the SVG's units, its shade (0 none .. 4 the most,
    by quartile), its tooltip and, when it has one, the URL it opens. A cell is `size` tall and
    `width` wide (`size` when it has none). A square with a value is
    filled continuously along the heat scale: `stop` is the segment it falls in (0: h1-h2,
    1: h2-h3, 2: h3-h4) and `t` how far along it, in percent."""

    x: float
    y: float
    size: float
    width: float | None = None
    level: int
    stop: int = 0
    t: float = 0.0
    label: str
    value: float | None
    url: str = ""
    # An hour's tooltip with its 12-hour form first ("Tue 9 AM (09:00)"); shown in place of label.
    label12: str | None = None


class HeatLabel(BaseModel):
    """A row or column label of a heatmap, at its place in the SVG's units. An hour's label has
    its 12-hour form too (`text12`); the reader's clock setting shows one."""

    text: str
    x: float
    y: float
    text12: str | None = None


class Heatmap(BaseModel):
    """A grid of shaded squares in an SVG of `width` x `height` units, its row and column
    labels, and the value each shade starts at (its legend). A `full` one spans its row at any
    width."""

    width: float
    height: float
    full: bool = False
    calendar: bool = False
    """A calendar, its latest week at the right: a narrow screen opens it there."""
    unit: str
    cells: list[HeatCell]
    row_labels: list[HeatLabel]
    col_labels: list[HeatLabel]
    levels: list[float]
    empty: bool


class PulseRow(BaseModel):
    """A fixed comparison at the top of the page (this week against last week, this month so
    far against the same days of last month), under the viewer's filters."""

    label: str
    span: str
    figures: list[StatCard]


class TokenTableRow(BaseModel):
    """One value of a dimension in a token table: its link that filters the page to it (empty: none), its
    tokens by type, the cache's share of its prompt, its spend, and its tokens per day as the
    points of a line (`spark`, in a 100 x 24 box)."""

    value: str
    filter_url: str
    tokens: int | None
    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    cache_write_tokens: int | None
    hit_rate: float | None
    usd: float | None
    spark: str


class TokenTable(BaseModel):
    """The period's tokens per value of one dimension, the most first."""

    title: str
    rows: list[TokenTableRow]


class TokensView(BaseModel):
    """What Trends adds when its measure is tokens: each type and what the cache did, against
    the period before; what caching saved at least, and tokens per dollar, per bar; and the
    tokens per repo, model and host."""

    cards: list[StatCard]
    saved_chart: BarChart
    per_dollar_chart: BarChart
    # The most rows each table shows.
    table_rows: int
    tables: list[TokenTable]


class TrendsView(BaseModel):
    """The Trends page."""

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
    run_rate: float | None
    measure_options: list[LinkOption]
    group_options: list[LinkOption]
    stack_options: list[LinkOption]
    chart_title: str
    chart: BarChart
    pulse: list[PulseRow]
    calendar_title: str
    calendar: Heatmap
    hours: Heatmap
    hours_note: str
    # When the hours were read, when they are an earlier read's (a new one failed).
    hours_held_at: datetime | None = None
    # Set when the measure is tokens.
    tokens: TokensView | None = None
    read_at: datetime
    stale: bool


class TrendsUnavailable(BaseModel):
    """The store could not be read for days the history does not hold yet."""

    available: bool = False
    reason: str
