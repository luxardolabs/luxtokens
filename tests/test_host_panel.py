"""A host's panel: CPU and memory as stacked bands on a fixed 0-100% scale, x by time over the
span, and swap as a line over the memory bands."""

from datetime import UTC, datetime, timedelta

from app.models.enum_model import HostBand
from app.schemas.usage_schema import BandSeries, HostMetrics, MetricPoint
from app.services.views.dashboard_view_service import (
    HOST_HEIGHT,
    HOST_WIDTH,
    NO_DATA,
    host_panel,
)

END = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)
BOTTOM = float(HOST_HEIGHT - 1)  # 0%
TOP = 1.0  # 100%


def _coords(points: str) -> list[tuple[float, float]]:
    return [(float(x), float(y)) for x, y in (p.split(",") for p in points.split())]


def _y(percent: float) -> float:
    return round(HOST_HEIGHT - 1 - percent / 100.0 * (HOST_HEIGHT - 2), 1)


def _series(band: HostBand, *values: tuple[timedelta, float]) -> BandSeries:
    return BandSeries(
        band=band, points=[MetricPoint(at=END - ago, value=v) for ago, v in values]
    )


def test_bands_stack_each_on_the_ones_before_it() -> None:
    six, now = timedelta(hours=6), timedelta(0)
    panel = host_panel(
        HostMetrics(
            host="host10.example.net",
            cpu=[
                _series(HostBand.USER, (six, 10.0), (now, 20.0)),
                _series(HostBand.SYSTEM, (six, 5.0), (now, 10.0)),
                _series(HostBand.IOWAIT, (now, 30.0)),  # no point six hours ago
            ],
        ),
        END,
    )
    user, system, iowait = panel.cpu_bands
    assert [b.band for b in panel.cpu_bands] == [
        HostBand.USER,
        HostBand.SYSTEM,
        HostBand.IOWAIT,
    ]
    # Top edge left to right, then the bottom edge back.
    assert _coords(user.points) == [
        (0.0, _y(10)),
        (float(HOST_WIDTH), _y(20)),
        (float(HOST_WIDTH), BOTTOM),
        (0.0, BOTTOM),
    ]
    assert _coords(system.points) == [
        (0.0, _y(15)),
        (float(HOST_WIDTH), _y(30)),
        (float(HOST_WIDTH), _y(20)),
        (0.0, _y(10)),
    ]
    # A band with no point at a time adds nothing there: iowait is flat on system six hours ago.
    assert _coords(iowait.points) == [
        (0.0, _y(15)),
        (float(HOST_WIDTH), _y(60)),
        (float(HOST_WIDTH), _y(30)),
        (0.0, _y(15)),
    ]
    assert panel.cpu_label == "60%"  # user + system + iowait at the latest time
    assert panel.host_short == "host10"


def test_memory_is_used_then_cache_with_swap_as_a_line() -> None:
    now = timedelta(0)
    panel = host_panel(
        HostMetrics(
            host="host10.example.net",
            mem=[
                _series(HostBand.USED, (now, 30.4)),
                _series(HostBand.CACHE, (now, 50.0)),
            ],
            swap=[MetricPoint(at=END, value=45.0)],
        ),
        END,
    )
    assert [b.band for b in panel.mem_bands] == [HostBand.USED, HostBand.CACHE]
    assert panel.mem_label == "30%"  # used, not used + cache
    assert _coords(panel.mem_bands[1].points)[0] == (float(HOST_WIDTH), _y(80.4))
    assert _coords(panel.swap_points) == [(float(HOST_WIDTH), _y(45))]
    assert panel.swap_label == "45%"


def test_a_host_with_no_data_shows_no_bands_and_a_dash() -> None:
    panel = host_panel(HostMetrics(host="host11.example.net"), END)
    assert (panel.cpu_label, panel.mem_label) == (NO_DATA, NO_DATA)
    assert (panel.cpu_size, panel.mem_size, panel.swap_label) == ("", "", "")
    assert panel.cpu_bands == [] and panel.mem_bands == []
    assert panel.swap_points == ""


def test_sizes_say_what_the_percentages_are_of() -> None:
    now = timedelta(0)
    panel = host_panel(
        HostMetrics(
            host="host10.example.net",
            cpu=[_series(HostBand.USER, (now, 21.0))],
            mem=[_series(HostBand.USED, (now, 30.0))],
            cores=32,
            mem_used_bytes=int(38.2 * 1024**3),
            mem_total_bytes=125 * 1024**3,
        ),
        END,
    )
    assert (panel.cpu_label, panel.cpu_size) == ("21%", "of 32 cores")
    assert (panel.mem_label, panel.mem_size) == ("30%", "38.2 / 125 GB")


def test_values_outside_0_to_100_are_clamped() -> None:
    now = timedelta(0)
    panel = host_panel(
        HostMetrics(
            host="host10.example.net",
            cpu=[_series(HostBand.USER, (now, -3.0))],
            mem=[_series(HostBand.USED, (now, 104.0))],
            swap=[MetricPoint(at=END, value=140.0)],
        ),
        END,
    )
    assert _coords(panel.cpu_bands[0].points)[0][1] == BOTTOM
    assert _coords(panel.mem_bands[0].points)[0][1] == TOP
    assert _coords(panel.swap_points)[0][1] == TOP
