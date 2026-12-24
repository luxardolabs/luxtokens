"""The one InfluxDB reader: fixed Flux queries, read-only (the hosts' CPU and memory, bucket
`system`), when one is configured (`settings.influx`); with none, it opens no client.

Only the query API is used; nothing here can write. The token stays server-side: it is read
from settings and handed to the client, never logged, rendered or returned.

InfluxDB OSS 2.x has no query parameters (`params` is InfluxDB Cloud only), so each
`params.<name>` in a query is rendered here as a Flux literal from a typed value: a datetime as
an RFC 3339 time literal, an int as a number, a str as a Flux string expression (backslash and
quote escaped; cut after each `$` so `${...}` is never interpolated; other characters as
themselves, since Flux has no `\\u` escape), and a list of str as an array of such strings. Any
other type, a control character, or a name the query uses and the call does not give, is
refused.
"""

import asyncio
import csv
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import aiohttp
from influxdb_client.client.flux_csv_parser import FluxCsvParserException
from influxdb_client.client.influxdb_client_async import InfluxDBClientAsync

from app.core.config import InfluxSettings, settings

Row = dict[str, object]

# What `InfluxReader.version` answers for a server whose /ping names no InfluxDB version (the
# influxdb-client's own word for it).
NOT_INFLUX = "unknown"

_PARAM = re.compile(r"\bparams\.([A-Za-z_][A-Za-z0-9_]*)\b")
_COLUMN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class AnyOf(NamedTuple):
    """A row-set match InfluxDB applies in storage: `(r.<column> == "v1" or r.<column> == "v2")`.

    `contains(value: r.<column>, set: [...])` is not pushed down: storage hands every row of
    every series on, and the set is checked after. Equality joined by `or` is pushed down, so
    only the matching series are read. No values match nothing (`false`)."""

    column: str
    values: tuple[str, ...]


def flux_literal(value: object) -> str:
    """One value as Flux source: a time, a duration, an int, a string, a string-array literal or
    an AnyOf predicate."""
    if isinstance(value, AnyOf):
        if not _COLUMN.fullmatch(value.column):
            raise ValueError(f"not a Flux column name: {value.column!r}")
        if not value.values:
            return "false"
        match = " or ".join(
            f"r.{value.column} == {_flux_string(v)}" for v in value.values
        )
        return f"({match})"
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("a Flux time literal needs an aware datetime")
        return (
            value.astimezone(UTC)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z")
        )
    if isinstance(value, timedelta):
        if value <= timedelta(0) or value % timedelta(seconds=1):
            raise ValueError(
                "a Flux duration literal here is a positive whole number of seconds"
            )
        return f"{value // timedelta(seconds=1)}s"
    if isinstance(value, bool):
        raise TypeError("a bool is not a Flux query parameter here")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return _flux_string(value)
    if isinstance(value, list | tuple) and all(isinstance(v, str) for v in value):
        return "[" + ", ".join(_flux_string(v) for v in value) + "]"
    raise TypeError(f"unsupported Flux parameter type: {type(value).__name__}")


# Flux string escapes: backslash, quote and three controls. Flux has no `\u` escape, so any other
# character is written as itself (UTF-8).
_FLUX_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _flux_string(value: str) -> str:
    """A Flux string expression holding exactly `value`: never interpolated, always compilable.

    Inside a Flux string `${` starts an interpolation, and InfluxDB 2 refuses `\\$` unless `{`
    follows it, and a `$` before `\\` or `\\"`. A `$` is safe only as a piece's last character,
    so the value is cut after each `$` and the pieces joined: `a${b}` -> `("a$" + "{b}")`.
    """
    for ch in value:
        if (ord(ch) < 0x20 or ord(ch) == 0x7F) and ch not in _FLUX_ESCAPES:
            raise ValueError(f"a control character (U+{ord(ch):04X}) in a Flux string")
    pieces = [p for p in re.split(r"(?<=\$)", value) if p] or [""]
    quoted = [
        '"' + "".join(_FLUX_ESCAPES.get(ch, ch) for ch in p) + '"' for p in pieces
    ]
    return quoted[0] if len(quoted) == 1 else "(" + " + ".join(quoted) + ")"


def render(flux: str, params: Mapping[str, object]) -> str:
    """The query with each `params.<name>` replaced by its value's Flux literal."""

    def literal(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in params:
            raise KeyError(f"query uses params.{name}, which the call does not give")
        return flux_literal(params[name])

    return _PARAM.sub(literal, flux)


# INFLUX__TIMEOUT_MS is this reader's own deadline, the only timer that ends a slow answer. The
# client's total timeout is set to CLIENT_TIMEOUT_FACTOR times it, out of the way: influxdb-client
# answers its own timeout firing mid-body (the answer's headers already in) as a bare
# CancelledError, and two timers close together can both cancel the task in one loop tick.
CLIENT_TIMEOUT_FACTOR = 2


@asynccontextmanager
async def _deadline(timeout_ms: int) -> AsyncIterator[None]:
    """A slow InfluxDB answer raises TimeoutError, never CancelledError: this deadline is the one
    timer that ends it, and a cancel raised inside the client when this task was not cancelled is
    a timeout too."""
    try:
        async with asyncio.timeout(timeout_ms / 1000):
            yield
    except asyncio.CancelledError:
        me = asyncio.current_task()
        if me is not None and me.cancelling():
            raise  # the caller (or a shared read's owner) stopped this query
        raise TimeoutError("InfluxDB did not finish answering in time") from None


class InfluxAnswerError(Exception):
    """InfluxDB answered, but not with anything the client could read as tables. Raised in place
    of the parser's own errors (a bare ValueError among them), so callers can treat it as
    "InfluxDB could not be read" without also catching their own bugs."""


# Connections at once: one read cycle's host queries (three per span) and a probe's /ping together,
# on
# any host. The client's own default is the host's CPU count times 5, which on a small host
# queues the /ping behind a cycle past the probe's PING_TIMEOUT_S.
POOL_SIZE = 64


class InfluxReader:
    """One async client for the process lifetime (opened and closed by the app's lifespan)."""

    def __init__(self) -> None:
        self._client: InfluxDBClientAsync | None = None
        # Set by close() (app shutdown): no client is opened again until open().
        self._closed = False

    @property
    def timeout_ms(self) -> int:
        """How long one answer may take, in milliseconds (INFLUX__TIMEOUT_MS)."""
        return _configured().timeout_ms

    async def open(self) -> None:
        """Open the client, when an InfluxDB is configured; with none, nothing is opened."""
        self._closed = False
        if self._client is None and settings.influx is not None:
            self._client = InfluxDBClientAsync(
                url=settings.influx.base_url,
                token=settings.influx.token.get_secret_value(),
                org=settings.influx.org,
                timeout=self.timeout_ms * CLIENT_TIMEOUT_FACTOR,
                connection_pool_maxsize=POOL_SIZE,
            )

    async def close(self) -> None:
        self._closed = True
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def query(
        self, flux: str, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        """Run one Flux query; every record of every table, as a dict of its columns.

        Values reach the query only as typed literals (`render`), never by string formatting.
        """
        query = render(flux, params or {})
        client = await self._ready()
        try:
            async with _deadline(self.timeout_ms):
                tables = await client.query_api().query(query, org=_configured().org)
        except aiohttp.ClientError:
            # The transport's own errors keep their names (InvalidUrlClientError is also a
            # ValueError: a bad INFLUX__URL is not an unreadable answer).
            raise
        except (
            FluxCsvParserException,
            csv.Error,
            ValueError,
            IndexError,
            KeyError,
        ) as e:
            # A 200 answer that is not annotated CSV (an HTML or JSON body: the parser indexes
            # its first row's columns before any check), or a cell it cannot convert.
            raise InfluxAnswerError(type(e).__name__) from e
        return [dict(record.values) for table in tables for record in table.records]

    async def version(self) -> str:
        """The server's X-Influxdb-Version from /ping, or NOT_INFLUX when what answers sends none
        (it is not InfluxDB)."""
        client = await self._ready()
        try:
            async with _deadline(self.timeout_ms):
                # influxdb-client is untyped here: the header's text, or "unknown" without one.
                version = await client.version()
        except aiohttp.ClientError:
            raise  # the transport's own errors keep their names, as in query()
        except ValueError as e:
            # A request aiohttp refuses to send (a header it will not write), as in query().
            raise InfluxAnswerError(type(e).__name__) from e
        return version if isinstance(version, str) and version else NOT_INFLUX

    async def _ready(self) -> InfluxDBClientAsync:
        """The open client, opening it on first use (a request before the lifespan ran)."""
        if self._closed:
            # A read still running at shutdown must not open a client nothing will close.
            raise ConnectionError("the InfluxDB client was closed")
        if self._client is None:
            # blocking-io: InfluxReader.open builds a client; no filesystem I/O (added 2026-11-20)
            await self.open()
        if self._client is None:
            raise RuntimeError("the InfluxDB client did not open")
        return self._client


def _configured() -> InfluxSettings:
    """The InfluxDB settings; a read with none configured is a defect (its callers check)."""
    if settings.influx is None:
        raise RuntimeError("no InfluxDB is configured (INFLUX__URL)")
    return settings.influx


influx = InfluxReader()
