"""event daily rollup without its group indexes, so a long tag cannot stop its refresh
(LUXTOKENS-221)

WHY
---
TimescaleDB gives a continuous aggregate's materialized table one btree index per group column
(name, host_name, repository, model, item, user_name, effort, skill, mcp), each with the day. An
index row holds about 2,700 bytes, so one event whose tool name (or any of the others) is longer
fails the whole refresh: no later day is materialized while the event is in the refresh's window,
and those days are lost for good once the raw events are dropped after 30 days. The intake keeps
each tag to 512 bytes; rows stored before that, and rows copied by make dev-sync, are not cut.

Every read of the rollup is bounded by its days, which keep their own index, so the group indexes
are dropped. No row changes and nothing is rebuilt: safe while the app runs.

ROLLBACK
--------
Downgrade creates the same indexes again; it fails, changing nothing, while a longer value is held.

Revision ID: 018_event_daily_group_indexes
Revises: 017_user_devices_valid_after
"""

import sqlalchemy as sa

from alembic import op

revision = "018_event_daily_group_indexes"
down_revision = "017_user_devices_valid_after"
branch_labels = None
depends_on = None

VIEW = "claude_event_daily"
GROUPS = (
    "name",
    "host_name",
    "repository",
    "model",
    "item",
    "user_name",
    "effort",
    "skill",
    "mcp",
)


def _table() -> tuple[str, str]:
    """The materialized table's schema and name."""
    row = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT materialization_hypertable_schema, materialization_hypertable_name"
                " FROM timescaledb_information.continuous_aggregates WHERE view_name = :view"
            ),
            {"view": VIEW},
        )
        .one()
    )
    return str(row[0]), str(row[1])


def upgrade() -> None:
    schema, table = _table()
    found = op.get_bind().execute(
        sa.text(
            "SELECT i.relname, a.attname FROM pg_index x"
            " JOIN pg_class i ON i.oid = x.indexrelid"
            " JOIN pg_class t ON t.oid = x.indrelid"
            " JOIN pg_namespace n ON n.oid = t.relnamespace"
            " JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = x.indkey[0]"
            " WHERE n.nspname = :schema AND t.relname = :table"
        ),
        {"schema": schema, "table": table},
    )
    for index, first_column in found.all():
        if first_column in GROUPS:
            op.execute(f'DROP INDEX "{schema}"."{index}"')


def downgrade() -> None:
    schema, table = _table()
    for column in GROUPS:
        op.execute(
            f'CREATE INDEX "{table}_{column}_day_idx" ON "{schema}"."{table}"'
            f' ("{column}", day DESC)'
        )
