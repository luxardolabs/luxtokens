"""Route names resolved with no request (app/core/route_urls.py, emitted by luxarch): the app's
own health path for the Host gate, and the module's refusals on a small route table of its own."""

import importlib.util
from collections.abc import Iterator

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

import app.main as entry
from app.core import route_urls
from app.core.route_urls import (
    RouteParamRefused,
    RouteUrlsNotBound,
    absolute_url,
    bind_route_urls,
    route_path,
)


def _ok(_request: object) -> PlainTextResponse:
    return PlainTextResponse("ok")


TABLE = Starlette(
    routes=[
        Route("/u/{slug}", _ok, name="users.show"),
        Route("/files/{p:path}", _ok, name="files.show"),
        Route("/n/{n:int}", _ok, name="numbers.show"),
    ]
)


@pytest.fixture
def table() -> Iterator[None]:
    """The small table bound for one test, the app's own bound again after it."""
    bind_route_urls(TABLE)
    yield
    bind_route_urls(entry.app)


def test_the_host_gate_s_health_path_comes_from_its_route_name() -> None:
    assert route_path("health.live") == "/health/live"
    assert route_path("health.ready") == "/health/ready"


def test_an_unknown_name_raises_instead_of_a_dead_link() -> None:
    with pytest.raises(Exception, match="no-such"):
        route_path("no-such.route")


def test_resolving_before_bind_raises() -> None:
    """A fresh copy of the module (a process whose entry point has not bound the app yet)."""
    spec = importlib.util.spec_from_file_location(
        "fresh_route_urls", route_urls.__file__
    )
    assert spec is not None and spec.loader is not None
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    with pytest.raises(fresh.RouteUrlsNotBound):
        fresh.route_path("health.live")
    assert (
        fresh.RouteUrlsNotBound is not RouteUrlsNotBound
    )  # its own copy, not the app's


def test_parameters_are_percent_encoded(table: None) -> None:
    assert route_path("users.show", slug="a b?c#d") == "/u/a%20b%3Fc%23d"
    assert route_path("files.show", p="a/b/c.txt") == "/files/a/b/c.txt"


def test_a_slash_into_a_plain_parameter_is_refused(table: None) -> None:
    with pytest.raises(RouteParamRefused, match="'slug'"):
        route_path("users.show", slug="a/b")


def test_a_dot_segment_is_refused(table: None) -> None:
    with pytest.raises(RouteParamRefused, match="'slug'"):
        route_path("users.show", slug="..")
    with pytest.raises(RouteParamRefused, match="'p'"):
        route_path("files.show", p="../admin")
    assert route_path("users.show", slug="a.b") == "/u/a.b"  # a dot inside a segment


def test_a_value_the_convertor_refuses_is_not_called_a_slash_problem(
    table: None,
) -> None:
    # Starlette's int convertor asserts a value is not negative: no "/", so the refusal stands.
    with pytest.raises(AssertionError):
        route_path("numbers.show", n=-1)


@pytest.mark.parametrize(
    ("base", "url"),
    [
        ("https://luxtokens.example.net", "https://luxtokens.example.net/u/me"),
        ("https://example.com/prefix/", "https://example.com/prefix/u/me"),
    ],
)
def test_an_absolute_url_joins_the_base_and_the_path(
    table: None, base: str, url: str
) -> None:
    assert absolute_url(base, "users.show", slug="me") == url


@pytest.mark.parametrize(
    "base",
    [
        "luxtokens.example.net",
        "ftp://example.com",
        "https://example.com/?q=1",
        "https://example.com/#top",
        "https://example.com:port",
        "https://exa mple.com",
    ],
)
def test_a_base_that_is_not_an_absolute_http_url_is_refused(
    table: None, base: str
) -> None:
    with pytest.raises(ValueError, match="base_url"):
        absolute_url(base, "users.show", slug="me")
