"""The store's first instant of data, where the history's ranges and months begin.

It is the oldest metric row's time, never before DATA_FLOOR, read at the app's start and every
READ_EVERY after (a late export or a copy from another store can bring an older row). While the
store holds no row it is now, so a new server's ranges begin today. Until the first read answers it
is DATA_FLOOR, which leaves no day out.
"""

import asyncio
import logging
from collections.abc import Awaitable
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import usage_crud
from app.crud.usage_crud import Row
from app.services.core.usage_core_service import DATA_FLOOR, utc_now
from app.services.core.usage_store_core_service import (
    STORE_ERRORS,
    Params,
    StoreRead,
    store,
)

logger = logging.getLogger(__name__)

READ_EVERY = timedelta(minutes=10)


def _first_metric(db: AsyncSession, p: Params) -> Awaitable[list[Row]]:
    return usage_crud.first_metric(db, p.time("start"), p.time("stop"))


Q_FIRST_METRIC = StoreRead("first metric", _first_metric, history=True)


class FirstDayCoreService:
    """Holds the first instant of data and keeps it read while the app runs."""

    def __init__(self) -> None:
        self._first: datetime | None = DATA_FLOOR
        self._known = False
        self._loop: asyncio.Task[None] | None = None

    def first(self) -> datetime:
        """The first instant of data; now while the store is empty, and never later than now (a
        machine's clock can be ahead)."""
        now = utc_now()
        return now if self._first is None else min(self._first, now)

    async def read(self) -> None:
        """Read it. Once a row is known only the time before it is read: rows are never removed."""
        known = self._first if self._known else None
        rows = await store.query(
            Q_FIRST_METRIC,
            {
                "start": DATA_FLOOR,
                "stop": known if known is not None else utc_now() + timedelta(days=1),
            },
        )
        if rows:
            at = rows[0].get("_time")
            if not isinstance(at, datetime):
                raise TypeError("the first metric row has no time")
            self._first = at
        elif known is None:
            self._first = None
        self._known = True

    def start(self) -> None:
        """Start reading it (the app's start)."""
        if self._loop is None or self._loop.done():
            self._loop = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop reading it (the app's shutdown, before the store's engine closes)."""
        loop, self._loop = self._loop, None
        if loop is not None:
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            try:
                await self.read()
            except STORE_ERRORS as e:
                logger.warning(
                    "The first day of data could not be read (%s); it is read again in %d min",
                    type(e).__name__,
                    READ_EVERY.total_seconds() // 60,
                )
            except Exception:
                logger.exception("Reading the first day of data failed")
            await asyncio.sleep(READ_EVERY.total_seconds())


first_day_core_service = FirstDayCoreService()
