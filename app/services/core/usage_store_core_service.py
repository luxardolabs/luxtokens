"""How the usage services read the telemetry store (a helper of usage_core_service and
history_core_service): each read is a StoreRead, run by `store.query(read, params)` in a session
of its own, and answers rows (usage_crud.Row). The board's reads run at most READ_PARALLEL at
once, the history's at most HISTORY_PARALLEL on a gate of their own: however many history reads a
caller queues (each Trends filter its own read), Today's reads never wait behind them.

`params` holds each read's arguments by name (`start`, `stop`, `tag`, `limit`, …), so a read
and its arguments travel as one value: the board, its day read and the history pass them along
without knowing which read they hold.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import NamedTuple

from sqlalchemy.exc import (
    DBAPIError,
    DisconnectionError,
    InterfaceError,
    OperationalError,
)
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.usage_crud import Row, TagIs
from app.db.database import get_db_context

# Reads at once, the board's and the history's apart: a few of the pool's connections (6 of
# its 10), the rest left to the OTLP intake and the device API.
READ_PARALLEL = 4
HISTORY_PARALLEL = 2

# SQLSTATE classes that say the server could not serve the read, not that the read is wrong:
# 08 connection exception, 40 transaction rollback (a deadlock with one of TimescaleDB's own jobs,
# which the server ends by cutting one side), 53 insufficient resources (too many connections, out of memory),
# 57 operator intervention (a statement cancelled or past statement_timeout, a shutdown, a
# restart), 58 system error.
OUTAGE_SQLSTATE_CLASSES = frozenset({"08", "40", "53", "57", "58"})


class StoreUnavailableError(Exception):
    """The store refused or cut a read for its own reasons (OUTAGE_SQLSTATE_CLASSES)."""


def _sqlstate(error: DBAPIError) -> str | None:
    """The SQLSTATE of a database error, from the driver's error or the one it wraps."""
    for candidate in (error.orig, getattr(error.orig, "__cause__", None)):
        code = getattr(candidate, "sqlstate", None) or getattr(
            candidate, "pgcode", None
        )
        if isinstance(code, str):
            return code
    return None


# The store could not be read: unreachable, a connection lost, the pool exhausted, a statement
# cancelled or past its timeout, the server shutting down. Any other error is a defect.
STORE_ERRORS: tuple[type[BaseException], ...] = (
    StoreUnavailableError,
    OperationalError,
    InterfaceError,
    DisconnectionError,
    PoolTimeoutError,
    ConnectionError,
    OSError,
    TimeoutError,
)


class Params:
    """A read's arguments by name, each read as the type it must be (TypeError otherwise)."""

    def __init__(self, values: Mapping[str, object]) -> None:
        self._values = values

    def _get(self, name: str) -> object:
        if name not in self._values:
            raise KeyError(f"the read needs {name!r}, which the call does not give")
        return self._values[name]

    def time(self, name: str) -> datetime:
        value = self._get(name)
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise TypeError(f"{name} must be an aware datetime")
        return value

    def text(self, name: str) -> str:
        value = self._get(name)
        if not isinstance(value, str):
            raise TypeError(f"{name} must be a str")
        return value

    def integer(self, name: str) -> int:
        value = self._get(name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{name} must be an int")
        return value

    def filters(self, prefix: str) -> list[TagIs]:
        """Every TagIs whose name starts with `prefix`."""
        out = []
        for name, value in self._values.items():
            if name.startswith(prefix):
                if not isinstance(value, TagIs):
                    raise TypeError(f"{name} must be a TagIs")
                out.append(value)
        return out


class StoreRead(NamedTuple):
    """One fixed read of the store: its name (for logs and tests), what runs it, and whether it
    is a history read (its own gate, HISTORY_PARALLEL)."""

    name: str
    run: Callable[[AsyncSession, Params], Awaitable[list[Row]]]
    history: bool = False


class UsageStoreCoreService:
    """Runs StoreReads, each in a session of its own from the non-request owner (nothing here
    writes, so its commit has nothing to store)."""

    def __init__(self) -> None:
        self._gates: dict[
            bool, tuple[asyncio.AbstractEventLoop, asyncio.Semaphore]
        ] = {}

    def _limit(self, history: bool) -> asyncio.Semaphore:
        """The board's or the history's gate, of the running event loop (a new loop, new
        gates)."""
        loop = asyncio.get_running_loop()
        held = self._gates.get(history)
        if held is None or held[0] is not loop:
            held = (
                loop,
                asyncio.Semaphore(HISTORY_PARALLEL if history else READ_PARALLEL),
            )
            self._gates[history] = held
        return held[1]

    async def query(
        self, read: StoreRead, params: Mapping[str, object] | None = None
    ) -> list[Row]:
        """The read's rows. StoreUnavailableError when the server cut or refused the read."""
        args = Params(params or {})
        try:
            async with self._limit(read.history), get_db_context() as db:
                return await read.run(db, args)
        except DBAPIError as error:
            code = _sqlstate(error)
            if code is not None and code[:2] in OUTAGE_SQLSTATE_CLASSES:
                raise StoreUnavailableError(f"{read.name}: SQLSTATE {code}") from error
            raise


store = UsageStoreCoreService()
