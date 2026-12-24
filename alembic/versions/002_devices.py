"""device and device_telemetry: the desk displays the device API serves, and their reports

WHY
---
The D1001 desk display registers itself, is claimed by an admin and reads its settings from the
server (docs/API.md, "Device API"). `device` holds one row per device: its key's prefix and
SHA-256 (never the key), a pending key's while a re-registration of a claimed device waits for an
admin, its claim code while one is shown, and the settings the admin chose.
`device_telemetry` holds each report the device posts, read per device over a time range.

Additive: two new tables; nothing existing changes.

ROLLBACK
--------
Downgrade drops both tables: every registered device then answers 401 and
registers again, and its telemetry is lost.

Revision ID: 002_devices
Revises: 001_claude_telemetry
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "002_devices"
down_revision = "001_claude_telemetry"
branch_labels = None
depends_on = None

# Closed sets stored as VARCHAR (Enum with native_enum=False): no Postgres enum type to migrate.
HARDWARE_MODEL = sa.Enum("d1001", name="hardware_model", native_enum=False)
DEVICE_STATUS = sa.Enum(
    "unclaimed", "active", "disabled", name="device_status", native_enum=False
)
THEME_SCHEME = sa.Enum("dark", "light", name="theme_scheme", native_enum=False)


def upgrade() -> None:
    op.create_table(
        "device",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("mac_address", sa.Text(), nullable=False),
        sa.Column("hardware_model", HARDWARE_MODEL, nullable=False),
        sa.Column("status", DEVICE_STATUS, nullable=False),
        sa.Column("api_key_prefix", sa.Text(), nullable=False),
        sa.Column("api_key_hash", sa.Text(), nullable=False),
        sa.Column("pending_key_prefix", sa.Text(), nullable=True),
        sa.Column("pending_key_hash", sa.Text(), nullable=True),
        sa.Column("claim_code", sa.Text(), nullable=True),
        sa.Column("claim_code_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("pages", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("page_seconds", postgresql.JSONB(), nullable=False),
        sa.Column("brightness_day", sa.SmallInteger(), nullable=False),
        sa.Column("brightness_night", sa.SmallInteger(), nullable=False),
        sa.Column("night_start_hour", sa.SmallInteger(), nullable=False),
        sa.Column("night_end_hour", sa.SmallInteger(), nullable=False),
        sa.Column("theme_pack", sa.Text(), nullable=False),
        sa.Column("theme_scheme", THEME_SCHEME, nullable=False),
        sa.Column("auto_update", sa.Boolean(), nullable=False),
        sa.Column("rotate_seconds", sa.SmallInteger(), nullable=False),
        sa.Column("firmware_version", sa.Text(), nullable=True),
        sa.Column("wifi_rssi", sa.Integer(), nullable=True),
        sa.Column("battery_voltage", sa.Double(), nullable=True),
        sa.Column("uptime_seconds", sa.BigInteger(), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device")),
        sa.CheckConstraint(
            "brightness_day BETWEEN 0 AND 100",
            name=op.f("ck_device_brightness_day_percent"),
        ),
        sa.CheckConstraint(
            "brightness_night BETWEEN 0 AND 100",
            name=op.f("ck_device_brightness_night_percent"),
        ),
        sa.CheckConstraint(
            "night_start_hour BETWEEN 0 AND 23",
            name=op.f("ck_device_night_start_hour_hour"),
        ),
        sa.CheckConstraint(
            "night_end_hour BETWEEN 0 AND 23",
            name=op.f("ck_device_night_end_hour_hour"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(page_seconds) = 'object'",
            name=op.f("ck_device_page_seconds_object"),
        ),
        sa.CheckConstraint(
            "rotate_seconds BETWEEN 0 AND 3600",
            name=op.f("ck_device_rotate_seconds_range"),
        ),
        sa.CheckConstraint(
            "char_length(name) BETWEEN 1 AND 64", name=op.f("ck_device_name_length")
        ),
        sa.CheckConstraint(
            "status <> 'unclaimed' OR pending_key_prefix IS NULL",
            name=op.f("ck_device_unclaimed_has_no_pending_key"),
        ),
        # The closed sets the VARCHAR columns hold (the models' Enum(create_constraint=True)).
        sa.CheckConstraint(
            "hardware_model IN ('d1001')", name=op.f("ck_device_hardware_model")
        ),
        sa.CheckConstraint(
            "status IN ('unclaimed', 'active', 'disabled')",
            name=op.f("ck_device_device_status"),
        ),
        sa.CheckConstraint(
            "theme_scheme IN ('dark', 'light')", name=op.f("ck_device_theme_scheme")
        ),
        sa.UniqueConstraint("mac_address", name=op.f("uq_device_mac_address")),
        sa.UniqueConstraint("api_key_prefix", name=op.f("uq_device_api_key_prefix")),
        sa.UniqueConstraint(
            "pending_key_prefix", name=op.f("uq_device_pending_key_prefix")
        ),
        sa.UniqueConstraint("claim_code", name=op.f("uq_device_claim_code")),
    )

    op.create_table(
        "device_telemetry",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("device_id", sa.UUID(), nullable=False),
        sa.Column("time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("firmware_version", sa.Text(), nullable=True),
        sa.Column("wifi_rssi", sa.Integer(), nullable=True),
        sa.Column("battery_voltage", sa.Double(), nullable=True),
        sa.Column("free_heap_bytes", sa.BigInteger(), nullable=True),
        sa.Column("min_heap_bytes", sa.BigInteger(), nullable=True),
        sa.Column("uptime_seconds", sa.BigInteger(), nullable=True),
        sa.Column("wake_reason", sa.Text(), nullable=True),
        sa.Column("firmware_updated", sa.Boolean(), nullable=False),
        sa.Column("errors", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["device_id"],
            ["device.id"],
            name=op.f("fk_device_telemetry_device_id_device"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_telemetry")),
    )
    op.create_index(
        "ix_device_telemetry_device_id_time", "device_telemetry", ["device_id", "time"]
    )


def downgrade() -> None:
    op.drop_table("device_telemetry")
    op.drop_table("device")
