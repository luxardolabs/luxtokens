"""device playlists: the screens a display shows become a named playlist the display points at

WHY
---
The owner chose luxwx's model for the admin's display management (LUXTOKENS-77): playlists are
managed on their own (a Playlists tab), and each display picks one. A playlist holds what a
display's row held for its screens: the pages in order, each one's refresh and show time, and
the default show time.

This revision creates `device_playlist`, adds `device.playlist_id`, and copies each display's
screen settings into a playlist of its own, named after the display (its MAC when unnamed). A
name already given to another playlist gets the display's MAC; then the MAC alone; then the
display's id; none is "Standard screens", what the pages call a display with no playlist.
007_drop_device_screens drops the columns it copies from.

ROLLBACK
--------
Downgrade drops `device.playlist_id` and `device_playlist`; the display's own columns (back
since 007's downgrade refilled them from its playlist) hold its screens.

Revision ID: 006_device_playlists
Revises: 005_device_time_format
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "006_device_playlists"
down_revision = "005_device_time_format"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "device_playlist",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("pages", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("page_seconds", postgresql.JSONB(), nullable=False),
        sa.Column("page_show_seconds", postgresql.JSONB(), nullable=False),
        sa.Column("rotate_seconds", sa.SmallInteger(), nullable=False),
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
        sa.CheckConstraint(
            "char_length(name) BETWEEN 1 AND 64",
            name=op.f("ck_device_playlist_name_length"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(page_seconds) = 'object'",
            name=op.f("ck_device_playlist_page_seconds_object"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(page_show_seconds) = 'object'",
            name=op.f("ck_device_playlist_page_show_seconds_object"),
        ),
        sa.CheckConstraint(
            "rotate_seconds BETWEEN 0 AND 3600",
            name=op.f("ck_device_playlist_rotate_seconds_range"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_playlist")),
        sa.UniqueConstraint("name", name=op.f("uq_device_playlist_name")),
    )
    op.add_column("device", sa.Column("playlist_id", sa.UUID(), nullable=True))
    op.create_index(
        op.f("ix_device_playlist_id"), "device", ["playlist_id"], unique=False
    )
    op.create_foreign_key(
        op.f("fk_device_playlist_id_device_playlist"),
        "device",
        "device_playlist",
        ["playlist_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    # Each display's screens become its own playlist, the display pointing at it.
    bind = op.get_bind()
    displays = bind.execute(
        sa.text("SELECT id, name, mac_address FROM device ORDER BY mac_address")
    ).all()
    taken: set[str] = set()
    for device_id, name, mac in displays:
        playlist_name = _playlist_name(name, mac, str(device_id), taken)
        taken.add(playlist_name)
        playlist_id = uuid.uuid4()
        bind.execute(
            sa.text(
                "INSERT INTO device_playlist"
                " (id, name, pages, page_seconds, page_show_seconds, rotate_seconds)"
                " SELECT :playlist_id, :name, pages, page_seconds, page_show_seconds,"
                " rotate_seconds FROM device WHERE id = :device_id"
            ),
            {"playlist_id": playlist_id, "name": playlist_name, "device_id": device_id},
        )
        bind.execute(
            sa.text(
                "UPDATE device SET playlist_id = :playlist_id WHERE id = :device_id"
            ),
            {"playlist_id": playlist_id, "device_id": device_id},
        )


# What the admin pages call a display with no playlist; no playlist takes it.
STANDARD_SCREENS_NAME = "Standard screens"
NAME_MAX = 64


_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\ufe0e\ufe0f"))


def _as_drawn(name: str) -> str:
    """A name as a page shows it: no zero-width characters, whitespace runs one space, case
    folded (the app's playlist name check compares the same way)."""
    return " ".join(name.translate(_ZERO_WIDTH).split()).casefold()


def _playlist_name(name: str | None, mac: str, device_id: str, taken: set[str]) -> str:
    """A display's playlist name: its own (its MAC when it has none); when another playlist
    has that, the name with its MAC; then the MAC; then the display's id. Each is at most 64
    characters, and a MAC and an id are each one display's alone."""
    base = name or mac
    for candidate in (
        base,
        f"{base[: NAME_MAX - len(mac) - 3]} · {mac}",
        mac,
        device_id,
    ):
        if candidate not in taken and _as_drawn(candidate) != _as_drawn(
            STANDARD_SCREENS_NAME
        ):
            return candidate
    raise RuntimeError(f"no free playlist name for display {device_id}")


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_device_playlist_id_device_playlist"), "device", type_="foreignkey"
    )
    op.drop_index(op.f("ix_device_playlist_id"), table_name="device")
    op.drop_column("device", "playlist_id")
    op.drop_table("device_playlist")
