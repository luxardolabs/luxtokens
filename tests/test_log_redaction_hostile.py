"""app_logging.scrub on hostile request targets full of @ or %40 (uvicorn writes a path's @ as
%40): each is scrubbed in linear time, never stalling the event loop the access log runs on; an
address with an encoded dot is masked; text that is not an address (a package pin) is kept."""

import io
import logging
import time
from collections.abc import Iterator
from typing import Any, cast

import pytest
import uvicorn
from uvicorn.protocols.utils import get_path_with_query_string

from app.core.app_logging import scrub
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


def test_control_a_long_target_with_no_at_is_cheap(app_logging: io.StringIO) -> None:
    took = _timed("/" + "a" * TARGET_LEN)
    assert took < 0.25, took


def test_encoded_at_repeated_no_dot_is_cheap(app_logging: io.StringIO) -> None:
    # Every %40 sits inside the local-part class; the domain run (with %) is 253 long and has no
    # literal dot: each start tries ~16 '@' positions x 253 backtracks.
    took = _timed("/trends?user=" + "a%40" * (TARGET_LEN // 4))
    assert took < 0.25, f"one access line took {took:.2f}s in the redactor"


def test_percent40_only_is_cheap(app_logging: io.StringIO) -> None:
    took = _timed("/trends?user=" + "%40" * (TARGET_LEN // 3))
    assert took < 0.25, f"one access line took {took:.2f}s in the redactor"


def test_plain_at_repeated_is_cheap(app_logging: io.StringIO) -> None:
    took = _timed("/x@" + "a@" * (TARGET_LEN // 2))
    assert took < 0.25, f"one access line took {took:.2f}s in the redactor"


def test_long_dotted_domain_after_at_is_cheap(app_logging: io.StringIO) -> None:
    took = _timed("/x%40" + "a." * (TARGET_LEN // 2))
    assert took < 0.25, f"one access line took {took:.2f}s in the redactor"


def test_encoded_dot_in_domain_is_masked(app_logging: io.StringIO) -> None:
    _access("/trends?user=partner%40example%2Ecom")
    assert "partner" not in app_logging.getvalue()


def test_operator_text_not_overmasked(app_logging: io.StringIO) -> None:
    # A package pin / git ref / ssh target in a log line.
    logging.getLogger("app").warning("pinned luxarch@v17.2.0 and git@github.com:x/y")
    assert "luxarch@v17.2.0" in app_logging.getvalue()


def test_probe_scrub_direct_plain_at() -> None:
    s = "/x@" + "a@" * (TARGET_LEN // 2)
    t0 = time.perf_counter()
    scrub({"message": s})
    took = time.perf_counter() - t0
    assert took < 0.25, took


def test_probe_scrub_direct_encoded_at() -> None:
    s = "/trends?user=" + "a%40" * (TARGET_LEN // 4)
    t0 = time.perf_counter()
    scrub({"message": s})
    took = time.perf_counter() - t0
    assert took < 0.25, took
