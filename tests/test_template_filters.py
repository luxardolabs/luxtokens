"""Display filters: money to the cent or tenth of a cent, counts, durations, ages; – for unknown."""

from datetime import UTC, datetime, timedelta

from app.web.template_filters import (
    age,
    compact,
    count,
    duration,
    ktokens,
    signed,
    usd,
    usd_fine,
)


def test_usd_is_always_two_places() -> None:
    assert usd(0.0625958) == "$0.06"
    assert usd(2.1707) == "$2.17"
    assert usd(1234.5) == "$1,234.50"
    assert usd(None) == "–"  # unknown (a dirty sum), never a figure


def test_usd_fine_is_always_three_places() -> None:
    assert usd_fine(0.0625958) == "$0.063"
    assert usd_fine(0.0004) == "$0.000"
    assert usd_fine(1.2) == "$1.200"
    assert usd_fine(None) == "–"


def test_a_negative_amount_puts_the_sign_before_the_dollar() -> None:
    # Cache writes can outweigh reads, so "saved" can be negative.
    assert usd(-0.123) == "-$0.12"
    assert usd(-1234.5) == "-$1,234.50"
    assert usd(-0.001) == "$0.00"  # rounds to zero: never "-$0.00"
    assert usd_fine(-0.0123) == "-$0.012"
    assert usd_fine(-0.0001) == "$0.000"


def test_context_is_always_thousands_to_one_place() -> None:
    assert ktokens(145_000) == "145.0k"
    assert ktokens(93_600) == "93.6k"
    assert ktokens(1_234_567) == "1,234.6k"
    assert ktokens(None) == "–"  # unknown (a dirty count), never a figure


def test_count_is_a_whole_number_with_separators() -> None:
    assert count(1124) == "1,124"
    assert count(188) == "188"
    assert count(None) == "–"


def test_compact_counts() -> None:
    assert compact(238077) == "238k"
    assert compact(55534265) == "55.5M"
    assert compact(None) == "–"


def test_a_duration_takes_the_largest_readable_unit() -> None:
    assert duration(640) == "640ms"
    assert duration(6_100) == "6.1s"
    assert duration(744_000) == "12.4m"
    assert duration(5_400_000) == "1.5h"
    assert duration(None) == "–"


def test_a_duration_picks_its_unit_after_rounding() -> None:
    assert duration(999.6) == "1.0s"  # never "1000ms"
    assert duration(59_960) == "1.0m"  # never "60.0s"
    assert duration(3_599_000) == "1.0h"  # never "60.0m"
    assert duration(999.4) == "999ms"  # control: below the edge keeps its unit


def test_a_signed_count_is_a_bare_dash_when_unknown() -> None:
    assert signed(1234, "+") == "+1.2k"
    assert signed(340, "−") == "−340"
    assert signed(None, "+") == "–"  # never "+–"


def test_an_age_is_its_largest_whole_unit() -> None:
    now = datetime(2026, 11, 21, 22, 0, tzinfo=UTC)
    assert age(now - timedelta(seconds=36), now) == "36s"
    assert age(now - timedelta(seconds=299), now) == "4m"  # never "5m": whole units
    assert age(now - timedelta(hours=2, minutes=59), now) == "2h"
    assert age(now - timedelta(days=3), now) == "3d"


def test_control_a_time_ahead_of_now_is_zero_seconds() -> None:
    now = datetime(2026, 11, 21, 22, 0, tzinfo=UTC)
    assert age(now + timedelta(seconds=5), now) == "0s"  # a host clock running fast
