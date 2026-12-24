"""event daily rollup in the server's own time zone (LUXTOKENS-228)

WHY
---
claude_event_daily (migrations 010 and 013) buckets its days in America/Chicago, while spend, tokens
and sessions follow DEFAULT_TIMEZONE. On a server set to another zone its request counts and Insights'
tables cover other days than the spend beside them. The owner ruled (2026-12-23): the rollup's days
follow the server's zone.

A continuous aggregate's bucket cannot be altered, so the view is dropped and created again in
DEFAULT_TIMEZONE, every column, measure and policy as migration 013 made it, and without the group
indexes migration 018 dropped.

**A server on America/Chicago already holds the right days: nothing is changed there.** Elsewhere the
rebuild refuses, changing nothing, when it would lose a day: one that counts more events than the raw
events still hold (they are kept 30 days), or one older than 27 days. The hourly policy materializes
the last 29 days, in whole days of the new zone, and the view stops showing an older day after its
first refresh; an old day can begin inside a new one that starts up to 25 hours before it, and the
first refresh can come hours after the migration. (The deploy migrates before the new code starts.)

Created WITH NO DATA, the view reads every day from the raw events until the hourly policy
materializes the last 29 days.

ROLLBACK
--------
Downgrade rebuilds the view in America/Chicago under the same refusal.

Revision ID: 020_event_daily_zone
Revises: 019_device_waiting_keys
"""

import re
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from alembic import op
from app.core.config import settings
from app.core.time_zones import same_days

revision = "020_event_daily_zone"
down_revision = "019_device_waiting_keys"
branch_labels = None
depends_on = None

VIEW = "claude_event_daily"
# The zone migrations 010 and 013 build the view in.
FIRST_ZONE = "America/Chicago"
REFRESH_BACK = timedelta(days=29)
# A day older than this may be out of the first refresh's reach (see WHY).
REBUILDS_BACK = REFRESH_BACK - timedelta(days=2)
NUMBER = r"^-?[0-9]{1,12}(\.[0-9]{1,6})?$"


def _num(key: str) -> str:
    """The attribute as a number, or NULL when it does not read as one."""
    value = f"(attributes->>'{key}')"
    return f"CASE WHEN {value} ~ '{NUMBER}' THEN {value}::float8 END"


ITEM = """CASE name
    WHEN 'tool_result' THEN attributes->>'tool_name'
    WHEN 'tool_decision' THEN (attributes->>'decision') || ':' || coalesce(attributes->>'source', '')
    WHEN 'hook_execution_start' THEN attributes->>'hook_name'
    WHEN 'hook_execution_complete' THEN attributes->>'hook_name'
    WHEN 'subagent_completed' THEN attributes->>'agent_type'
    WHEN 'skill_activated' THEN attributes->>'skill.name'
    WHEN 'user_prompt' THEN attributes->>'command_name'
    WHEN 'compaction' THEN attributes->>'trigger'
    WHEN 'mcp_server_connection' THEN attributes->>'transport_type'
    WHEN 'api_request' THEN attributes->>'query_source'
END"""

FAILED = f"""(name IN ('tool_result', 'compaction') AND attributes->>'success' = 'false')
    OR (name = 'mcp_server_connection' AND attributes->>'status' = 'failed')
    OR (name = 'tool_decision' AND attributes->>'decision' = 'reject')
    OR (name = 'hook_execution_complete' AND coalesce({_num("num_non_blocking_error")}, 0) > 0)"""

DURATION = f"coalesce({_num('duration_ms')}, {_num('total_duration_ms')})"
TOKENS = f"""CASE name
    WHEN 'subagent_completed' THEN {_num("total_tokens")}
    WHEN 'compaction' THEN {_num("pre_tokens")} - {_num("post_tokens")}
END"""


def _request(expression: str) -> str:
    """An attribute kept for `api_request` rows only."""
    return f"CASE WHEN name = 'api_request' THEN {expression} END"


# A request's tags beyond host, repo and model: the history's user rule (user.email, else
# user.id), effort, skill and MCP server, each NULL when absent or empty.
REQUEST_TAGS = (
    (
        "user_name",
        "coalesce(nullif(attributes->>'user.email', ''), nullif(attributes->>'user.id', ''))",
    ),
    ("effort", "nullif(attributes->>'effort', '')"),
    ("skill", "nullif(attributes->>'skill.name', '')"),
    ("mcp", "nullif(attributes->>'mcp_server.name', '')"),
)


def _view(zone: str) -> str:
    columns = "".join(f"\n    {_request(sql)} AS {name}," for name, sql in REQUEST_TAGS)
    groups = ", ".join(str(n) for n in range(1, 7 + len(REQUEST_TAGS)))
    return f"""CREATE MATERIALIZED VIEW {VIEW}
WITH (timescaledb.continuous, timescaledb.materialized_only = false,
    timescaledb.create_group_indexes = false) AS
SELECT
    time_bucket(INTERVAL '1 day', time, '{zone}') AS day,
    name,
    host_name,
    repository,
    model,
    {ITEM} AS item,{columns}
    count(*) AS n,
    count(*) FILTER (WHERE {FAILED}) AS failures,
    sum({DURATION}) AS duration_ms_sum,
    max({DURATION}) AS duration_ms_max,
    count({DURATION}) AS duration_n,
    sum({_num("ttft_ms")}) AS ttft_ms_sum,
    max({_num("ttft_ms")}) AS ttft_ms_max,
    count({_num("ttft_ms")}) AS ttft_n,
    sum({TOKENS}) AS tokens_sum,
    sum({_num("num_hooks")}) AS hooks_run,
    sum({_num("num_blocking")}) AS blocked
FROM claude_event
GROUP BY {groups}
WITH NO DATA"""


def _built() -> tuple[str, str]:
    """The view's materialized table, and the zone its days are in now."""
    table, definition = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT format('%I.%I', materialization_hypertable_schema,"
                " materialization_hypertable_name), view_definition"
                " FROM timescaledb_information.continuous_aggregates WHERE view_name = :view"
            ),
            {"view": VIEW},
        )
        .one()
    )
    zone = re.search(r"time_bucket\([^)]*?'([A-Za-z0-9_+/-]+)'::text", str(definition))
    if zone is None:
        raise RuntimeError(f"{VIEW}'s time zone could not be read: nothing was changed")
    return str(table), zone.group(1)


def _refuse_if_days_would_be_lost(table: str, zone: str) -> None:
    """Refuse when a materialized day is older than the refresh reaches, or counts more events than
    the raw events of that day (in the zone it was built in) still hold: the drop would lose them. Raw chunks are dropped whole, at
    UTC boundaries inside a day, so each day is compared on its own."""
    bind = op.get_bind()
    rolled_up: dict[datetime, int] = dict(
        bind.execute(
            sa.text(f"SELECT day, sum(n) FROM {table} WHERE day < now() GROUP BY day")
        ).all()
    )
    if not rolled_up:
        return
    raw: dict[datetime, int] = dict(
        bind.execute(
            sa.text(
                "SELECT time_bucket(INTERVAL '1 day', time, :zone), count(*)"
                " FROM claude_event WHERE time >= :first AND time < :stop GROUP BY 1"
            ),
            {
                "zone": zone,
                "first": min(rolled_up),
                "stop": max(rolled_up) + timedelta(days=2),
            },
        ).all()
    )
    reach = datetime.now(UTC) - REBUILDS_BACK
    lost = sorted(
        day for day, n in rolled_up.items() if day < reach or n > raw.get(day, 0)
    )
    if lost:
        raise RuntimeError(
            f"{VIEW} holds {len(lost)} day(s), from {lost[0]}, that the raw events can no longer"
            " rebuild: another time zone would lose them, so nothing was changed. Run it with"
            f" DEFAULT_TIMEZONE={zone}, the zone its days are in, to keep them as they are"
        )


def _build_in(zone: str) -> None:
    table, now_in = _built()
    if same_days(now_in, zone):
        return
    _refuse_if_days_would_be_lost(table, now_in)
    op.execute(f"DROP MATERIALIZED VIEW {VIEW}")
    op.execute(_view(zone))
    op.execute(
        f"SELECT add_continuous_aggregate_policy('{VIEW}',"
        f" start_offset => INTERVAL '{REFRESH_BACK.days} days', end_offset => INTERVAL '1 hour',"
        " schedule_interval => INTERVAL '1 hour')"
    )


def upgrade() -> None:
    _build_in(settings.default_timezone)


def downgrade() -> None:
    _build_in(FIRST_ZONE)
