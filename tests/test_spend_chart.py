"""The spend chart stacks one band per model family, biggest at the bottom, on one scale; each
band's top edge is a monotone cubic through its buckets (no band ever rises past the band above it
or dips below the one beneath), filled with a gradient and edged with a line."""

import math
import re
from datetime import UTC, datetime, timedelta

from app.schemas.usage_schema import SparkPoint
from app.services.core.usage_order_core_service import OTHER_LABEL
from app.services.views.dashboard_view_service import (
    CHART_HEIGHT,
    CHART_WIDTH,
    MAX_LAYERS,
    OTHER_COLOR,
    spend_chart,
)

T0 = datetime(2026, 11, 20, 21, 0, tzinfo=UTC)


def _p(minute: int, model: str, usd: float) -> SparkPoint:
    return SparkPoint(at=T0 + timedelta(minutes=minute), model=model, usd=usd)


Segment = tuple[tuple[float, float], ...]

_NUM = r"(-?[\d.]+),(-?[\d.]+)"


def _segments(path: str) -> list[Segment]:
    """A top line's cubic segments (`M x,y C x1,y1 x2,y2 x,y …`), each as its four points."""
    start = re.match(rf"M{_NUM}", path)
    assert start, path
    at = (float(start[1]), float(start[2]))
    out: list[Segment] = []
    for c in re.finditer(rf"C{_NUM} {_NUM} {_NUM}", path):
        pts = [(float(c[i]), float(c[i + 1])) for i in (1, 3, 5)]
        out.append((at, pts[0], pts[1], pts[2]))
        at = pts[2]
    return out


def _knot_ys(path: str) -> list[float]:
    """The y of each bucket the line passes through: its start and every segment's end."""
    segments = _segments(path)
    if not segments:
        start = re.match(rf"M{_NUM}", path)
        assert start, path
        return [float(start[2])]
    return [segments[0][0][1]] + [seg[3][1] for seg in segments]


def _sample(path: str, per_segment: int = 16) -> list[float]:
    """The line's y at evenly spaced points along every segment."""
    ys = []
    for p0, p1, p2, p3 in _segments(path):
        for k in range(per_segment + 1):
            t = k / per_segment
            u = 1 - t
            ys.append(
                u**3 * p0[1]
                + 3 * u * u * t * p1[1]
                + 3 * u * t * t * p2[1]
                + t**3 * p3[1]
            )
    return ys


def _spiky() -> list[SparkPoint]:
    """72 buckets of three families: a sine, a spike, a run of zeros, a flat run."""
    points = []
    for i in range(72):
        opus = max(
            0.0, 2.2 * math.sin(i / 5.0) + 1.4 + (3.5 if i in (20, 21, 44) else 0)
        )
        sonnet = 0.0 if 30 < i < 38 else 0.6 + 0.5 * math.cos(i / 3.0)
        points += [
            _p(5 * i, "claude-opus-5-5", round(opus, 3)),
            _p(5 * i, "claude-sonnet-5-5", round(sonnet, 3)),
            _p(5 * i, "claude-haiku-5-5", 0.2 if i % 9 == 0 else 0.05),
        ]
    return points


def test_bands_stack_by_family_biggest_first() -> None:
    chart = spend_chart(
        [
            _p(0, "claude-sonnet-5-5", 1.0),
            _p(5, "claude-sonnet-5-5", 1.0),
            _p(0, "claude-opus-5-5", 3.0),
            _p(5, "claude-opus-5-5", 1.0),
        ]
    )
    assert [(layer.label, layer.usd) for layer in chart.layers] == [
        ("opus", 4.0),
        ("sonnet", 2.0),
    ]
    assert [layer.color for layer in chart.layers] == [1, 2]
    # The top band's upper edge reaches the peak (4.0 at the first bucket): the top of the box.
    top_edge = _knot_ys(chart.layers[1].line)
    assert top_edge[0] == CHART_HEIGHT - 1 - (CHART_HEIGHT - 2)
    # The bottom band's area closes along the baseline.
    assert chart.layers[0].area.endswith(f" 0.0,{CHART_HEIGHT - 1.0:.1f} Z")
    baseline = chart.layers[0].area.split(" L", 1)[1]
    assert set(re.findall(r",(-?[\d.]+)", baseline)) == {f"{CHART_HEIGHT - 1.0:.1f}"}
    assert chart.width == CHART_WIDTH


def test_a_band_wears_its_familys_color_not_its_rank() -> None:
    chart = spend_chart(
        [_p(0, "claude-haiku-5-5", 9.0), _p(0, "claude-sonnet-5-5", 1.0)]
    )
    assert [(layer.label, layer.color) for layer in chart.layers] == [
        ("haiku", 3),
        ("sonnet", 2),
    ]


def test_two_versions_of_one_family_share_a_band() -> None:
    chart = spend_chart([_p(0, "claude-opus-5-5", 1.0), _p(0, "claude-opus-5-0", 2.0)])
    assert [(layer.label, layer.usd) for layer in chart.layers] == [("opus", 3.0)]


def test_families_beyond_the_limit_merge_into_other() -> None:
    models = ["opus", "sonnet", "haiku", "fable", "claude-x", "claude-y"]
    chart = spend_chart([_p(0, m, float(10 - i)) for i, m in enumerate(models)])
    assert len(chart.layers) == MAX_LAYERS
    assert chart.layers[-1].label == OTHER_LABEL
    assert chart.layers[-1].color == OTHER_COLOR
    assert chart.layers[-1].usd == 7.0 + 6.0 + 5.0  # fable, claude-x, claude-y


def test_the_rate_is_the_last_hour_as_given_never_the_buckets() -> None:
    """The buckets cover 55-60 minutes (the newest is partial): the rate is the snapshot's
    last-hour sum, passed in."""
    points = [_p(5 * i, "claude-opus-5-5", 1.0) for i in range(24)]
    assert spend_chart(points, 12.0).rate_per_hour == 12.0
    assert spend_chart(points, None).rate_per_hour is None


def test_no_points_is_an_empty_chart() -> None:
    chart = spend_chart([], 0.0)
    assert chart.layers == []
    assert chart.rate_per_hour == 0.0


def test_each_band_is_a_gradient_area_under_a_smooth_line() -> None:
    chart = spend_chart(_spiky())
    for i, layer in enumerate(chart.layers):
        assert layer.line.startswith("M") and " C" in layer.line, layer.line[:40]
        assert layer.area.startswith(layer.line) and layer.area.endswith(" Z")
        assert layer.fade_id == f"spark-fade-{i + 1}"
        assert len(_knot_ys(layer.line)) == 72


def test_no_band_crosses_the_band_beneath_or_leaves_the_box() -> None:
    """Sampled along every curve: each band's top edge stays at or above (on screen) the top edge
    of the band beneath it, the bottom band's at or above the baseline, and every edge inside the
    box: the curves never invent spend below zero or past the scale."""
    chart = spend_chart(_spiky())
    floor = [CHART_HEIGHT - 1.0] * (71 * 17)
    for layer in chart.layers:
        ys = _sample(layer.line)
        assert len(ys) == len(floor)
        for y, below in zip(ys, floor, strict=True):
            assert y <= below + 1e-6, (layer.label, y, below)
            assert 1.0 - 1e-6 <= y <= CHART_HEIGHT - 1.0 + 1e-6, (layer.label, y)
        floor = ys


def test_a_flat_run_stays_flat_and_a_spike_does_not_overshoot() -> None:
    """Monotone: between two equal buckets the line is level, and next to a spike it never rises
    above the spike or sinks below its neighbours."""
    flat = spend_chart([_p(5 * i, "claude-opus-5-5", 2.0) for i in range(6)])
    assert set(_sample(flat.layers[0].line)) == {_knot_ys(flat.layers[0].line)[0]}
    values = [1.0, 1.0, 5.0, 1.0, 1.0]
    spike = spend_chart([_p(5 * i, "claude-opus-5-5", v) for i, v in enumerate(values)])
    line = spike.layers[0].line
    knots = _knot_ys(line)
    peak, low = min(knots), max(knots)
    assert all(peak - 1e-6 <= y <= low + 1e-6 for y in _sample(line))
