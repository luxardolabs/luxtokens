"""device night mode: what a desk display does in its night hours (LUXTOKENS-108)

WHY
---
The owner approved one per-display setting for the night (2026-12-08, "yes to both"; the red
clock added the same day): dim to the night level (what every display does today), turn the
screen off, or show only the clock, in the theme's colors or in one dim red. The admin sets it on
the display's edit page; /config carries it as `night_mode` (docs/API.md).

Additive: one column with a default; every existing display keeps dimming at night.

ROLLBACK
--------
Downgrade drops the column: the choice is lost, and /config no longer carries it (the firmware
reads a missing night_mode as dim).

Revision ID: 011_device_night_mode
Revises: 010_event_daily_rollup
"""

import sqlalchemy as sa

from alembic import op

revision = "011_device_night_mode"
down_revision = "010_event_daily_rollup"
branch_labels = None
depends_on = None

NIGHT_MODE = sa.Enum(
    "dim", "off", "clock", "red_clock", name="night_mode", native_enum=False
)


def upgrade() -> None:
    op.add_column(
        "device",
        sa.Column("night_mode", NIGHT_MODE, server_default="dim", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_device_night_mode"),
        "device",
        "night_mode IN ('dim', 'off', 'clock', 'red_clock')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_device_night_mode"), "device", type_="check")
    op.drop_column("device", "night_mode")
