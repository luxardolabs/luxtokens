"""device time format: a desk display's clock, 12-hour (AM/PM) or 24-hour

WHY
---
The owner wants times shown with AM/PM, keeping 24-hour as a choice. The admin sets
it per display on its page; /config carries it as `time_format` (docs/API.md).

Additive: one column with a default; an existing display shows 12-hour time from its next config
read.

ROLLBACK
--------
Downgrade drops the column: the choice is lost, and /config no longer carries it.

Revision ID: 005_device_time_format
Revises: 004_device_screens
"""

import sqlalchemy as sa

from alembic import op

revision = "005_device_time_format"
down_revision = "004_device_screens"
branch_labels = None
depends_on = None

TIME_FORMAT = sa.Enum("12h", "24h", name="time_format", native_enum=False)


def upgrade() -> None:
    op.add_column(
        "device",
        sa.Column("time_format", TIME_FORMAT, server_default="12h", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_device_time_format"), "device", "time_format IN ('12h', '24h')"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_device_time_format"), "device", type_="check")
    op.drop_column("device", "time_format")
