"""The agents' context over time, as a chart: one line per agent (x by time over the chart's
span, y by tokens on a scale from 0 to a round value at or above the highest point), a mark
where each compaction left its session's context (where it was, when what it left is not known),
gridlines at the scale's top and middle, and
the fleet's warning level when the scale reaches it. Pure: series in, SVG units out."""

from datetime import datetime, timedelta

from app.schemas.context_chart_schema import (
    ContextChart,
    ContextGrid,
    ContextLine,
    ContextMark,
)
from app.schemas.insights_schema import AgentSeries, CompactionRow, ContextPoint
from app.services.core.usage_order_core_service import host_names, model_color
from app.services.views.chart_view_service import nice_ceiling

# How a compaction started, in words: Claude Code's `trigger` values.
TRIGGER_LABELS = {"auto": "automatic", "manual": "you asked"}


def trigger_label(trigger: str) -> str:
    """A compaction's trigger as the page says it; an unknown one with its underscores as spaces."""
    return TRIGGER_LABELS.get(trigger, trigger.replace("_", " "))


# Every current model has a 1M-token window; the fleet warns at 85% of it.
CONTEXT_WINDOW = 1_000_000
CONTEXT_RED = 0.85
WARN_TOKENS = int(CONTEXT_WINDOW * CONTEXT_RED)
# The scale's top is never below this, so a quiet hour's few thousand tokens do not fill it.
MIN_TOP = 100_000
# The lines one chart draws: main agents before subagents, each kind's seen last first.
LINES_SHOWN = 100
# The plot keeps a pixel clear at the top and bottom, so a line at 0 or at the top shows.
EDGE = 1.0


def _x(at: datetime, start: datetime, stop: datetime, width: float) -> float:
    span = (stop - start).total_seconds()
    share = (at - start).total_seconds() / span if span > 0 else 1.0
    return round(min(max(share, 0.0), 1.0) * width, 1)


def _y(tokens: float, top: float, height: float) -> float:
    share = min(max(tokens / top, 0.0), 1.0) if top > 0 else 0.0
    return round(height - EDGE - share * (height - 2 * EDGE), 1)


def _grid(value: float, top: float, height: float) -> ContextGrid:
    return ContextGrid(
        y=_y(value, top, height),
        percent=round(value / top * 100, 2) if top > 0 else 0.0,
        value=value,
    )


def _run(points: list[tuple[float, float]]) -> str:
    """One unbroken run of a line; a lone point is a short level stroke so it shows."""
    if len(points) == 1:
        x, y = points[0]
        points = [(x - 1.0, y), (x + 1.0, y)]
    head, *rest = points
    return f"M{head[0]},{head[1]}" + "".join(f" L{x},{y}" for x, y in rest)


def _runs(points: list[ContextPoint], gap: timedelta) -> list[list[ContextPoint]]:
    """The points split wherever more than `gap` passes between two: an agent that made no
    request for a while has no context to draw there."""
    runs: list[list[ContextPoint]] = []
    for p in points:
        if runs and p.at - runs[-1][-1].at <= gap:
            runs[-1].append(p)
        else:
            runs.append([p])
    return runs


def _drawn(series: list[AgentSeries]) -> list[AgentSeries]:
    """The agents the chart draws, LINES_SHOWN at most, in the order given."""
    seen = [a for a in series if a.points]
    if len(seen) <= LINES_SHOWN:
        return seen
    newest = sorted(
        range(len(seen)),
        key=lambda i: (not seen[i].main, -seen[i].points[-1].at.timestamp()),
    )
    return [seen[i] for i in sorted(newest[:LINES_SHOWN])]


class ContextChartViewService:
    @staticmethod
    def chart(
        series: list[AgentSeries],
        compactions: list[CompactionRow],
        start: datetime,
        stop: datetime,
        width: float,
        height: float,
        gap: timedelta,
    ) -> ContextChart:
        """The chart of `series` over `[start, stop)`, with each compaction of the span marked
        at the context it left (its session's line, at its time), or the one it started from when
        it did not say what it left; one that said neither has no place and no mark. A line breaks
        where more than `gap` passes between two of its points."""
        return _chart(series, compactions, start, stop, width, height, gap)


def _chart(
    series: list[AgentSeries],
    compactions: list[CompactionRow],
    start: datetime,
    stop: datetime,
    width: float,
    height: float,
    gap: timedelta,
) -> ContextChart:
    drawn = _drawn(series)
    # A session left out has no line for its dots to stand on, nor a say in the scale.
    left_out = {a.session_id for a in series if a.points} - {
        a.session_id for a in drawn
    }
    series = drawn
    names = host_names(a.host for a in series)
    peak = max((p.tokens for a in series for p in a.points), default=0)
    top = nice_ceiling(max(peak, MIN_TOP))
    lines = [
        ContextLine(
            path=" ".join(
                _run(
                    [
                        (_x(p.at, start, stop, width), _y(p.tokens, top, height))
                        for p in run
                    ]
                )
                for run in _runs(a.points, gap)
            ),
            color=model_color(a.model),
            main=a.main,
            host_short=names[a.host],
            repo=a.repo,
            label=a.label,
            peak=max(p.tokens for p in a.points),
        )
        for a in series
    ]
    marks = [
        ContextMark(
            x=_x(c.at, start, stop, width),
            y=_y(level, top, height),
            trigger=trigger_label(c.trigger),
            before=c.before,
            after=c.after,
        )
        for c in compactions
        if start <= c.at < stop
        and c.session_id not in left_out
        and (level := c.before if c.after is None else c.after) is not None
    ]
    return ContextChart(
        width=width,
        height=height,
        lines=lines,
        marks=marks,
        grid=[_grid(top / 2, top, height), _grid(top, top, height)],
        warn=_grid(WARN_TOKENS, top, height) if top >= WARN_TOKENS else None,
        peak=peak,
    )
