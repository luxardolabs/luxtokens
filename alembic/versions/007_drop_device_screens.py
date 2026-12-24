"""drop the device table's own screen columns: a display's screens are its playlist's

WHY
---
006_device_playlists copied each display's screens (pages, page_seconds, page_show_seconds,
rotate_seconds) into a playlist of its own. Nothing reads the device's copies, so they go: one
store for a display's screens. The owner chose to drop them in the same release as 006
(LUXTOKENS-78): a build older than 006 cannot serve against this schema.

ROLLBACK
--------
Downgrade adds the four columns back and fills each display's from the playlist it shows, or
with the standard screens (no playlist), then restores their constraints. Nothing is lost.

Revision ID: 007_drop_device_screens
Revises: 006_device_playlists
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "007_drop_device_screens"
down_revision = "006_device_playlists"
branch_labels = None
depends_on = None

# The standard screens and their refresh seconds, as a display with no playlist reads them.
STANDARD_PAGES = (
    "ARRAY['overview','sessions','requests','breakdown','hosts','today','trends']"
)
STANDARD_SECONDS = (
    '{"overview": 30, "sessions": 15, "requests": 10, "breakdown": 60, "hosts": 60,'
    ' "today": 60, "trends": 60, "spark": 30, "now": 15, "month": 60}'
)
# How long each of them stays (device_core_service.DEFAULT_ROTATE_SECONDS).
STANDARD_ROTATE_SECONDS = 30


def upgrade() -> None:
    for name in (
        "ck_device_page_seconds_object",
        "ck_device_page_show_seconds_object",
        "ck_device_rotate_seconds_range",
    ):
        op.drop_constraint(op.f(name), "device", type_="check")
    for column in ("pages", "page_seconds", "page_show_seconds", "rotate_seconds"):
        op.drop_column("device", column)


def downgrade() -> None:
    op.add_column(
        "device", sa.Column("pages", postgresql.ARRAY(sa.Text()), nullable=True)
    )
    op.add_column(
        "device", sa.Column("page_seconds", postgresql.JSONB(), nullable=True)
    )
    op.add_column(
        "device",
        sa.Column(
            "page_show_seconds",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=True,
        ),
    )
    op.add_column(
        "device", sa.Column("rotate_seconds", sa.SmallInteger(), nullable=True)
    )
    # Every row, each from the playlist it shows (the standard screens with none).
    shown = "(SELECT p.{0} FROM device_playlist AS p WHERE p.id = device.playlist_id)"
    op.execute(
        f"""
        UPDATE device
        SET pages = coalesce({shown.format("pages")}, {STANDARD_PAGES}),
            page_seconds = coalesce({shown.format("page_seconds")}, '{STANDARD_SECONDS}'::jsonb),
            page_show_seconds = coalesce({shown.format("page_show_seconds")}, '{{}}'::jsonb),
            rotate_seconds = coalesce({shown.format("rotate_seconds")}, {STANDARD_ROTATE_SECONDS})
        """
    )
    for column in ("pages", "page_seconds", "page_show_seconds", "rotate_seconds"):
        op.alter_column("device", column, nullable=False)
    op.create_check_constraint(
        op.f("ck_device_page_seconds_object"),
        "device",
        "jsonb_typeof(page_seconds) = 'object'",
    )
    op.create_check_constraint(
        op.f("ck_device_page_show_seconds_object"),
        "device",
        "jsonb_typeof(page_show_seconds) = 'object'",
    )
    op.create_check_constraint(
        op.f("ck_device_rotate_seconds_range"),
        "device",
        "rotate_seconds BETWEEN 0 AND 3600",
    )
