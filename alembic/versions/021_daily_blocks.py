"""daily blocks: claude_event and claude_metric are stored a day at a time and compressed a day later

WHY
---
In blocks of 7 days compressed after 7 days, the last 7 to 14 days are always uncompressed, and they
were four fifths of the database. A block of one day, compressed once it is a day old, leaves two
days at most: on 29 days of real usage (3.1 million events, 1.0 million points) the database went
from 5.4 GB to 1.5 GB, and each read measured got faster (Insights over 7 days, 7.3 s to 6.0 s).
A retried or late export into a compressed block is still stored once (telemetry_crud).

Events are dropped after 30 days, so their blocks never pile up. Metric points are kept for good, so
their daily blocks are merged into blocks of 7 days as they are compressed: about 52 a year.

Additive: no row changes, and no block that exists is rewritten here. The new length is for blocks
made from now on; the one that is open keeps its 7 days, and the policy compresses it a day after it
ends. The policy's first run compresses what is already older than a day.

ROLLBACK
--------
Downgrade gives new blocks 7 days again and compresses them after 7 days. Blocks already made keep
their length, and stay compressed: both are read and written the same way.

Revision ID: 021_daily_blocks
Revises: 020_event_daily_zone
"""

from alembic import op

revision = "021_daily_blocks"
down_revision = "020_event_daily_zone"
branch_labels = None
depends_on = None

TABLES = ("claude_event", "claude_metric")


def _blocks(length: str, compress_after: str) -> None:
    for table in TABLES:
        op.execute(f"SELECT set_chunk_time_interval('{table}', INTERVAL '{length}')")
        op.execute(f"SELECT remove_compression_policy('{table}', if_exists => true)")
        op.execute(
            f"SELECT add_compression_policy('{table}', INTERVAL '{compress_after}',"
            " if_not_exists => true)"
        )


def upgrade() -> None:
    op.execute(
        "ALTER TABLE claude_metric SET"
        " (timescaledb.compress_chunk_time_interval = '7 days')"
    )
    _blocks("1 day", "1 day")


def downgrade() -> None:
    _blocks("7 days", "7 days")
    op.execute(
        "ALTER TABLE claude_metric SET (timescaledb.compress_chunk_time_interval = '0')"
    )
