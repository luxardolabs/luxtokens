"""Rows of the telemetry store, as a test writes them: a metric point or an event with its tags as
columns and its other attributes in `attributes`, inserted on the test's rolled-back transaction."""

import uuid
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.otlp_types import AttributeValue
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric

COST = "claude_code.cost.usage"
TOKENS = "claude_code.token.usage"
LINES = "claude_code.lines_of_code.count"
COMMITS = "claude_code.commit.count"
SESSIONS = "claude_code.session.count"


def metric(
    name: str,
    at: datetime,
    value: float,
    *,
    session: str | None = None,
    host: str | None = None,
    repo: str | None = None,
    model: str | None = None,
    kind: str | None = None,
    **attributes: AttributeValue,
) -> ClaudeMetric:
    """One delta point. Keyword attributes other than the columns' go to `attributes` (pass a
    dotted key with `**{"skill.name": ...}`)."""
    return ClaudeMetric(
        time=at,
        start_time=None,
        name=name,
        unit=None,
        value=value,
        session_id=session,
        host_name=host,
        repository=repo,
        model=model,
        type=kind,
        attributes=dict(attributes),
        series_key=uuid.uuid4().hex,
    )


def cost(at: datetime, usd: float, **tags: str | None) -> ClaudeMetric:
    """One spend point (see metric for its tags)."""
    return metric(COST, at, usd, **tags)


def event(
    name: str,
    at: datetime,
    attributes: dict[str, AttributeValue] | None = None,
    *,
    session: str | None = None,
    host: str | None = None,
    repo: str | None = None,
) -> ClaudeEvent:
    """One event, its attributes as given (types kept)."""
    return ClaudeEvent(
        time=at,
        name=name,
        session_id=session,
        host_name=host,
        repository=repo,
        model=None,
        body=None,
        attributes=dict(attributes or {}),
        series_key=uuid.uuid4().hex,
    )


async def insert(db: AsyncSession, *rows: ClaudeMetric | ClaudeEvent) -> None:
    """The rows, visible to every session of the test (its one transaction)."""
    db.add_all(rows)
    await db.flush()


async def job_ran(
    db: AsyncSession, *, next_start: str, last_success: str, succeeded: bool = True
) -> None:
    """The compression job's statistics on claude_metric, as the scheduler writes them. The server
    runs its jobs in its own time, so a test that reads them writes the row itself."""
    await db.execute(
        text(
            """
            INSERT INTO _timescaledb_internal.bgw_job_stat AS s
                (job_id, last_start, last_finish, next_start, last_successful_finish,
                 last_run_success, total_runs, total_duration, total_duration_failures,
                 total_successes, total_failures, total_crashes, consecutive_failures,
                 consecutive_crashes)
            SELECT job_id, now(), now(), CAST(CAST(:next AS text) AS timestamptz),
                   CAST(CAST(:success AS text) AS timestamptz), :ok, 1, interval '1 second',
                   interval '0', 1, 0, 0, 0, 0
            FROM timescaledb_information.jobs
            WHERE proc_name = 'policy_compression' AND hypertable_name = 'claude_metric'
            ON CONFLICT (job_id) DO UPDATE
            SET next_start = excluded.next_start, last_run_success = excluded.last_run_success,
                last_successful_finish = excluded.last_successful_finish
            """
        ),
        {"next": next_start, "success": last_success, "ok": succeeded},
    )
