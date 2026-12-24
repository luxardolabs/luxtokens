"""The events' daily rollup (migration 010): claude_event_daily, a continuous aggregate with one
row per Chicago day, event name, host, repo, model and item, holding the counts and sums that
outlive the raw events, which a policy drops after 30 days. The rollup is real-time, so a test
reads it over rows inserted on its own rolled-back transaction."""

from datetime import UTC, date, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import telemetry_crud
from app.schemas.telemetry_schema import EventRecord

# 2026-12-02 05:30Z is 23:30 on Dec 1 in Chicago; 06:30Z is 00:30 on Dec 2.
LATE_DEC_1 = datetime(2026, 12, 2, 5, 30, tzinfo=UTC)
EARLY_DEC_2 = datetime(2026, 12, 2, 6, 30, tzinfo=UTC)


def _event(
    name: str, at: datetime, key: str, model: str | None = None, **attrs: object
) -> EventRecord:
    return EventRecord(
        time=at,
        name=name,
        session_id="s1",
        host_name="host10",
        repository="luxtokens",
        model=model,
        body=None,
        attributes=dict(attrs),
        series_key=key,
    )


async def _rows(db: AsyncSession, name: str) -> list[dict]:
    result = await db.execute(
        text(
            "SELECT (day AT TIME ZONE 'America/Chicago')::date AS day, host_name, repository,"
            " model, item, n, failures, duration_ms_sum, duration_ms_max, duration_n,"
            " ttft_ms_sum, ttft_ms_max, ttft_n, tokens_sum, hooks_run, blocked"
            " FROM claude_event_daily WHERE name = :name ORDER BY day, item"
        ),
        {"name": name},
    )
    return [dict(r._mapping) for r in result]


async def test_tools_roll_up_per_chicago_day_and_tool(db: AsyncSession) -> None:
    await telemetry_crud.insert_events(
        db,
        [
            # A number, a number in a string, and garbage: only numbers are summed.
            _event(
                "tool_result",
                LATE_DEC_1,
                "t1",
                tool_name="Bash",
                success="true",
                duration_ms=80,
            ),
            _event(
                "tool_result",
                LATE_DEC_1,
                "t2",
                tool_name="Bash",
                success="false",
                duration_ms="120",
            ),
            _event(
                "tool_result",
                LATE_DEC_1,
                "t3",
                tool_name="Bash",
                success="true",
                duration_ms="abc",
            ),
            _event(
                "tool_result",
                LATE_DEC_1,
                "t4",
                tool_name="Edit",
                success="true",
                duration_ms=5,
            ),
            _event(
                "tool_result",
                EARLY_DEC_2,
                "t5",
                tool_name="Bash",
                success="true",
                duration_ms=40,
            ),
        ],
    )
    rows = await _rows(db, "tool_result")
    by_key = {(r["day"], r["item"]): r for r in rows}
    bash_1 = by_key[(date(2026, 12, 1), "Bash")]
    assert (bash_1["n"], bash_1["failures"]) == (3, 1)
    assert (
        bash_1["duration_ms_sum"],
        bash_1["duration_ms_max"],
        bash_1["duration_n"],
    ) == (200.0, 120.0, 2)
    assert by_key[(date(2026, 12, 1), "Edit")]["n"] == 1
    assert by_key[(date(2026, 12, 2), "Bash")]["n"] == 1
    assert (bash_1["host_name"], bash_1["repository"]) == ("host10", "luxtokens")


async def test_hooks_roll_up_per_hook_with_time_scripts_and_blocks(
    db: AsyncSession,
) -> None:
    await telemetry_crud.insert_events(
        db,
        [
            _event(
                "hook_execution_complete",
                LATE_DEC_1,
                "h1",
                hook_event="PreToolUse",
                hook_name="PreToolUse:Bash",
                total_duration_ms="1500",
                num_hooks="17",
                num_blocking="1",
                num_non_blocking_error="0",
            ),
            _event(
                "hook_execution_complete",
                LATE_DEC_1,
                "h2",
                hook_event="PreToolUse",
                hook_name="PreToolUse:Bash",
                total_duration_ms=500,
                num_hooks=17,
                num_blocking=0,
                num_non_blocking_error=2,
            ),
        ],
    )
    (row,) = await _rows(db, "hook_execution_complete")
    assert row["item"] == "PreToolUse:Bash"
    assert (row["n"], row["duration_ms_sum"], row["duration_ms_max"]) == (
        2,
        2000.0,
        1500.0,
    )
    assert (row["hooks_run"], row["blocked"], row["failures"]) == (34.0, 1.0, 1)


async def test_requests_keep_time_to_first_token_per_model(db: AsyncSession) -> None:
    await telemetry_crud.insert_events(
        db,
        [
            _event(
                "api_request",
                LATE_DEC_1,
                "r1",
                model="claude-opus-5-5",
                ttft_ms=700,
                duration_ms=4000,
                query_source="repl_main_thread",
            ),
            _event(
                "api_request",
                LATE_DEC_1,
                "r2",
                model="claude-opus-5-5",
                ttft_ms="900",
                duration_ms="5000",
                query_source="repl_main_thread",
            ),
            _event(
                "api_request",
                LATE_DEC_1,
                "r3",
                model="claude-haiku-5-5",
                ttft_ms=600,
                query_source="repl_main_thread",
            ),
        ],
    )
    rows = {r["model"]: r for r in await _rows(db, "api_request")}
    opus = rows["claude-opus-5-5"]
    assert (opus["n"], opus["ttft_ms_sum"], opus["ttft_ms_max"], opus["ttft_n"]) == (
        2,
        1600.0,
        900.0,
        2,
    )
    assert opus["duration_ms_sum"] == 9000.0
    assert rows["claude-haiku-5-5"]["ttft_n"] == 1


async def test_other_kinds_name_their_item_failure_and_tokens(db: AsyncSession) -> None:
    await telemetry_crud.insert_events(
        db,
        [
            _event(
                "subagent_completed",
                LATE_DEC_1,
                "a1",
                agent_type="general-purpose",
                total_tokens=180000,
                duration_ms=60000,
            ),
            _event(
                "compaction",
                LATE_DEC_1,
                "c1",
                trigger="auto",
                pre_tokens=374000,
                post_tokens=44000,
                success="true",
            ),
            _event(
                "mcp_server_connection",
                LATE_DEC_1,
                "m1",
                transport_type="stdio",
                status="failed",
            ),
            _event(
                "mcp_server_connection",
                LATE_DEC_1,
                "m2",
                transport_type="stdio",
                status="connected",
            ),
            _event("tool_decision", LATE_DEC_1, "d1", decision="reject", source="hook"),
            _event("skill_activated", LATE_DEC_1, "k1", **{"skill.name": "wrap-up"}),
            _event("user_prompt", LATE_DEC_1, "u1", command_name="fleet-start"),
        ],
    )
    (agent,) = await _rows(db, "subagent_completed")
    assert (agent["item"], agent["tokens_sum"], agent["duration_ms_sum"]) == (
        "general-purpose",
        180000.0,
        60000.0,
    )
    (compaction,) = await _rows(db, "compaction")
    assert (compaction["item"], compaction["tokens_sum"]) == ("auto", 330000.0)
    (mcp,) = await _rows(db, "mcp_server_connection")
    assert (mcp["item"], mcp["n"], mcp["failures"]) == ("stdio", 2, 1)
    (decision,) = await _rows(db, "tool_decision")
    assert (decision["item"], decision["failures"]) == ("reject:hook", 1)
    assert (await _rows(db, "skill_activated"))[0]["item"] == "wrap-up"
    assert (await _rows(db, "user_prompt"))[0]["item"] == "fleet-start"


async def test_raw_events_go_after_30_days_and_the_rollup_refresh_never_reaches_them(
    db: AsyncSession,
) -> None:
    (realtime,) = (
        await db.execute(
            text(
                "SELECT materialized_only FROM timescaledb_information.continuous_aggregates"
                " WHERE view_name = 'claude_event_daily'"
            )
        )
    ).one()
    assert realtime is False
    jobs = {
        (r.proc_name, r.hypertable_name): r.config
        for r in await db.execute(
            text(
                "SELECT proc_name, hypertable_name, config FROM timescaledb_information.jobs"
                " WHERE proc_name IN ('policy_retention', 'policy_refresh_continuous_aggregate')"
            )
        )
    }
    retention = jobs[("policy_retention", "claude_event")]
    assert retention["drop_after"] == "30 days"
    refresh = [
        c for (p, _), c in jobs.items() if p == "policy_refresh_continuous_aggregate"
    ]
    assert len(refresh) == 1
    # The refresh window (29 days back) rolls up a late event before its raw row goes, and never
    # reaches a dropped region (30 days back): a refresh over dropped raw rows would erase the
    # rollup's rows for them.
    assert refresh[0]["start_offset"] == "29 days"
    assert refresh[0]["end_offset"] == "01:00:00"
    # Nothing else is dropped: the metrics and the rollup keep every row.
    assert ("policy_retention", "claude_metric") not in jobs
    assert not [h for (p, h) in jobs if p == "policy_retention" and h != "claude_event"]
