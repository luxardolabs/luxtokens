"""event daily rollup with a request's user, effort, skill and MCP server, so Breakdowns counts
requests for every dimension it splits by (LUXTOKENS-132)

WHY
---
claude_event_daily (migration 010) keeps one row per Chicago day, event name, host, repo, model and
item (a request's query source), so the Breakdowns page could count requests only when every
dimension in play was host, repo, model or source. An `api_request` event also carries the user
(`user.email`, else `user.id`, the history's user tag), `effort`, `skill.name` and
`mcp_server.name`, the attributes the history's other dimensions read from the metrics. The owner
ruled (2026-12-10): rebuild the rollup with them.

A continuous aggregate's grouping cannot be altered, so the view is dropped and created again with
four more columns, `user_name`, `effort`, `skill` and `mcp`. They are set on `api_request` rows only
(NULL on every other event), so no other event's rows multiply. Every other column, the measures
and the refresh policy are migration 010's.

Created WITH NO DATA, the view is real-time and reads every day from the raw events until the
policy's first run materializes the last 29 days; from then on the days older than that are missing
until the release's step right after the deploy materializes them, which must run while the raw
events still cover them (they are kept 30 days):
  CALL refresh_continuous_aggregate('claude_event_daily', NULL, now() - INTERVAL '1 hour')
A materialized day whose raw events are already gone, whole or in part, would be lost by the drop.
Raw chunks are dropped whole, at their UTC boundaries inside a Chicago day, so the upgrade (and the
downgrade) compares each materialized day with the raw events of that day, and refuses, changing
nothing (the deploy migrates before the new code starts), when any day counts more.

ROLLBACK
--------
Downgrade rebuilds migration 010's view (the four columns gone) under the same refusal, and the same
release step materializes it again.

Revision ID: 013_event_daily_request_tags
Revises: 012_device_page_frames
"""

from datetime import datetime, timedelta

import sqlalchemy as sa

from alembic import op

revision = "013_event_daily_request_tags"
down_revision = "012_device_page_frames"
branch_labels = None
depends_on = None

VIEW = "claude_event_daily"
ZONE = "America/Chicago"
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


def _view(with_request_tags: bool) -> str:
    tags = REQUEST_TAGS if with_request_tags else ()
    columns = "".join(f"\n    {_request(sql)} AS {name}," for name, sql in tags)
    groups = ", ".join(str(n) for n in range(1, 7 + len(tags)))
    return f"""CREATE MATERIALIZED VIEW {VIEW}
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT
    time_bucket(INTERVAL '1 day', time, '{ZONE}') AS day,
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


def _refuse_if_raw_events_are_gone() -> None:
    """Refuse when a materialized day has lost raw events: it counts more events than the raw
    events of that Chicago day still hold. Raw chunks are dropped whole, at UTC boundaries inside a
    Chicago day, so a day can be lost whole or in part; each day is compared on its own, so no
    other day's events (one stored late, or a stray with an old timestamp) can hide the loss. A
    day not materialized yet is read from the raw events and loses nothing."""
    bind = op.get_bind()
    table = bind.execute(
        sa.text(
            "SELECT format('%I.%I', materialization_hypertable_schema,"
            " materialization_hypertable_name)"
            " FROM timescaledb_information.continuous_aggregates WHERE view_name = :view"
        ),
        {"view": VIEW},
    ).scalar()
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
                f"SELECT time_bucket(INTERVAL '1 day', time, '{ZONE}'), count(*)"
                " FROM claude_event WHERE time >= :first AND time < :stop GROUP BY 1"
            ),
            {
                "first": min(rolled_up),
                "stop": max(rolled_up) + timedelta(days=2),
            },
        ).all()
    )
    lost = sorted(day for day, n in rolled_up.items() if n > raw.get(day, 0))
    if lost:
        raise RuntimeError(
            f"{VIEW} counts more events than the raw events still hold on {len(lost)} day(s),"
            f" from {lost[0]}: rebuilding it would lose them, so nothing was changed"
        )


def _rebuild(with_request_tags: bool) -> None:
    _refuse_if_raw_events_are_gone()
    op.execute(f"DROP MATERIALIZED VIEW {VIEW}")
    op.execute(_view(with_request_tags))
    op.execute(
        f"SELECT add_continuous_aggregate_policy('{VIEW}',"
        f" start_offset => INTERVAL '{REFRESH_BACK}', end_offset => INTERVAL '1 hour',"
        " schedule_interval => INTERVAL '1 hour')"
    )


def upgrade() -> None:
    _rebuild(with_request_tags=True)


def downgrade() -> None:
    _rebuild(with_request_tags=False)
