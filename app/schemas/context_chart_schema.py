"""A chart of the agents' context over time, in SVG units: one line per agent, a mark per
compaction, gridlines at round values. Built by chart_view_service.context_chart; drawn by the
`context_chart` macro (app/templates/web/macros/ui.html)."""

from pydantic import BaseModel


class ContextLine(BaseModel):
    """One agent's line: its path, its model's color index, whether it is a session's main agent
    (a subagent's line is thinner and dashed), and what its tooltip names."""

    path: str
    color: int
    main: bool
    host_short: str
    repo: str
    label: str
    peak: int


class ContextMark(BaseModel):
    """A compaction: where it left the context, and the context before and after."""

    x: float
    y: float
    trigger: str
    before: int | None
    after: int | None


class ContextGrid(BaseModel):
    """A gridline: its y, its height in percent of the plot (for its HTML label), and the value
    it marks."""

    y: float
    percent: float
    value: float


class ContextChart(BaseModel):
    width: float
    height: float
    lines: list[ContextLine]
    marks: list[ContextMark]
    grid: list[ContextGrid]
    # The warning level (85% of the window), when the scale reaches it.
    warn: ContextGrid | None
    peak: int
