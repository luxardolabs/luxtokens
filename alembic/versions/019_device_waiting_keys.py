"""registrations of a display that wait beside a newer one (LUXTOKENS-221)

WHY
---
A device row holds one waiting registration: its key and the claim code on its screen. Another
registration of the same MAC, which takes no credential, overwrote both, so a stranger who knew the
MAC could keep a display that had been reset from pairing. The registration that was waiting now
moves to device_waiting_key, where its key and code go on working; claim_address on both is where a
registration came from, which decides whose is dropped when too many wait.

Additive: no row changes. A registration waiting when this runs stays on its device's row.

ROLLBACK
--------
Downgrade drops the table and the column; a display waiting on a key held there answers 401,
registers again and shows a new code.

Revision ID: 019_device_waiting_keys
Revises: 018_event_daily_group_indexes
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "019_device_waiting_keys"
down_revision = "018_event_daily_group_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("device", sa.Column("claim_address", sa.Text(), nullable=True))
    op.create_table(
        "device_waiting_key",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("device_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("key_prefix", sa.Text(), nullable=False),
        sa.Column("key_hash", sa.Text(), nullable=False),
        sa.Column("claim_code", sa.Text(), nullable=True),
        sa.Column("claim_code_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claim_address", sa.Text(), nullable=True),
        sa.Column("waiting_since", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["device_id"],
            ["device.id"],
            name=op.f("fk_device_waiting_key_device_id_device"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_waiting_key")),
        sa.UniqueConstraint(
            "key_prefix", name=op.f("uq_device_waiting_key_key_prefix")
        ),
        sa.UniqueConstraint(
            "claim_code", name=op.f("uq_device_waiting_key_claim_code")
        ),
    )
    op.create_index(
        op.f("ix_device_waiting_key_device_id"), "device_waiting_key", ["device_id"]
    )


def downgrade() -> None:
    op.drop_table("device_waiting_key")
    op.drop_column("device", "claim_address")
