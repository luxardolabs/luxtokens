# luxarch:session-layer-secret asset v3 - DO NOT edit this marker line; it is how repo.emitted_assets_current knows your copy is current. Re-emit with `luxarch --emit session-layer-secret`.
"""The session layer's signing key: a REQUIRED `SECRET_KEY` setting that refuses a weak key.

`luxarch --emit session-layer-secret`. Drop this in at `app/core/session_secret.py`. It is one file
of the session layer (`luxarch --emit session-layer`, whose docstring has the table of the set);
the standard is `luxarch --doc FLEET-AUTH-SESSION-STANDARD`.

Declare the setting by this name, with this type and NO default (no value, not even `Field(...)`), on
the class of the `settings` object the session core imports, so an unset key stops the app at
startup; `fw.session_layer_canonical` reads that declaration:

    from app.core.session_secret import SecretKey

    class Settings(BaseSettings):
        model_config = SettingsConfigDict(hide_input_in_errors=True)

        SECRET_KEY: SecretKey

`hide_input_in_errors=True` keeps a refused key out of the startup error. The session core checks
the key again when it is imported (`strong_secret_key`), so a weak key is refused before the app
serves a request whatever the declaration.

Refused: a key that is not text; shorter than `MIN_LENGTH` characters; holding whitespace, a control
character or anything outside printable ASCII; fewer than `MIN_DISTINCT` different characters (one
repeated letter); one short run repeated (a placeholder word typed over and over, a character added or not); one character
making up more than half of it, or two making up more than two thirds (two letters alternating). A
key `secrets.token_hex` or `openssl rand -hex` drew (16 symbols, the smallest alphabet a generator
uses) is refused by any of these less than once in 10^9 draws at every accepted length, so a
generated key always starts the app.

The key is a `str`, so every signer reads `settings.SECRET_KEY` as text, and it is not printed with
the settings: `repr`, `str`, a log line, a printed `model_dump()` and a traceback of the settings
object show `**********`. A JSON dump (`model_dump_json()`, `model_dump(mode="json")`) holds the mask;
a python `model_dump()` holds the key itself, so settings rebuilt from one sign with the key. What
still gives the key: its own text (`str`, an f-string or a `%s` of the key, `json.dumps` of it or of
`vars(settings)`, `.encode()`), a dump with `serialize_as_any=True`, a failed `assert` that compares
it, a pydantic error's `.errors()` at startup, and a value your code puts in its place. Never log one.

What this cannot see: a key with structure that still varies (the alphabet in order). Generate it,
never type it: `python -c 'import secrets; print(secrets.token_urlsafe(48))'`.
"""

from __future__ import annotations

from typing import Annotated, SupportsIndex

from pydantic import AfterValidator, PlainSerializer

# RFC 2104 §3: an HMAC key is no shorter than the hash's output, 32 bytes for SHA-256
MIN_LENGTH = 32
# Fleet choice: a 32-character draw from 16 symbols holds fewer less than once in 10^9
MIN_DISTINCT = 7
_GENERATE = "python -c 'import secrets; print(secrets.token_urlsafe(48))'"


def secret_key_problem(value: object) -> str:
    """Why `value` is not a signing key the session layer accepts, "" when it is. Never names the
    value: the message reaches the startup log."""
    if not isinstance(value, str):
        return "SECRET_KEY is not text"
    if len(value) < MIN_LENGTH:
        return f"SECRET_KEY is shorter than {MIN_LENGTH} characters"
    if any(not (c.isascii() and c.isprintable()) or c.isspace() for c in value):
        return (
            "SECRET_KEY holds whitespace, a control character or a non-ASCII character"
        )
    if len(set(value)) < MIN_DISTINCT:
        return f"SECRET_KEY has fewer than {MIN_DISTINCT} different characters"
    # a run repeated: the key matches itself at some period of at most half its length in more
    # than three quarters of the positions it can (a word typed over and over, a character added or
    # not); an honest 16-symbol draw does so less than once in 10^12 at every accepted length
    n = len(value)
    if any(
        sum(value[i] == value[i - p] for i in range(p, n)) * 4 > 3 * (n - p)
        for p in range(1, n // 2 + 1)
    ):
        return "SECRET_KEY is one short run repeated"
    counts = sorted((value.count(c) for c in set(value)), reverse=True)
    if counts[0] * 2 > len(value):
        return "SECRET_KEY is more than half one character"
    if (counts[0] + counts[1]) * 3 > len(value) * 2:
        return "SECRET_KEY is more than two thirds two characters"
    return ""


def strong_secret_key(value: str) -> str:
    """`value`, or ValueError when it is weak (`secret_key_problem`)."""
    problem = secret_key_problem(value)
    if problem:
        raise ValueError(f"{problem}: generate one with {_GENERATE}")
    return value


_MASK = "**********"


class _Unprinted(str):
    """The key as text whose `repr` is the mask. Its `str` is the key: a signer that builds text from
    it signs with the key, never with the mask. A part of it is unprinted too: a traceback renderer
    prints the `repr` of a long text's first characters."""

    __slots__ = ()

    def __repr__(self) -> str:
        return f"'{_MASK}'"

    def __getitem__(self, part: SupportsIndex | slice) -> str:
        return _Unprinted(super().__getitem__(part))


def _accepted(value: str) -> str:
    return _Unprinted(strong_secret_key(value))


def _dumped(_key: str) -> str:
    return _MASK


SecretKey = Annotated[
    str, AfterValidator(_accepted), PlainSerializer(_dumped, when_used="json")
]
