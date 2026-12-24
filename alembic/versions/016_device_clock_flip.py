"""device clock flip: whether a D1001's clock flips its digits like a split-flap clock
(LUXTOKENS-176, for LUXTOKENS-174)

WHY
---
The owner asked for a vintage flip-clock animation on the D1001's CLOCK page, on when a display
setting enables it (LUXTOKENS-174). The admin ticks "Flip clock" on the display's edit page; /config
carries it as `clock_flip` (docs/API.md), and it is part of `config_version`, so a change reaches
the display at its next usage read.

Additive: one boolean column, NOT NULL with a server default of false; every existing display keeps
its plain clock.

ROLLBACK
--------
Downgrade drops the column: the choice is lost, and /config no longer carries it (the firmware
reads a missing clock_flip as false).

Revision ID: 016_device_clock_flip
Revises: 015_device_power
"""

import sqlalchemy as sa

from alembic import op

revision = "016_device_clock_flip"
down_revision = "015_device_power"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "device",
        sa.Column(
            "clock_flip", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_column("device", "clock_flip")
