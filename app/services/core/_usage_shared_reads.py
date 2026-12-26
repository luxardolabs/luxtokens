"""How the usage and insights services share a read: every caller joins one read per key instead of
sending its own. SharedRead holds its result (or failure) for `ttl` seconds after it began; the
readiness answer is shared this way. KeptRead also keeps the last good answer, with its time, for
when a read fails or is slow: Today's checks and its context chart are read this way. The page
itself is served from the service's board (see usage_core_service)."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import NamedTuple

from app.services.core.usage_store_core_service import STORE_ERRORS

# The longest a caller waits for a kept read, which runs on past it; and how long a failed one is
# held before the next caller reads again.
KEPT_WAIT_S = 2.0
KEPT_RETRY_S = 15.0


class SharedRead[K, V]:
    """One read per key, shared by every caller: joined while it is in flight, and its result (or
    its failure) reused until `ttl` seconds after it began; then the next caller starts a new
    one. A caller that goes away (a closed page) never cancels the shared read, and a caller
    whose shared read was stopped by `close()` gets ConnectionError, a read failure.
    Once closed, it starts no read: every caller gets ConnectionError (shutdown)."""

    def __init__(self, ttl: float) -> None:
        self._ttl = ttl
        self._held: dict[K, tuple[float, asyncio.Future[V]]] = {}
        self._closed = False

    async def get(self, key: K, read: Callable[[], Awaitable[V]]) -> V:
        if self._closed:
            raise ConnectionError("the shared reads were closed")
        loop = asyncio.get_running_loop()
        held = self._held.get(key)
        task: asyncio.Future[V]
        if held is None or not self._current(held, loop):
            # Every finished read past its window is let go, so keys that pass (a day) never pile up.
            self._held = {k: h for k, h in self._held.items() if self._current(h, loop)}
            task = asyncio.ensure_future(read())
            self._held[key] = (loop.time(), task)
        else:
            task = held[1]
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if me is not None and me.cancelling():
                raise  # this caller itself is being cancelled
            raise ConnectionError("the shared read was stopped") from None

    def __len__(self) -> int:
        """How many reads are held (in flight, or finished and kept for reuse)."""
        return len(self._held)

    def _current(
        self, held: tuple[float, asyncio.Future[V]], loop: asyncio.AbstractEventLoop
    ) -> bool:
        """In flight on this loop, or finished under `ttl` seconds after it began (a clock that
        stepped back counts as expired)."""
        started, task = held
        if task.get_loop() is not loop:
            return False
        return not task.done() or 0 <= loop.time() - started < self._ttl

    def open(self) -> None:
        """Start reads again (app startup)."""
        self._closed = False

    async def close(self) -> None:
        """Stop every read in flight and start no more (app shutdown, before the clients
        closes)."""
        self._closed = True
        held, self._held = self._held, {}
        pending = [t for _, t in held.values() if not t.done()]
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


class Kept[V](NamedTuple):
    """An answer and the instant it was read at."""

    read_at: datetime
    value: V


class _Entry[V]:
    """What a KeptRead holds for one key: its last good answer, when that came in, its last read,
    and when that one failed (loop times; `failed_at` None: it did not)."""

    def __init__(self) -> None:
        self.good: Kept[V] | None = None
        self.good_at = 0.0
        self.task: asyncio.Task[None] | None = None
        self.failed_at: float | None = None


class KeptRead[K, V]:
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
