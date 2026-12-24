"""users.devices_valid_after: the cut-off before which no device cookie of the account counts
(LUXTOKENS-181)

WHY
---
luxarch 0.388.1's admin bootstrap (v15, crud v12) runs OWASP's device-cookie protocol on the
sign-in: a browser that signed in holds a signed cookie that skips the untrusted lockout. A
password set (a change, a recovery reset) revokes every such cookie by moving this cut-off, in
the same transaction as the new hash. It is a column of its own: `sessions_valid_after` also
moves on a logout, which must leave the browser trusted.

Additive: one nullable timestamptz, set to the upgrade's moment on every existing account. Every
account keeps signing in, and every device cookie minted before the upgrade is revoked: on the
first upgrade none exists yet, and after a rollback (its downgrade drops the cut-off) the upgrade
that follows does not revive a cookie a password change had revoked.

ROLLBACK
--------
Downgrade drops the column: the cut-off is lost, and the 0.388.0 code before this release reads
no device cookie. Upgrading again revokes every cookie minted before it, so each browser is
trusted again at its next sign-in.

Revision ID: 017_user_devices_valid_after
Revises: 016_device_clock_flip
"""

import sqlalchemy as sa

from alembic import op

revision = "017_user_devices_valid_after"
down_revision = "016_device_clock_flip"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("devices_valid_after", sa.DateTime(timezone=True), nullable=True),
    )
    # The wall clock, not the transaction's start: a cookie minted earlier in the same
    # transaction is before the cut-off too.
    op.execute("UPDATE users SET devices_valid_after = clock_timestamp()")


def downgrade() -> None:
    op.drop_column("users", "devices_valid_after")
