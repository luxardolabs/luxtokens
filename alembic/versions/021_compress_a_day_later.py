"""compress a day later: usage is compressed once it is a day old, and events are stored by the day

WHY
---
In chunks of 7 days compressed after 7 days, the last 7 to 14 days are always uncompressed, and they
were most of the database. Events, four fifths of it, go into chunks of a day, each compressed once
it is a day old (the policy runs twice a day), so two and a half days of them at most are
uncompressed. On 29 days of real usage (3.1 million
events, 1.0 million points) the events went from 4.3 GB to 1.3 GB, and each read of them measured got
faster (Insights over 7 days, 7.3 s to 6.0 s). They are dropped after 30 days, so their chunks never
pile up.

Metric points are kept for good, so theirs stay chunks of 7 days, about 52 a year, compressed a day
after they end. TimescaleDB can merge daily chunks into weekly ones as it compresses them, but the
merge locks both, and a read or an export that holds the one and waits for the other is deadlocked.

A retried or late export into a compressed chunk is still stored once (telemetry_crud).

Additive: no row changes, and no chunk that exists is rewritten here. The chunk of events that is open
keeps its 7 days, and the policy compresses it a day after it ends. The policy's first run compresses
what already ended more than a day ago.

ROLLBACK
--------
Downgrade gives new chunks of events 7 days again and compresses both tables after 7 days. Chunks
already made keep their length, and stay compressed: both are read and written the same way.

Revision ID: 021_compress_a_day_later
Revises: 020_event_daily_zone
"""

from alembic import op

revision = "021_compress_a_day_later"
down_revision = "020_event_daily_zone"
branch_labels = None
depends_on = None

TABLES = ("claude_event", "claude_metric")


def _compress_after(age: str) -> None:
    for table in TABLES:
        op.execute(f"SELECT remove_compression_policy('{table}', if_exists => true)")
        op.execute(
            f"SELECT add_compression_policy('{table}', INTERVAL '{age}',"
            " if_not_exists => true)"
        )


def upgrade() -> None:
    op.execute("SELECT set_chunk_time_interval('claude_event', INTERVAL '1 day')")
    _compress_after("1 day")


def downgrade() -> None:
    op.execute("SELECT set_chunk_time_interval('claude_event', INTERVAL '7 days')")
    _compress_after("7 days")
