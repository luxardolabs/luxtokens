"""How the usage service shares a read (a helper of usage_core_service): every caller joins one
read per key instead of sending its own. SharedRead holds its result (or failure) for `ttl`
seconds after it began; the readiness answer is shared this way. The page itself is served from
the service's board (see usage_core_service)."""

import asyncio
from collections.abc import Awaitable, Callable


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
