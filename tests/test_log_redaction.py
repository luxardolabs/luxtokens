"""The app's log never holds an account's email: the user filter puts one in the request target
(`/trends?user=partner%40example.com`), and uvicorn's access log writes every target at INFO, so
every line goes through app_logging.scrub, which masks each address, plain or URL-encoded."""

import io
import logging
from collections.abc import Iterator
from typing import Any, cast
from urllib.parse import unquote

import pytest
import uvicorn
from uvicorn.protocols.utils import get_path_with_query_string

from app.core.app_logging import EMAIL_MASK, scrub
from app.core.config import settings
from app.core.logging_config import configure_logging

EMAIL = "partner@example.com"


@pytest.fixture
def app_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[io.StringIO]:
    """The logging `app.main.main` installs, then uvicorn's own (log_config=None, its defaults
    otherwise, as main passes them), writing to a buffer; every logger put back after."""
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {}
    for n in names:
        logger = logging.getLogger(n)
        saved[n] = (list(logger.handlers), logger.propagate, logger.level)
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    configure_logging(  # as every entrypoint calls it (tests/test_entrypoint.py checks main's)
        service="luxtokens",
        version=settings.build_version,
        environment=settings.environment,
        redact=scrub,
    )
    uvicorn.Config(
        "app.main:app", log_config=None
    )  # sets uvicorn's loggers, as run() does
    yield out
    for n, (handlers, propagate, level) in saved.items():
        logger = logging.getLogger(n)
        logger.handlers[:] = handlers
        logger.propagate = propagate
        logger.setLevel(level)


def _access(target: str) -> None:
    """uvicorn's access line for a GET of `target`, as its HTTP protocols write it."""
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
        200,
    )
    for handler in logging.getLogger().handlers:
        handler.flush()


def test_control_the_access_log_is_written(app_logging: io.StringIO) -> None:
    _access("/trends?range=7d&repo=luxtokens")
    assert "/trends?range=7d&repo=luxtokens" in app_logging.getvalue()


def test_a_user_filter_does_not_write_the_users_email_to_the_log(
    app_logging: io.StringIO,
) -> None:
    _access("/trends?range=7d&user=partner%40example.com")
    assert EMAIL not in unquote(app_logging.getvalue())


def test_scrub_masks_plain_and_url_encoded_addresses_only() -> None:
    line = {
        "message": "GET /trends?user=owner%40example.com&user=Partner%40Example.COM HTTP/1.1",
        "attributes": "user.email=owner@example.com",
        "count": 3,
        "path": "/trends?range=7d",
    }
    out = scrub(line)
    assert out["message"] == f"GET /trends?user={EMAIL_MASK}&user={EMAIL_MASK} HTTP/1.1"
    assert out["attributes"] == f"user.email={EMAIL_MASK}"
    assert (out["count"], out["path"]) == (3, "/trends?range=7d")
