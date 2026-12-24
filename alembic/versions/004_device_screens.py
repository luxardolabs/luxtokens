"""device screens: a show time per screen, and the screen a display has on now

WHY
---
The owner gave each of a display's screens its own show time (docs/API.md, `page_show_seconds`:
a screen not in it follows `rotate_seconds`), and the display's admin page marks the screen it
has on now, as luxwx's playlist did. The display reports that screen with its telemetry
(`current_page`); the device row keeps the latest and when it was reported.

Additive: four nullable or defaulted columns; an existing device has no per-screen show time
(`{}`), so it turns as before.

ROLLBACK
--------
Downgrade drops the four columns: the show times the admin set and the reported screens are
lost, and every screen follows `rotate_seconds` again.

Revision ID: 004_device_screens
Revises: 003_users
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "004_device_screens"
down_revision = "003_users"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "device",
        sa.Column(
            "page_show_seconds",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_device_page_show_seconds_object"),
        "device",
        "jsonb_typeof(page_show_seconds) = 'object'",
    )
    op.add_column("device", sa.Column("current_page", sa.Text(), nullable=True))
    op.add_column(
        "device",
        sa.Column("current_page_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "device_telemetry", sa.Column("current_page", sa.Text(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("device_telemetry", "current_page")
    op.drop_column("device", "current_page_at")
    op.drop_column("device", "current_page")
    op.drop_constraint(
        op.f("ck_device_page_show_seconds_object"), "device", type_="check"
    )
    op.drop_column("device", "page_show_seconds")
