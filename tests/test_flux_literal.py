"""Query values become typed Flux literals; nothing else can reach a query."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.clients.influx_client import AnyOf, flux_literal, render


def test_a_datetime_is_an_rfc3339_utc_time_literal() -> None:
    cst = timezone(timedelta(hours=-6))
    assert (
        flux_literal(datetime(2026, 11, 20, 14, 38, tzinfo=cst))
        == "2026-11-20T20:38:00.000000Z"
    )


def test_any_of_is_an_equality_or_storage_can_push_down() -> None:
    assert (
        render("filter(fn: (r) => x and params.h)", {"h": AnyOf("host", ("a", "b"))})
        == 'filter(fn: (r) => x and (r.host == "a" or r.host == "b"))'
    )
    assert flux_literal(AnyOf("host", ("a",))) == '(r.host == "a")'


def test_any_of_with_no_values_matches_nothing() -> None:
    assert flux_literal(AnyOf("host", ())) == "false"


def test_any_of_escapes_each_value_like_any_string() -> None:
    hostile = 'x") or true or (r.host == "'
    assert flux_literal(AnyOf("host", (hostile,))) == (
        '(r.host == "x\\") or true or (r.host == \\"")'
    )
    assert flux_literal(AnyOf("host", ("a${b}",))) == '(r.host == ("a$" + "{b}"))'


@pytest.mark.parametrize(
    "column", ["", "host) or true or (r.x", "1host", "a.b", "host name"]
)
def test_any_of_refuses_a_column_that_is_not_a_plain_name(column: str) -> None:
    with pytest.raises(ValueError, match="not a Flux column name"):
        flux_literal(AnyOf(column, ("a",)))


def test_a_timedelta_is_a_whole_second_duration_literal() -> None:
    assert flux_literal(timedelta(minutes=5)) == "300s"
    assert (
        render("every: params.every", {"every": timedelta(hours=1)}) == "every: 3600s"
    )


@pytest.mark.parametrize(
    "value", [timedelta(0), timedelta(seconds=-60), timedelta(milliseconds=1500)]
)
def test_a_duration_that_is_not_a_positive_whole_second_count_is_refused(
    value: timedelta,
) -> None:
    with pytest.raises(ValueError, match="positive whole number of seconds"):
        flux_literal(value)


def test_a_naive_datetime_is_refused() -> None:
    with pytest.raises(ValueError, match="aware"):
        flux_literal(datetime(2026, 11, 20, 20, 38))  # noqa: DTZ001 — the refusal is the point


def test_a_string_is_escaped_so_it_cannot_close_the_literal() -> None:
    hostile = 'x") |> drop(columns: ["_value"]) //'
    rendered = render("r.tag == params.v", {"v": hostile})
    assert rendered == 'r.tag == "x\\") |> drop(columns: [\\"_value\\"]) //"'


def test_a_string_param_cannot_run_flux_interpolation() -> None:
    """Flux evaluates `${...}` inside a string literal ("x${string(v: 1 + 1)}y" reads x2y on
    the production InfluxDB), and refuses `\\$` before anything but `{`: the value is cut after each `$`."""
    assert render("x = params.v", {"v": "a${b}"}) == 'x = ("a$" + "{b}")'
    assert flux_literal("$") == '"$"'
    assert flux_literal("$$") == '("$" + "$")'
    assert flux_literal('$"\\') == '("$" + "\\"\\\\")'
    assert flux_literal("") == '""'


def test_a_non_ascii_string_is_written_as_itself() -> None:
    """Flux has no \\u escape ("caf\\u00e9" fails to compile on the production InfluxDB)."""
    assert render("x = params.v", {"v": "café"}) == 'x = "café"'


def test_backslash_and_line_breaks_are_escaped_and_other_controls_refused() -> None:
    assert flux_literal("a\\b\n\t") == '"a\\\\b\\n\\t"'
    with pytest.raises(ValueError, match="control character"):
        flux_literal("a\x00b")


def test_an_int_is_a_number_and_a_bool_is_refused() -> None:
    assert flux_literal(8) == "8"
    with pytest.raises(TypeError):
        flux_literal(True)


def test_a_list_of_strings_is_an_array_of_escaped_strings() -> None:
    assert (
        flux_literal(["host10.example.net", 'x"]']) == '["host10.example.net", "x\\"]"]'
    )
    with pytest.raises(TypeError):
        flux_literal(["a", 1])


def test_a_param_the_call_does_not_give_is_refused() -> None:
    with pytest.raises(KeyError, match="params.start"):
        render("range(start: params.start)", {})


def test_every_param_is_replaced() -> None:
    flux = "from(bucket: params.bucket) |> range(start: params.start) |> limit(n: params.n)"
    out = render(
        flux, {"bucket": "system", "start": datetime(2026, 11, 20, tzinfo=UTC), "n": 3}
    )
    assert (
        out
        == 'from(bucket: "system") |> range(start: 2026-11-20T00:00:00.000000Z) |> limit(n: 3)'
    )
