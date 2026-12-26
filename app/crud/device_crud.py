"""Reads and writes of the device tables. No commit here: the request's session owns it."""

import uuid
from collections import Counter
from datetime import datetime

from sqlalchemy import and_, column, delete, func, or_, select, true
from sqlalchemy.dialects.postgresql import JSONB, distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device_model import Device, DeviceTelemetry, DeviceWaitingKey
from app.models.enum_model import DeviceStatus


async def get(db: AsyncSession, device_id: uuid.UUID) -> Device | None:
    return await db.get(Device, device_id)


async def list_all(db: AsyncSession) -> list[Device]:
    """Every device, the most recently heard from first (never heard from last)."""
    rows = await db.scalars(
        select(Device).order_by(
            Device.last_seen_at.desc().nulls_last(), Device.created_at
        )
    )
    return list(rows)


async def get_by_mac(db: AsyncSession, mac_address: str) -> Device | None:
    return await db.scalar(select(Device).where(Device.mac_address == mac_address))


async def get_by_any_key_prefix_for_update(
    db: AsyncSession, prefix: str
) -> list[Device]:
    """The devices whose key or pending key starts with `prefix` (in practice one or none),
    read FOR UPDATE and fresh (see get_for_update)."""
    rows = await db.scalars(
        select(Device)
        .where(
            or_(Device.api_key_prefix == prefix, Device.pending_key_prefix == prefix)
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return list(rows)


async def get_by_claim_code(db: AsyncSession, claim_code: str) -> Device | None:
    return await db.scalar(select(Device).where(Device.claim_code == claim_code))


async def claim_code_taken(db: AsyncSession, claim_code: str) -> bool:
    if await get_by_claim_code(db, claim_code) is not None:
        return True
    waiting = select(DeviceWaitingKey.id).where(
        DeviceWaitingKey.claim_code == claim_code
    )
    return await db.scalar(waiting) is not None


async def add(db: AsyncSession, row: Device | DeviceWaitingKey) -> None:
    db.add(row)
    await db.flush()


# ── Registrations waiting beside a newer one ────────────────────────────────────────────────────
# Each is read and written with its device's row locked first, so two requests about one display
# take turns.


async def waiting_keys(
    db: AsyncSession, device_id: uuid.UUID
) -> list[DeviceWaitingKey]:
    rows = await db.scalars(
        select(DeviceWaitingKey)
        .where(DeviceWaitingKey.device_id == device_id)
        .execution_options(populate_existing=True)
    )
    return list(rows)


async def waiting_key_by_prefix(
    db: AsyncSession, prefix: str
) -> DeviceWaitingKey | None:
    found: DeviceWaitingKey | None = await db.scalar(
        select(DeviceWaitingKey)
        .where(DeviceWaitingKey.key_prefix == prefix)
        .execution_options(populate_existing=True)
    )
    return found


async def live_waiting_key_by_code(
    db: AsyncSession, claim_code: str, now: datetime
) -> DeviceWaitingKey | None:
    found: DeviceWaitingKey | None = await db.scalar(
        select(DeviceWaitingKey)
        .where(
            DeviceWaitingKey.claim_code == claim_code,
            DeviceWaitingKey.claim_code_expires_at > now,
        )
        .execution_options(populate_existing=True)
    )
    return found


async def delete_waiting_key(db: AsyncSession, waiting_id: uuid.UUID) -> None:
    await db.execute(delete(DeviceWaitingKey).where(DeviceWaitingKey.id == waiting_id))


async def delete_waiting_keys(db: AsyncSession, device_id: uuid.UUID) -> None:
    await db.execute(
        delete(DeviceWaitingKey).where(DeviceWaitingKey.device_id == device_id)
    )


async def add_telemetry(db: AsyncSession, report: DeviceTelemetry) -> None:
    db.add(report)
    await db.flush()


async def telemetry_count_since(
    db: AsyncSession, device_id: uuid.UUID, since: datetime
) -> int:
    """How many of a device's reports are from `since` on."""
    found = await db.scalar(
        select(func.count())
        .select_from(DeviceTelemetry)
        .where(DeviceTelemetry.device_id == device_id, DeviceTelemetry.time >= since)
    )
    return found or 0


async def telemetry_between(
    db: AsyncSession, device_id: uuid.UUID, start: datetime, end: datetime
) -> list[DeviceTelemetry]:
    """A device's reports from `start` up to `end`, oldest first."""
    rows = await db.scalars(
        select(DeviceTelemetry)
        .where(
            DeviceTelemetry.device_id == device_id,
            DeviceTelemetry.time >= start,
            DeviceTelemetry.time < end,
        )
        .order_by(DeviceTelemetry.time)
    )
    return list(rows)


async def recent_telemetry(
    db: AsyncSession, device_id: uuid.UUID, since: datetime, limit: int
) -> list[DeviceTelemetry]:
    """A device's latest `limit` reports from `since` on, newest first."""
    rows = await db.scalars(
        select(DeviceTelemetry)
        .where(DeviceTelemetry.device_id == device_id, DeviceTelemetry.time >= since)
        .order_by(DeviceTelemetry.time.desc())
        .limit(limit)
    )
    return list(rows)


async def latest_page_frames(
    db: AsyncSession, device_id: uuid.UUID, firmware_version: str, since: datetime
) -> list[tuple[dict[str, int | str | None], datetime]]:
    """The newest timings of each screen a device reported, running `firmware_version`, from
    `since` on: one (entry, report time) per screen, by screen number. Only an entry shaped as
    the intake stores one is read (an object whose screen is a whole number of at most 3 digits
    and whose first_ms is a number), so a malformed entry neither fails the cast nor stands in
    for a screen's valid one."""
    entry = (
        func.jsonb_array_elements(DeviceTelemetry.page_frames)
        .table_valued(column("value", JSONB))
        .alias("entry")
    )
    screen = entry.c.value["screen"].as_integer()
    rows = await db.execute(
        select(entry.c.value, DeviceTelemetry.time)
        .select_from(DeviceTelemetry)
        .join(entry, true())
        .where(
            DeviceTelemetry.device_id == device_id,
            DeviceTelemetry.firmware_version == firmware_version,
            DeviceTelemetry.time >= since,
            func.jsonb_typeof(DeviceTelemetry.page_frames) == "array",
            func.jsonb_typeof(entry.c.value) == "object",
            func.jsonb_typeof(entry.c.value["screen"]) == "number",
            entry.c.value["screen"].astext.regexp_match("^[0-9]{1,3}$"),
            func.jsonb_typeof(entry.c.value["first_ms"]) == "number",
        )
        .ext(distinct_on(screen))
        .order_by(screen, DeviceTelemetry.time.desc())
    )
    return [(value, time) for value, time in rows.all()]


async def latest_crash(
    db: AsyncSession, device_id: uuid.UUID, since: datetime
) -> tuple[DeviceTelemetry, list[str]] | None:
    """The newest report from `since` on that carried a crash, and the crash's lines; None when
    there is none. Only a crash shaped as the intake stores one (an object whose `lines` is an
    array) is read, its non-string lines left out."""
    row = (
        await db.execute(
            select(DeviceTelemetry, DeviceTelemetry.crash["lines"])
            .where(
                DeviceTelemetry.device_id == device_id,
                DeviceTelemetry.time >= since,
                func.jsonb_typeof(DeviceTelemetry.crash) == "object",
                func.jsonb_typeof(DeviceTelemetry.crash["lines"]) == "array",
            )
            .order_by(DeviceTelemetry.time.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    report, lines = row
    return report, [line for line in lines if isinstance(line, str)]


async def uptimes(
    db: AsyncSession, device_id: uuid.UUID, since: datetime
) -> list[tuple[datetime, int, str | None, str | None]]:
    """A device's reports from `since` on that carry an uptime, oldest first: (time, uptime,
    reset reason, firmware version)."""
    rows = await db.execute(
        select(
            DeviceTelemetry.time,
            DeviceTelemetry.uptime_seconds,
            DeviceTelemetry.reset_reason,
            DeviceTelemetry.firmware_version,
        )
        .where(
            DeviceTelemetry.device_id == device_id,
            DeviceTelemetry.time >= since,
            DeviceTelemetry.uptime_seconds.is_not(None),
        )
        .order_by(DeviceTelemetry.time, DeviceTelemetry.id)
    )
    return [(t, u, r, f) for t, u, r, f in rows.all() if u is not None]


async def delete_device(db: AsyncSession, device_id: uuid.UUID) -> None:
    """Remove a device; its telemetry goes with it (ON DELETE CASCADE)."""
    await db.execute(delete(Device).where(Device.id == device_id))
    await db.flush()


async def get_live_by_claim_code_for_update(
    db: AsyncSession, claim_code: str, now: datetime
) -> Device | None:
    """The device showing `claim_code` (on its row, or on a registration waiting beside it),
    while the code is live, read FOR UPDATE: a second claim of the same code waits for the first
    to commit, then finds the code spent (the row's here; one beside it, when the caller reads it
    again under this lock)."""
    beside = select(DeviceWaitingKey.device_id).where(
        DeviceWaitingKey.claim_code == claim_code,
        DeviceWaitingKey.claim_code_expires_at > now,
    )
    found: Device | None = await db.scalar(
        select(Device)
        .where(
            or_(
                and_(
                    Device.claim_code == claim_code, Device.claim_code_expires_at > now
                ),
                Device.id.in_(beside),
            )
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return found


async def get_live_by_claim_code(
    db: AsyncSession, claim_code: str, now: datetime
) -> Device | None:
    """The device showing `claim_code`, while the code is live."""
    found: Device | None = await db.scalar(
        select(Device).where(
            Device.claim_code == claim_code, Device.claim_code_expires_at > now
        )
    )
    return found


async def get_for_update(db: AsyncSession, device_id: uuid.UUID) -> Device | None:
    """The device, read FOR UPDATE and fresh: a claim committing meanwhile is waited for and
    seen, so a write decided on its status is never decided on a stale one."""
    found: Device | None = await db.scalar(
        select(Device)
        .where(Device.id == device_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return found


async def get_by_mac_for_update(db: AsyncSession, mac_address: str) -> Device | None:
    """The device with this MAC, read FOR UPDATE and fresh (see get_for_update)."""
    found: Device | None = await db.scalar(
        select(Device)
        .where(Device.mac_address == mac_address)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return found


async def unclaimed(
    db: AsyncSession,
) -> list[tuple[uuid.UUID, str | None, datetime | None, datetime]]:
    """Every unclaimed device: (id, address, last seen, first seen). A MAC is all a registration
    proves, so any address may have sent one for a display that is not its own: of those with a
    registration still waiting for it, the display counts for the one that holds the fewest."""
    rows = (
        await db.execute(
            select(
                Device.id, Device.claim_address, Device.last_seen_at, Device.created_at
            ).where(Device.status == DeviceStatus.UNCLAIMED)
        )
    ).all()
    senders: dict[uuid.UUID, set[str | None]] = {
        device_id: {address} for device_id, address, _, _ in rows
    }
    waiting = await db.execute(
        select(DeviceWaitingKey.device_id, DeviceWaitingKey.claim_address)
    )
    for device_id, address in waiting.all():
        if device_id in senders:
            senders[device_id].add(address)
    held = Counter(address for sent in senders.values() for address in sent)
    return [
        (
            device_id,
            min(senders[device_id], key=lambda address: (held[address], address or "")),
            seen,
            created,
        )
        for device_id, _, seen, created in rows
    ]


# Any number no other advisory lock of this database uses.
_REGISTRATION_TURN = 221_019


async def take_registration_turn(db: AsyncSession) -> None:
    """Wait for any other registration's transaction to end, and hold the next until this one's."""
    await db.execute(select(func.pg_advisory_xact_lock(_REGISTRATION_TURN)))


async def delete_unclaimed(db: AsyncSession, device_id: uuid.UUID) -> None:
    """Remove the device if it is still unclaimed: one being claimed meanwhile is waited for,
    and kept."""
    await db.execute(
        delete(Device).where(
            Device.id == device_id, Device.status == DeviceStatus.UNCLAIMED
        )
    )


async def delete_telemetry_before(
    db: AsyncSession, device_id: uuid.UUID, cutoff: datetime
) -> None:
    """Remove the display's reports from before `cutoff`."""
    await db.execute(
        delete(DeviceTelemetry).where(
            DeviceTelemetry.device_id == device_id, DeviceTelemetry.time < cutoff
        )
    )


async def delete_unclaimed_unseen_since(db: AsyncSession, cutoff: datetime) -> None:
    """Remove the unclaimed devices last seen before `cutoff` (their telemetry goes with them)."""
    await db.execute(
        delete(Device).where(
            Device.status == DeviceStatus.UNCLAIMED, Device.last_seen_at < cutoff
        )
    )
