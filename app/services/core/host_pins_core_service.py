"""Which servers are pinned: the ones Today draws and the displays' HOSTS screen is served.

Pins are kept in the database (MetricHost), so every browser and display shows the same servers.
Until the first pin is stored every server counts as pinned. The app's start stores the servers it
knows then, pinned (`keep_known`), so one added to METRIC_HOSTS later starts unpinned.
"""

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.crud import host_crud
from app.crud.usage_crud import Row
from app.services.core.kept_read_core_service import KeptReadCoreService
from app.services.core.usage_core_service import utc_now
from app.services.core.usage_store_core_service import (
    Params,
    StoreRead,
    UsageStoreCoreService,
)


class UnknownHostError(Exception):
    """A server METRIC_HOSTS does not name is not pinned or unpinned."""


async def _pins(db: AsyncSession, _: Params) -> list[Row]:
    return await host_crud.pins(db)


Q_PINS = StoreRead("server pins", _pins)
# A gate of its own: a page's pins never wait behind the board's reads.
pins_store = UsageStoreCoreService()
# Read for every page, so a pin shows at once; held only for when the store does not answer.
_held = KeptReadCoreService[str, frozenset[str]](timedelta(0))


async def _read() -> frozenset[str]:
    rows = await pins_store.query(Q_PINS)
    if not rows:
        return frozenset(settings.metric_hosts)
    return frozenset(str(r["host"]) for r in rows if r["pinned"])


class HostPinsCoreService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    @staticmethod
    async def pinned() -> frozenset[str]:
        """The pinned servers; the last ones read when the store does not answer, and every server
        when none were ever read."""
        kept = await _held.get("pins", utc_now(), _read)
        return frozenset(settings.metric_hosts) if kept is None else kept.value

    async def keep_known(self) -> None:
        """Store every server of METRIC_HOSTS as pinned, while no pin is stored."""
        if settings.metric_hosts and not await host_crud.has_any(self.db):
            await host_crud.add_pinned(self.db, dict.fromkeys(settings.metric_hosts))

    async def set_pinned(self, host: str, pinned: bool) -> None:
        """Pin a server or unpin it. UnknownHostError for one METRIC_HOSTS does not name."""
        if host not in settings.metric_hosts:
            raise UnknownHostError(host)
        await self.keep_known()
        await host_crud.set_pinned(self.db, host, pinned)

    @staticmethod
    def forget() -> None:
        """Drop the pins held for when the store does not answer."""
        _held.forget()

    @staticmethod
    async def stop_reads() -> None:
        """Stop the reads in flight (app shutdown, before the store's engine closes)."""
        await _held.stop()
