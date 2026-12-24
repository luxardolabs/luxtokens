"""Spend windows start at Chicago midnight / Monday / the 1st, as UTC instants, never before the floor."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.services.core.usage_core_service import DATA_FLOOR, windows_for

CHICAGO = ZoneInfo("America/Chicago")


def test_today_starts_at_chicago_midnight_in_utc() -> None:
    # 2026-12-10 03:00Z is 21:00 CST on Dec 9: "today" is Dec 9, which began 06:00Z.
    win = windows_for(datetime(2026, 12, 10, 3, 0, tzinfo=UTC), CHICAGO)
    assert win.today == datetime(2026, 12, 9, 6, 0, tzinfo=UTC)


def test_week_starts_monday_and_month_on_the_first() -> None:
    win = windows_for(
        datetime(2026, 12, 10, 18, 0, tzinfo=UTC), CHICAGO
    )  # Thursday Dec 10
    assert win.week == datetime(2026, 12, 7, 6, 0, tzinfo=UTC)  # Monday Dec 7, CST
    assert win.month == datetime(2026, 12, 1, 6, 0, tzinfo=UTC)


def test_a_window_across_the_dst_change_uses_each_midnights_own_offset() -> None:
    # DST starts Sunday 2027-03-14. On Wednesday Mar 17 (CDT, -5) the week began Monday Mar 15
    # at midnight CDT (05:00Z) and the month began Mar 1 at midnight CST (06:00Z).
    win = windows_for(datetime(2027, 3, 17, 18, 0, tzinfo=UTC), CHICAGO)
    assert win.today == datetime(2027, 3, 17, 5, 0, tzinfo=UTC)
    assert win.week == datetime(2027, 3, 15, 5, 0, tzinfo=UTC)
    assert win.month == datetime(2027, 3, 1, 6, 0, tzinfo=UTC)


def test_no_window_starts_before_the_test_data_floor() -> None:
    win = windows_for(datetime(2026, 11, 20, 22, 0, tzinfo=UTC), CHICAGO)
    assert win.today == DATA_FLOOR
    assert win.week == DATA_FLOOR
    assert win.month == DATA_FLOOR
