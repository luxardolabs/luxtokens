"""docs/DESIGN.md §14: the charts of a page stand one height, held on the stylesheet and the chart
views.

A bar chart's plot is as tall as a heatmap draws (seven rows of cells under their labels), in
either density, so Trends' bars per day, its hour map and its calendar read as one set.

Bite: set `.bar-chart .plot` to another height, or give the comfortable density a height that
reaches the bar chart's plot, and a test goes red.
"""

import re
from datetime import date
from pathlib import Path

from app.services.views.chart_view_service import ChartViewService, Day

CSS = (
    Path(__file__).resolve().parents[1] / "app" / "static" / "css" / "input.css"
).read_text()


def _heights(selector: str) -> list[float]:
    """Every `height: <n>px` declared in a rule whose selector is exactly `selector`."""
    rules = re.findall(r"(?m)^" + re.escape(selector) + r" \{([^}]*)\}", CSS)
    return [
        float(h)
        for body in rules
        for h in re.findall(r"(?<![-\w])height: ([\d.]+)px", body)
    ]


def _drawn_heights() -> set[float]:
    days = [
        Day(date(2026, 12, d), float(d), f"Dec {d}", f"/d/{d}") for d in range(1, 11)
    ]
    calendar = ChartViewService.calendar(days, "usd")
    hours = ChartViewService.hour_grid(
        {(w, h): 1.0 for w in range(7) for h in range(24)}, "usd"
    )
    return {hours.height, calendar.height}


def test_a_bar_charts_plot_is_as_tall_as_a_heatmap_draws() -> None:
    (drawn,) = _drawn_heights()
    assert _heights(".bar-chart .plot") == [drawn]


def test_the_comfortable_density_leaves_the_bar_charts_height_alone() -> None:
    for selector in re.findall(
        r'(?m)^(:root\[data-density="comfortable"\][^{]*\.plot) \{', CSS
    ):
        assert ".context-chart" in selector, (
            f"{selector} sets the bar chart's plot height too"
        )
