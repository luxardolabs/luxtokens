"""The servers' pins (MetricHost)."""

from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.host_model import MetricHost


async def pins(db: AsyncSession) -> list[dict[str, object]]:
    """Every server with a row, and whether it is pinned."""
    rows = await db.execute(select(MetricHost.host, MetricHost.pinned))
    return [{"host": host, "pinned": pinned} for host, pinned in rows]


async def has_any(db: AsyncSession) -> bool:
    return await db.scalar(select(MetricHost.host).limit(1)) is not None


async def add_pinned(db: AsyncSession, hosts: Iterable[str]) -> None:
    """A pinned row for each of `hosts` that has none."""
    await db.execute(
        insert(MetricHost)
        .values([{"host": h, "pinned": True} for h in hosts])
        .on_conflict_do_nothing(index_elements=[MetricHost.host])
    )


async def set_pinned(db: AsyncSession, host: str, pinned: bool) -> None:
    await db.execute(
        insert(MetricHost)
        .values(host=host, pinned=pinned)
        .on_conflict_do_update(
            index_elements=[MetricHost.host],
            set_={"pinned": pinned, "updated_at": func.now()},
        )
    )
