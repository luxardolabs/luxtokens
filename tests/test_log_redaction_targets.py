"""app_logging.scrub on what any client can put in a request target: a long one (signed out
included) is scrubbed in linear time, never stalling the event loop the access log runs on, and an
address whose domain is not ASCII (an IDN) is masked like any other."""

import io
import logging
import time
from collections.abc import Iterator
from typing import Any, cast
from urllib.parse import quote, unquote

import pytest
import uvicorn
from uvicorn.protocols.utils import get_path_with_query_string

from app.core.app_logging import EMAIL_MASK, scrub
from app.core.config import settings
from app.core.logging_config import configure_logging

# h11's default cap on a request head (uvicorn's h11_max_incomplete_event_size): any client,
# signed in or not, can send a target this long, and uvicorn writes it to the access log at INFO.
TARGET_LEN = 16 * 1024


@pytest.fixture
def app_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[io.StringIO]:
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {}
    for n in names:
        logger = logging.getLogger(n)
        saved[n] = (list(logger.handlers), logger.propagate, logger.level)
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    configure_logging(
        service="luxtokens",
        version=settings.build_version,
        environment=settings.environment,
        redact=scrub,
    )
    uvicorn.Config("app.main:app", log_config=None)
    yield out
    for n, (handlers, propagate, level) in saved.items():
        logger = logging.getLogger(n)
        logger.handlers[:] = handlers
        logger.propagate = propagate
        logger.setLevel(level)


def _access(target: str) -> None:
    path, _, query = target.partition("?")
    scope: dict[str, Any] = {
        "path": path,
        "root_path": "",
        "query_string": query.encode(),
    }
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d',
        "192.0.2.1:5000",
        "GET",
        get_path_with_query_string(cast(Any, scope)),
        "1.1",
        302,
    )
    for handler in logging.getLogger().handlers:
        handler.flush()


def _timed(target: str) -> float:
    t0 = time.perf_counter()
    _access(target)
    return time.perf_counter() - t0


def test_control_a_long_target_with_no_email_class_run_is_cheap(
    app_logging: io.StringIO,
) -> None:
    # '/' breaks every run of the local-part class: no backtracking.
    took = _timed("/" + "a/" * (TARGET_LEN // 2))
    assert took < 0.25, took


def test_a_long_target_is_scrubbed_in_linear_time(
    app_logging: io.StringIO,
) -> None:
    # One unbroken run of address characters with no '@' (the worst case for a backtracking
    # pattern).
    took = _timed("/" + "a" * TARGET_LEN)
    assert took < 0.25, f"one access line took {took:.2f}s in the redactor"


def test_control_an_ascii_address_is_masked(app_logging: io.StringIO) -> None:
    _access("/trends?user=" + quote("partner@example.com", safe=""))
    assert "partner" not in app_logging.getvalue()
    assert EMAIL_MASK in app_logging.getvalue()


def test_an_idn_address_in_the_user_filter_is_masked(
    app_logging: io.StringIO,
) -> None:
    email = "partner@bücher.example"
    _access("/trends?user=" + quote(email, safe=""))
    assert email not in unquote(app_logging.getvalue())
