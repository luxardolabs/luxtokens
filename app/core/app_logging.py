"""luxtokens' log redactor, which every entrypoint (app.main at import and in main(), app.cli and the
scripts in app/scripts/) passes to the fleet's `configure_logging(..., redact=scrub)`.

An account's email reaches request targets (the user filter, `?user=owner%40example.com`), and
uvicorn's access log writes every target at INFO: `scrub` writes each email address in a line,
plain or URL-encoded, as EMAIL_MASK."""

import re
from collections.abc import Mapping
from typing import Any

EMAIL_MASK = "[email]"
# An address, its @ and its domain's dots plain or URL-encoded up to three times (%40, %2540,
# %252540: a page's address inside another's query is encoded again), either case, its domain any
# letters (an IDN, plain or percent-encoded). Every run is bounded (RFC 5321's 64 and 255, a
# 63-letter label), and a percent escape inside a run never starts an encoded @, so a line full of
# @ or %40 costs linear time: uvicorn writes its access log, any client's request target included,
# on the event loop (and writes a path's @ as %40).
_PERCENT = r"%(?:25){0,2}"
_ESCAPE = r"%(?!(?:25){0,2}40)[0-9a-f]{2}"
_AT = re.compile(rf"@|{_PERCENT}40")
_EMAIL = re.compile(
    rf"(?:[\w.+-]|{_ESCAPE}){{1,64}}(?:@|{_PERCENT}40)(?:[\w.-]|{_ESCAPE}){{1,253}}"
    rf"(?:\.|{_PERCENT}2E)(?:[\w-]|{_ESCAPE}){{2,63}}",
    re.IGNORECASE,
)


def masked(value: str) -> str:
    """`value` with every email address in it, plain or URL-encoded, as EMAIL_MASK."""
    if _AT.search(value) is None:
        return value  # no address can be in it: most lines never reach the pattern
    return _EMAIL.sub(EMAIL_MASK, value)


def scrub(line: dict[str, Any]) -> Mapping[str, Any]:
    """The line with every email address in its text fields masked."""
    return {
        key: masked(value) if isinstance(value, str) else value
        for key, value in line.items()
    }
