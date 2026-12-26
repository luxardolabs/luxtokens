"""Desk displays (docs/API.md, "Device API"): one row per device, and its telemetry over time.

A device is found by its key's prefix (`api_key_prefix`, unique) and proven by the SHA-256 of
the whole key (`api_key_hash`): the key itself is never stored. A claim code is unique while it
is set, so an admin's code names one device.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    Enum,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    Text,
    false,
    func,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base_model import Base
from app.models.enum_model import (
    DeviceStatus,
    HardwareModel,
    NightMode,
    ThemeScheme,
    TimeFormat,
)


class DevicePlaylist(Base):
    """A named playlist of screens (luxwx's e-ink playlists): the screens a display shows, in
    order, each one's refresh cadence and show time, and the default show time. A display
    points at one (`Device.playlist_id`); none means the standard screens."""

    __tablename__ = "device_playlist"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(Text, unique=True)
    # Page ids (DevicePage values) in the order the display shows them.
    pages: Mapped[list[str]] = mapped_column(ARRAY(Text))
    # Page id → seconds between that page's reads.
    page_seconds: Mapped[dict[str, int]] = mapped_column(JSONB)
    # Page id → seconds the page stays on screen; a page not in it follows rotate_seconds.
    page_show_seconds: Mapped[dict[str, int]] = mapped_column(JSONB)
    # Seconds a page stays before the next one; 0: until swiped.
    rotate_seconds: Mapped[int] = mapped_column(SmallInteger)
    # Whether the display draws its countdown line (the page's show time, filling along the
    # bottom edge) while the rotation turns.
    show_countdown: Mapped[bool] = mapped_column(Boolean, server_default=true())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("char_length(name) BETWEEN 1 AND 64", name="name_length"),
        CheckConstraint(
            "jsonb_typeof(page_seconds) = 'object'", name="page_seconds_object"
        ),
        CheckConstraint(
            "jsonb_typeof(page_show_seconds) = 'object'",
            name="page_show_seconds_object",
        ),
        CheckConstraint(
            "rotate_seconds BETWEEN 0 AND 3600", name="rotate_seconds_range"
        ),
    )


class Device(Base):
    """A desk display, from its first registration until an admin deletes it."""

    __tablename__ = "device"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Upper case, colon separated; one row per MAC (registering again: docs/API.md, "Registering
    # again": an unclaimed device takes the new key, a claimed one holds it as pending).
    mac_address: Mapped[str] = mapped_column(Text, unique=True)
    hardware_model: Mapped[HardwareModel] = mapped_column(
        Enum(
            HardwareModel,
            name="hardware_model",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda e: [m.value for m in e],
            validate_strings=True,
        )
    )
    status: Mapped[DeviceStatus] = mapped_column(
        Enum(
            DeviceStatus,
            name="device_status",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda e: [m.value for m in e],
            validate_strings=True,
        )
    )
    api_key_prefix: Mapped[str] = mapped_column(Text, unique=True)
    api_key_hash: Mapped[str] = mapped_column(Text)
    # A re-registration of a claimed device: its key, kept apart until an admin claims the code.
    pending_key_prefix: Mapped[str | None] = mapped_column(Text, unique=True)
    pending_key_hash: Mapped[str | None] = mapped_column(Text)
    # The newest registration waiting to be claimed; the ones before it that still wait are
    # DeviceWaitingKey rows.
    claim_code: Mapped[str | None] = mapped_column(Text, unique=True)
    claim_code_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    # The network address that registration came from.
    claim_address: Mapped[str | None] = mapped_column(Text)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    name: Mapped[str | None] = mapped_column(Text)
    # The playlist the display shows; none: the standard screens. A playlist a display uses is
    # never deleted (RESTRICT).
    playlist_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("device_playlist.id", ondelete="RESTRICT"),
        index=True,
    )
    # Loaded with the device, in its own query (selectin): a locked read (FOR UPDATE) cannot
    # take an outer join, and the config answer reads the playlist on every call.
    playlist: Mapped[DevicePlaylist | None] = relationship(lazy="selectin")
    brightness_day: Mapped[int] = mapped_column(SmallInteger)
    brightness_night: Mapped[int] = mapped_column(SmallInteger)
    night_start_hour: Mapped[int] = mapped_column(SmallInteger)
    night_end_hour: Mapped[int] = mapped_column(SmallInteger)
    theme_pack: Mapped[str] = mapped_column(Text)
    theme_scheme: Mapped[ThemeScheme] = mapped_column(
        Enum(
            ThemeScheme,
            name="theme_scheme",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda e: [m.value for m in e],
            validate_strings=True,
        )
    )
    time_format: Mapped[TimeFormat] = mapped_column(
        Enum(
            TimeFormat,
            name="time_format",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda e: [m.value for m in e],
            validate_strings=True,
        ),
        server_default=TimeFormat.TWELVE.value,
    )
    # What it does in its night hours (night_start_hour to night_end_hour).
    night_mode: Mapped[NightMode] = mapped_column(
        Enum(
            NightMode,
            name="night_mode",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda e: [m.value for m in e],
            validate_strings=True,
        ),
        server_default=NightMode.DIM.value,
    )
    # Whether its clock flips its digits like a split-flap clock when the time changes.
    clock_flip: Mapped[bool] = mapped_column(Boolean, server_default=false())
    auto_update: Mapped[bool] = mapped_column(Boolean)
    # The last telemetry and config call, as the device reported them.
    firmware_version: Mapped[str | None] = mapped_column(Text)
    wifi_rssi: Mapped[int | None] = mapped_column(Integer)
    battery_voltage: Mapped[float | None] = mapped_column(Double)
    # On USB power, charging, and its VSYS_PG pin high (on battery): the last each report sent.
    on_ac: Mapped[bool | None] = mapped_column(Boolean)
    is_charging: Mapped[bool | None] = mapped_column(Boolean)
    vsys_pg: Mapped[bool | None] = mapped_column(Boolean)
    uptime_seconds: Mapped[int | None] = mapped_column(BigInteger)
    # The page on screen at the last report that named one, and that report's time.
    current_page: Mapped[str | None] = mapped_column(Text)
    current_page_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "brightness_day BETWEEN 0 AND 100", name="brightness_day_percent"
        ),
        CheckConstraint(
            "brightness_night BETWEEN 0 AND 100", name="brightness_night_percent"
        ),
        CheckConstraint(
            "night_start_hour BETWEEN 0 AND 23", name="night_start_hour_hour"
        ),
        CheckConstraint("night_end_hour BETWEEN 0 AND 23", name="night_end_hour_hour"),
        CheckConstraint("char_length(name) BETWEEN 1 AND 64", name="name_length"),
        CheckConstraint(
            "status <> 'unclaimed' OR pending_key_prefix IS NULL",
            name="unclaimed_has_no_pending_key",
        ),
    )


class DeviceWaitingKey(Base):
    """A registration still waiting to be claimed when another came in for the same MAC: its key
    reads the claim screen and its code can be claimed, as before. Registering proves only that
    the caller knows a MAC, so it never ends another's registration."""

    __tablename__ = "device_waiting_key"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("device.id", ondelete="CASCADE"), index=True
    )
    key_prefix: Mapped[str] = mapped_column(Text, unique=True)
    key_hash: Mapped[str] = mapped_column(Text)
    claim_code: Mapped[str | None] = mapped_column(Text, unique=True)
    # A day after its display last asked, so the largest is the one heard from last.
    claim_code_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    claim_address: Mapped[str | None] = mapped_column(Text)
    # When a newer registration took its place on the device's row.
    waiting_since: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DeviceTelemetry(Base):
    """One telemetry report from a device. Read per device over a bounded time range."""

    __tablename__ = "device_telemetry"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("device.id", ondelete="CASCADE")
    )
    time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    firmware_version: Mapped[str | None] = mapped_column(Text)
    wifi_rssi: Mapped[int | None] = mapped_column(Integer)
    battery_voltage: Mapped[float | None] = mapped_column(Double)
    # USB power present, the charger charging, the VSYS_PG pin high (on battery); null when unsent.
    on_ac: Mapped[bool | None] = mapped_column(Boolean)
    is_charging: Mapped[bool | None] = mapped_column(Boolean)
    vsys_pg: Mapped[bool | None] = mapped_column(Boolean)
    free_heap_bytes: Mapped[int | None] = mapped_column(BigInteger)
    min_heap_bytes: Mapped[int | None] = mapped_column(BigInteger)
    uptime_seconds: Mapped[int | None] = mapped_column(BigInteger)
    wake_reason: Mapped[str | None] = mapped_column(Text)
    firmware_updated: Mapped[bool] = mapped_column(Boolean)
    # The page on screen when the report was sent (a page id), when the device named one.
    current_page: Mapped[str | None] = mapped_column(Text)
    # [{"code": ..., "detail": ..., "at": ISO-8601 or null}] as the device sent them, at most 20.
    errors: Mapped[list[dict[str, str | None]]] = mapped_column(JSONB)
    # Each screen's frame timings since boot ([{"screen", "page", "first_ms", "paint_ms",
    # "paint_longest_ms", "entry_ms", "frames", "longest_ms", "drawing_ms", "gap_ms", "flip_ms",
    # "flip_frames", "flip_longest_ms", "flip_drawing_ms"}], docs/API.md); SQL NULL when the
    # report had none.
    page_frames: Mapped[list[dict[str, int | str | None]] | None] = mapped_column(
        JSONB(none_as_null=True)
    )
    # Why the display last restarted (a ResetReason value), when the report named one it knows.
    reset_reason: Mapped[str | None] = mapped_column(Text)
    # The crash the report carried ({"lines": [...]}, docs/API.md); SQL NULL when it had none.
    crash: Mapped[dict[str, list[str]] | None] = mapped_column(JSONB(none_as_null=True))

    __table_args__ = (Index("ix_device_telemetry_device_id_time", "device_id", "time"),)
