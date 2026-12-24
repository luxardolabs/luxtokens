"""device telemetry reset_reason and crash: why a D1001 last restarted, and the crash it held
(LUXTOKENS-139)

WHY
---
A display that crashed restarts and carries on; only its own crash handler knows what happened
(owner, 2026-12-10, LUXTOKENS-138). Each telemetry report names why the display last restarted,
and carries its last crash until a report holding it is stored and answered crash_stored; these
columns keep both, and `make device-crashes` reads each display's last crash and recent starts
(docs/API.md).

Additive: two nullable columns; every stored report reads as one that named no reason and held no
crash.

ROLLBACK
--------
Downgrade drops both columns and every crash stored in them; the reports themselves are kept, and a
display that still sends them has the fields ignored (and, never answered crash_stored, keeps its
crash).

Revision ID: 014_device_crash
Revises: 013_event_daily_request_tags
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "014_device_crash"
down_revision = "013_event_daily_request_tags"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "device_telemetry", sa.Column("reset_reason", sa.Text(), nullable=True)
    )
    op.add_column(
        "device_telemetry", sa.Column("crash", postgresql.JSONB(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("device_telemetry", "crash")
    op.drop_column("device_telemetry", "reset_reason")
