"""which servers are pinned to Today (LUXTOKENS-265)

WHY
---
Today drew two charts for every server, and hiding one was each browser's own choice. A pin is kept
here instead, so every browser and every display shows the same servers.

Additive: a new, empty table. While it is empty every server counts as pinned, and the app's start
writes a row for each server it knows, pinned; one added to METRIC_HOSTS after that starts unpinned.

ROLLBACK
--------
Downgrade drops the table and its pins; the release before it draws every server.

Revision ID: 022_metric_host_pins
Revises: 021_compress_a_day_later
"""

import sqlalchemy as sa

from alembic import op

revision = "022_metric_host_pins"
down_revision = "021_compress_a_day_later"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "metric_host",
        sa.Column("host", sa.Text(), nullable=False),
        sa.Column("pinned", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("host", name=op.f("pk_metric_host")),
    )


def downgrade() -> None:
    op.drop_table("metric_host")
