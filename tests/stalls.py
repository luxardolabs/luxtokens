"""How long the app held its event loop, measured beside a request."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

BEAT_S = 0.01


class Held:
    """The longest the loop was held so far, in seconds."""

    longest = 0.0


@asynccontextmanager
async def loop_held() -> AsyncIterator[Held]:
    """Beat on the loop while the block runs, and keep the longest gap between two beats: the
    processor time this process spent in it (on any thread, one holding the interpreter
    included), at most the gap itself. A busy machine's wait for a processor is no part of it."""
    held = Held()
    running = True

    async def beat() -> None:
        while running:
            wall, work = time.monotonic(), time.process_time()
            await asyncio.sleep(BEAT_S)
            gap = min(time.monotonic() - wall, time.process_time() - work)
            held.longest = max(held.longest, gap)

    beating = asyncio.create_task(beat())
    await asyncio.sleep(2 * BEAT_S)
    try:
        yield held
    finally:
        # The beat under way ends first, so work that held the loop to the block's end counts.
        running = False
        await beating
