"""A read whose last good answer is kept, with its time, for when a read fails or is slow: Today's
checks and its context chart are read this way (insights_core_service)."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from app.schemas.usage_schema import Kept
from app.services.core.usage_store_core_service import STORE_ERRORS

# The longest a caller waits for a kept read, which runs on past it; and how long a failed one is
# held before the next caller reads again.
KEPT_WAIT_S = 2.0
KEPT_RETRY_S = 15.0


class _Entry[V]:
    """What is held for one key: its last good answer, when that came in, its last read, and when
    that one failed (loop times; `failed_at` None: it did not)."""

    def __init__(self) -> None:
        self.good: Kept[V] | None = None
        self.good_at = 0.0
        self.task: asyncio.Task[None] | None = None
        self.failed_at: float | None = None


class KeptReadCoreService[K, V]:
    """One read at a time per key, shared by every caller, its answer served until `ttl` after the
    instant it was read at. Past that a caller waits at most KEPT_WAIT_S for a new one, which
    runs on for the callers after it; a read that fails is held KEPT_RETRY_S. A caller with no new
    answer gets the last good one, whose `read_at` says how old it is, or None with none. The
    entry of the latest key alone is held: a new day starts with nothing."""

    def __init__(self, ttl: timedelta) -> None:
        self._ttl = ttl
        self._entries: dict[K, _Entry[V]] = {}
        self._running: set[asyncio.Task[None]] = set()

    async def get(
        self, key: K, now: datetime, read: Callable[[], Awaitable[V]]
    ) -> Kept[V] | None:
        entry = self._entries.get(key)
        if entry is None:
            entry = _Entry()
            self._entries = {key: entry}
        good = entry.good
        loop = asyncio.get_running_loop()
        if good is not None:
            age = now - good.read_at
            # An answer newer than `now` (another caller asked as of a later instant, or the clock
            # stepped back) is served for `ttl` of real time.
            if age < timedelta(0):
                age = timedelta(seconds=loop.time() - entry.good_at)
            if age < self._ttl:
                return good
        task = entry.task
        if task is None or task.done() or task.get_loop() is not loop:
            failed_at = entry.failed_at
            if failed_at is not None and 0 <= loop.time() - failed_at < KEPT_RETRY_S:
                return good
            task = entry.task = loop.create_task(self._read(entry, now, read))
            self._running.add(task)
            task.add_done_callback(self._ended)
        try:
            async with asyncio.timeout(KEPT_WAIT_S):
                await asyncio.shield(task)
        except STORE_ERRORS:
            pass  # it failed, or runs on: what is held is served
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if me is not None and me.cancelling():
                raise  # this caller itself is being cancelled
        return entry.good

    async def _read(
        self, entry: _Entry[V], now: datetime, read: Callable[[], Awaitable[V]]
    ) -> None:
        try:
            value = await read()
        except STORE_ERRORS:
            entry.failed_at = asyncio.get_running_loop().time()
            raise
        entry.good, entry.failed_at = Kept(now, value), None
        entry.good_at = asyncio.get_running_loop().time()

    def _ended(self, task: asyncio.Task[None]) -> None:
        self._running.discard(task)
        if not task.cancelled():
            task.exception()  # seen, though every caller may have stopped waiting

    def forget(self) -> None:
        """Drop every answer and failure held: the next caller reads."""
        self._entries = {}

    async def stop(self) -> None:
        """Stop every read in flight (app shutdown, before the store's engine closes)."""
        loop = asyncio.get_running_loop()
        pending = [t for t in self._running if t.get_loop() is loop]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        self._running.clear()
