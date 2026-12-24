"""device telemetry page_frames: each D1001 screen's frame timings, as the display measured them
(LUXTOKENS-122)

WHY
---
The PC simulator draws about 24 times faster than the display, so a page's real frame timings come
only from the display itself (owner, 2026-12-09, LUXTOKENS-120). The display sends, in each
telemetry report, the latest timings of every screen shown since boot; this column keeps them, and
`make device-frames` reads the latest per screen for a firmware version (docs/API.md).

Additive: one nullable column; every stored report reads as one that sent no timings.

ROLLBACK
--------
Downgrade drops the column and every timing stored in it; the reports themselves are kept, and a
display that still sends page_frames has the field ignored.

Revision ID: 012_device_page_frames
Revises: 011_device_night_mode
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "012_device_page_frames"
down_revision = "011_device_night_mode"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "device_telemetry",
        sa.Column("page_frames", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("device_telemetry", "page_frames")
