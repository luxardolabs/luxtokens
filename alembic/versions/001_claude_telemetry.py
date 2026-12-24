"""claude_metric and claude_event: Claude Code's OTLP metrics and events, as TimescaleDB hypertables

WHY
---
Claude Code sends OTLP straight to luxtokens, which stores every metric data point and every event
here. Both tables are hypertables partitioned on `time` in 7-day chunks, so a read
bounded by a time range touches only the chunks it needs. A hypertable's unique indexes must
include its partition column, so each table's primary key is (id, time), and the series index that
keeps a retried export from being stored twice ends in `time`.

ROLLBACK
--------
Downgrade drops both tables and every row in them: restore from a backup instead of downgrading a
database that holds data.

Revision ID: 001_claude_telemetry
Revises:
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "001_claude_telemetry"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")

    op.create_table(
        "claude_metric",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=True),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=True),
        sa.Column("host_name", sa.Text(), nullable=True),
        sa.Column("repository", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("type", sa.Text(), nullable=True),
        sa.Column(
            "attributes", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("series_key", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "time", name=op.f("pk_claude_metric")),
    )
    op.create_index("ix_claude_metric_name_time", "claude_metric", ["name", "time"])
    op.create_index(
        "ix_claude_metric_session_id_time", "claude_metric", ["session_id", "time"]
    )
    op.create_index(
        "uq_claude_metric_series_key_start_time_time",
        "claude_metric",
        ["series_key", "start_time", "time"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )

    op.create_table(
        "claude_event",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=True),
        sa.Column("host_name", sa.Text(), nullable=True),
        sa.Column("repository", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column(
            "attributes", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("series_key", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "time", name=op.f("pk_claude_event")),
    )
    op.create_index("ix_claude_event_name_time", "claude_event", ["name", "time"])
    op.create_index(
        "ix_claude_event_session_id_time", "claude_event", ["session_id", "time"]
    )
    op.create_index(
        "uq_claude_event_series_key_time",
        "claude_event",
        ["series_key", "time"],
        unique=True,
    )

    # 7-day chunks; the tables are empty, so nothing is migrated into them. No default time index:
    # every index the tables carry is the models' own, above.
    op.execute(
        "SELECT create_hypertable('claude_metric', by_range('time', INTERVAL '7 days'), "
        "create_default_indexes => false)"
    )
    op.execute(
        "SELECT create_hypertable('claude_event', by_range('time', INTERVAL '7 days'), "
        "create_default_indexes => false)"
    )


def downgrade() -> None:
    op.drop_table("claude_event")
    op.drop_table("claude_metric")
