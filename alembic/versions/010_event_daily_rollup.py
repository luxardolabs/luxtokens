"""event daily rollup: claude_event_daily keeps each Chicago day's event figures; raw events go
after 30 days

WHY
---
Nothing reads a raw event older than about a day (the live views read the last hour, the last
15 minutes to 24 hours, or today), yet events were most of the store and grow about 200 MB a day.
What they say is worth keeping by the day: hook time and blocks per hook, tool calls and failures
per tool, time to first token per model, compactions, subagent runs, MCP connection failures,
skills and slash commands used. The owner ruled: roll them up per day, keep the raw events 30
days, then drop them.

claude_event_daily is a TimescaleDB continuous aggregate: one row per Chicago day, event name,
host, repo, model and item, where the item is the kind's own subject (a tool, a hook as
event:tool, an agent type, a skill, a slash command, a compaction's trigger, a permission
decision as decision:source, an MCP transport, a request's query source). Its measures:
  n               events
  failures        a failed tool or compaction, a failed MCP connection, a rejected tool, a hook
                  run with a non-blocking error
  duration_ms_*   sum, max and count of duration_ms (a hook's total_duration_ms)
  ttft_ms_*       sum, max and count of a request's time to first token
  tokens_sum      a subagent's total_tokens; the tokens a compaction freed (pre - post)
  hooks_run       hook scripts run (num_hooks); blocked: their blocks (num_blocking)
An attribute arrives as a JSON number or a number in a string: only a plain decimal of at most
12 digits before the point and 6 after is summed, so no value, and no day's sum of them, can
overflow float8 (anything else, "1e400" or "NaN" among them, is skipped). An error there would
stall every refresh while the bad row sat in the window, and leave its whole day unmaterialized
when the raw events go.

It is real-time (rows not yet materialized are read from the raw events) and refreshed every
hour over the whole Chicago days of the last 29, so an event stored late (a host whose clock was
behind) is rolled up before its raw row is dropped. Its first run materializes every day of the
last 29. A refresh cannot run inside the migration's transaction, so the days older than that
(the store's events start 2026-11-20) are materialized once by the release's step right after
the deploy, before any raw chunk is 30 days old (release-actions/LUXTOKENS-90.md):
  CALL refresh_continuous_aggregate('claude_event_daily', NULL, now() - INTERVAL '1 hour')
That one NULL start is safe only while nothing has been dropped. The InfluxDB
backfill copies events only into the whole days that window still covers
(influx_backfill_core_service.events_from): an event copied into an older day would never be
rolled up, only dropped. Raw events older than 30 days are dropped by a retention policy. The
refresh window never reaches a dropped region: a refresh over dropped raw rows erases the
rollup's rows for them, so never refresh claude_event_daily over anything older than 30 days
(never with a NULL start).

ROLLBACK
--------
Downgrade removes the retention policy and drops the rollup. Raw events already dropped are gone:
the rollup was their only record.

Revision ID: 010_event_daily_rollup
Revises: 009_telemetry_compression
"""

from alembic import op

revision = "010_event_daily_rollup"
down_revision = "009_telemetry_compression"
branch_labels = None
depends_on = None

VIEW = "claude_event_daily"
KEEP_RAW = "30 days"
REFRESH_BACK = "29 days"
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


def upgrade() -> None:
    op.execute(
        f"""CREATE MATERIALIZED VIEW {VIEW}
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT
    time_bucket(INTERVAL '1 day', time, 'America/Chicago') AS day,
    name,
    host_name,
    repository,
    model,
    {ITEM} AS item,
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
GROUP BY 1, 2, 3, 4, 5, 6
WITH NO DATA"""
    )
    op.execute(
        f"SELECT add_continuous_aggregate_policy('{VIEW}',"
        f" start_offset => INTERVAL '{REFRESH_BACK}', end_offset => INTERVAL '1 hour',"
        " schedule_interval => INTERVAL '1 hour')"
    )
    op.execute(
        f"SELECT add_retention_policy('claude_event', drop_after => INTERVAL '{KEEP_RAW}')"
    )


def downgrade() -> None:
    op.execute("SELECT remove_retention_policy('claude_event', if_exists => true)")
    op.execute(f"DROP MATERIALIZED VIEW IF EXISTS {VIEW}")
