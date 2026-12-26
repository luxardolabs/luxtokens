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
# letters (an IDN, plain or percent-encoded). Each @ is read once in each direction, its domain
# forward and then its name backward, and neither run crosses another @, so a line costs linear
# time whatever it is full of: uvicorn writes its access log, any client's request target
# included, on the event loop (and writes a path's @ as %40). Each run is bounded (RFC 5321's 64
# and 255, a 63-letter label).
_PERCENT = r"%(?:25){0,2}"
_ESCAPE = r"%(?!(?:25){0,2}40)[0-9a-f]{2}"
_AT = re.compile(rf"@|{_PERCENT}40")
_DOMAIN = re.compile(
    rf"(?:[\w.-]|{_ESCAPE}){{1,253}}(?:\.|{_PERCENT}2E)(?:[\w-]|{_ESCAPE}){{2,63}}",
    re.IGNORECASE,
)
_NAME_MAX = 64
# The name read backward: a percent escape reads as its two digits and then the %, and one that
# begins an encoded @ (04%, or the 52% before 04 or 0452) ends the run.
_NAME_BACKWARD = re.compile(
    rf"(?:(?!04%|(?<=04)52%|(?<=0452)52%)[0-9a-f]{{2}}%|[\w.+-]){{1,{_NAME_MAX}}}",
    re.IGNORECASE,
)


def masked(value: str) -> str:
    """`value` with every email address in it, plain or URL-encoded, as EMAIL_MASK."""
    kept: list[str] = []
    done = 0  # what is before it is in `kept`
    for at in _AT.finditer(value):
        if at.start() < done:
            continue
        domain = _DOMAIN.match(value, at.end())
        if domain is None:
            continue
        before = value[max(done, at.start() - 3 * _NAME_MAX) : at.start()]
        name = _NAME_BACKWARD.match(before[::-1])
        if name is None:
            continue
        kept += (value[done : at.start() - name.end()], EMAIL_MASK)
        done = domain.end()
    return "".join((*kept, value[done:]))


def scrub(line: dict[str, Any]) -> Mapping[str, Any]:
    """The line with every email address in its text fields masked."""
    return {
        key: masked(value) if isinstance(value, str) else value
        for key, value in line.items()
    }
