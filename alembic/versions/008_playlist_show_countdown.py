"""playlist show_countdown: whether a display draws its countdown line (LUXTOKENS-80)

WHY
---
The D1001 draws a one-pixel line along its bottom edge that fills over a page's show time while
the rotation turns (LUXTOKENS-58). The owner wants it "if enabled", as luxwx's kiosk playlists
have `show_progress_bar`: a playlist setting, on by default, that /config carries as
`show_countdown` (docs/API.md).

Additive: one column with a default; every existing playlist keeps the line on.

ROLLBACK
--------
Downgrade drops the column: the choice is lost, and /config no longer carries it (the firmware
treats a missing key as on).

Revision ID: 008_playlist_show_countdown
Revises: 007_drop_device_screens
"""

import sqlalchemy as sa

from alembic import op

revision = "008_playlist_show_countdown"
down_revision = "007_drop_device_screens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "device_playlist",
        sa.Column(
            "show_countdown", sa.Boolean(), server_default=sa.true(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_column("device_playlist", "show_countdown")
