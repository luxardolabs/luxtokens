"""Device playlists: the named screen lists displays point at (Device.playlist_id)."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device_model import Device, DevicePlaylist


async def list_with_display_counts(
    db: AsyncSession,
) -> list[tuple[DevicePlaylist, int]]:
    """Every playlist, by name, with how many displays show it."""
    shown_by = (
        select(Device.playlist_id, func.count().label("displays"))
        .where(Device.playlist_id.is_not(None))
        .group_by(Device.playlist_id)
        .subquery()
    )
    rows = await db.execute(
        select(DevicePlaylist, func.coalesce(shown_by.c.displays, 0))
        .outerjoin(shown_by, shown_by.c.playlist_id == DevicePlaylist.id)
        # The image's own text order puts every capital first.
        .order_by(func.lower(DevicePlaylist.name), DevicePlaylist.name)
    )
    return [(playlist, displays) for playlist, displays in rows]


async def get(db: AsyncSession, playlist_id: uuid.UUID) -> DevicePlaylist | None:
    return await db.get(DevicePlaylist, playlist_id)


async def get_for_share(
    db: AsyncSession, playlist_id: uuid.UUID
) -> DevicePlaylist | None:
    """The playlist, held from deletion until the transaction ends (a display being pointed at
    it)."""
    return await db.scalar(
        select(DevicePlaylist)
        .where(DevicePlaylist.id == playlist_id)
        .with_for_update(read=True)
    )


async def get_for_update(
    db: AsyncSession, playlist_id: uuid.UUID
) -> DevicePlaylist | None:
    return await db.scalar(
        select(DevicePlaylist).where(DevicePlaylist.id == playlist_id).with_for_update()
    )


async def name_taken(
    db: AsyncSession, name: str, other_than: uuid.UUID | None = None
) -> bool:
    query = select(DevicePlaylist.id).where(DevicePlaylist.name == name)
    if other_than is not None:
        query = query.where(DevicePlaylist.id != other_than)
    return await db.scalar(query.limit(1)) is not None


async def names(db: AsyncSession) -> list[str]:
    """Every playlist's name."""
    return list(await db.scalars(select(DevicePlaylist.name)))


async def displays_showing(db: AsyncSession, playlist_id: uuid.UUID) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(Device)
        .where(Device.playlist_id == playlist_id)
    )
    return int(count or 0)


async def add(db: AsyncSession, playlist: DevicePlaylist) -> DevicePlaylist:
    db.add(playlist)
    await db.flush()
    return playlist


async def delete(db: AsyncSession, playlist: DevicePlaylist) -> None:
    await db.delete(playlist)
    await db.flush()
