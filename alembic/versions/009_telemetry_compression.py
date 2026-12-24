"""telemetry compression: claude_event and claude_metric compress their chunks older than 7 days

WHY
---
Every event carries about 1.3 KB of attributes, mostly the same keys and values from one event to
the next, and every metric point repeats its tags: uncompressed, the store grew about 200 MB a
day (3.4 GB after 17 days, 2.8 GB of it events). TimescaleDB's columnstore compresses each chunk
once it is older than 7 days, by a policy, the job TimescaleDB runs in the database.

Segmented by `name`, the column every read of either table filters on (a metric's name, an
event's kind), and ordered by time (newest first), the column every read bounds: a compressed
chunk answers the same reads, touching the segments of the names it asks for. A row inserted
into a compressed chunk (a retried export, the InfluxDB backfill) is stored once: the insert's
ON CONFLICT DO NOTHING holds there, and the insert lifts TimescaleDB's per-transaction cap on
the rows it decompresses to check (telemetry_crud.UNCAPPED_DECOMPRESSION), which one backfilled day
over a busy compressed week passes.

Additive: no row changes; only how old chunks are stored. A later migration can still add or drop
a column, add an index or drop chunks; changing a column's type needs every chunk decompressed
first (decompress_chunk), as the downgrade below does.

ROLLBACK
--------
Downgrade removes both policies, decompresses every compressed chunk and turns compression off.
Decompressing needs the disk the rows took uncompressed (check free space first).

Revision ID: 009_telemetry_compression
Revises: 008_playlist_show_countdown
"""

from alembic import op

revision = "009_telemetry_compression"
down_revision = "008_playlist_show_countdown"
branch_labels = None
depends_on = None

TABLES = ("claude_event", "claude_metric")
COMPRESS_AFTER = "7 days"


def upgrade() -> None:
    for table in TABLES:
        op.execute(
            f"ALTER TABLE {table} SET ("
            "timescaledb.compress, "
            "timescaledb.compress_segmentby = 'name', "
            "timescaledb.compress_orderby = 'time DESC, id DESC')"
        )
        op.execute(
            f"SELECT add_compression_policy('{table}', INTERVAL '{COMPRESS_AFTER}',"
            " if_not_exists => true)"
        )


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"SELECT remove_compression_policy('{table}', if_exists => true)")
        op.execute(
            f"SELECT decompress_chunk(c, if_compressed => true) FROM show_chunks('{table}') c"
        )
        op.execute(f"ALTER TABLE {table} SET (timescaledb.compress = false)")
