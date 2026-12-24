"""users: the admin who signs in to /admin/

WHY
---
The device admin pages (claim, settings, firmware) sit behind a sign-in. The account follows
FLEET-ADMIN-BOOTSTRAP-STANDARD: created once on an empty table (INITIAL_ADMIN_* or /setup), with
`must_change_password` for a seeded or reset password, and `sessions_valid_after` so a logout or a
new password ends every session issued before it (FLEET-AUTH-SESSION-STANDARD §2.1, §2.5). The
columns are luxcapital's `users` table (its 001_baseline and 004_user_sessions_valid_after).

Additive: one new table; nothing existing changes.

ROLLBACK
--------
Downgrade drops the table: the admin account is gone, and the next start opens /setup again.

Revision ID: 003_users
Revises: 002_devices
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "003_users"
down_revision = "002_devices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("username", sa.String(150), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "must_change_password",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("sessions_valid_after", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("username", name=op.f("uq_users_username")),
    )


def downgrade() -> None:
    op.drop_table("users")
