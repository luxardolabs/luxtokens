"""Migration 013's refusal and its rebuild on the real test database.

TimescaleDB drops raw chunks whole at their UTC range (7-day chunks aligned to Thursday 00:00Z,
migration 001). A dropped chunk's last Chicago day runs 06:00Z Wednesday to 06:00Z Thursday, so
after the drop its first 18 hours are gone from the raw events while the rollup still holds them
materialized: the migration refuses whenever the first materialized day starts before the oldest
raw chunk, a day cut in part included. The rebuild runs in a transaction and keeps Insights'
figures."""

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.crud import telemetry_crud, usage_crud
from app.schemas.telemetry_schema import EventRecord

MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "013_event_daily_request_tags.py"
)
CHICAGO = "America/Chicago"


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_013_adv", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _event(name: str, at: datetime, key: str, **attrs: object) -> EventRecord:
    return EventRecord(
        time=at,
        name=name,
        session_id="s1",
        host_name="host10",
        repository="luxtokens",
        model="claude-opus-5-5",
        body=None,
        attributes=dict(attrs),
        series_key=key,
    )


class _Result:
    def __init__(self, value: object) -> None:
        self.value = value

    def scalar(self) -> object:
        return self.value

    def all(self) -> object:
        return self.value


class _Bind:
    """The materialized table's name, its events per day (materialized, so not readable from
    raw), then the raw events per Chicago day as the real database counts them."""

    def __init__(
        self, rolled_up: list[tuple[datetime, int]], raw: list[tuple[datetime, int]]
    ) -> None:
        self.answers: list[object] = ["materialized", rolled_up, raw]

    def execute(self, _statement: object, _params: object = None) -> _Result:
        return _Result(self.answers.pop(0))


async def _raw_days(db: AsyncSession) -> list[tuple[datetime, int]]:
    """The raw events per Chicago day, as the migration's guard counts them."""
    rows = await db.execute(
        text(
            f"SELECT time_bucket(INTERVAL '1 day', time, '{CHICAGO}'), count(*)"
            " FROM claude_event WHERE time >= '2026-01-01' GROUP BY 1"
        )
    )
    return [(day, n) for day, n in rows.all()]


class _Op:
    def __init__(self, bind: _Bind) -> None:
        self.bind = bind
        self.executed: list[str] = []

    def get_bind(self) -> _Bind:
        return self.bind

    def execute(self, sql: str) -> None:
        self.executed.append(sql)


async def _post_drop_state(db: AsyncSession) -> tuple[datetime, datetime]:
    """Raw events as they stand once the chunk before 2026-11-26 00:00Z is dropped: the first one
    is the next chunk's first instant. Returns that chunk's range start and the raw events' first
    Chicago day, both read from the database."""
    first_kept = datetime(2026, 11, 26, 0, 0, tzinfo=UTC)
    await telemetry_crud.insert_events(
        db, [_event("tool_result", first_kept, "kept-1", tool_name="Bash")]
    )
    range_start = (
        await db.execute(
            text(
                "SELECT range_start FROM timescaledb_information.chunks"
                " WHERE hypertable_name = 'claude_event'"
                " AND range_start <= :t AND range_end > :t"
            ),
            {"t": first_kept},
        )
    ).scalar_one()
    first_raw = (
        await db.execute(
            text(
                f"SELECT time_bucket(INTERVAL '1 day', min(time), '{CHICAGO}')"
                " FROM claude_event"
            )
        )
    ).scalar_one()
    return range_start, first_raw


# Chicago Nov 25 (06:00Z Nov 25 to 06:00Z Nov 26): the dropped chunk held 18 of its 24 hours.
CHICAGO_NOV_25 = datetime(2026, 11, 25, 6, tzinfo=UTC)
CHICAGO_NOV_24 = datetime(2026, 11, 24, 6, tzinfo=UTC)


async def test_a_rolled_up_day_half_dropped_with_its_chunk_refuses_the_rebuild(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    range_start, first_raw = await _post_drop_state(db)
    # The chunk boundary is UTC midnight, inside Chicago's Nov 25.
    assert range_start == datetime(2026, 11, 26, 0, 0, tzinfo=UTC)
    assert first_raw == CHICAGO_NOV_25
    module = _migration()
    # The rollup's Nov 25 counted 24 hours of events (one an hour); the raw events keep one.
    op = _Op(_Bind([(CHICAGO_NOV_25, 24)], await _raw_days(db)))
    monkeypatch.setattr(module, "op", op)
    # The rollup's Nov 25 was materialized from 06:00Z Nov 25 on; its raw events before 00:00Z
    # Nov 26 are gone. Dropping the view loses them: the migration must refuse.
    with pytest.raises(RuntimeError):
        module.upgrade()
    assert op.executed == []


async def test_a_whole_rolled_up_day_dropped_refuses(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _post_drop_state(db)
    module = _migration()
    op = _Op(_Bind([(CHICAGO_NOV_24, 30)], await _raw_days(db)))
    monkeypatch.setattr(module, "op", op)
    with pytest.raises(RuntimeError, match="nothing was changed"):
        module.upgrade()
    assert op.executed == []


def _run(session: Session, module: ModuleType, direction: str) -> None:
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    context = MigrationContext.configure(session.connection())
    module.op = Operations(context)
    getattr(module, direction)()


async def test_the_rebuild_runs_in_a_transaction_and_keeps_insights_figures(
    db: AsyncSession,
) -> None:
    at = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
    await telemetry_crud.insert_events(
        db,
        [
            _event("api_request", at, "a1", ttft_ms=100, **{"user.email": "a@x.io"}),
            _event("api_request", at, "a2", ttft_ms=300, **{"user.id": "u-2"}),
            _event("api_request", at, "a3", ttft_ms=200, effort="high"),
            _event("tool_result", at, "t1", tool_name="Bash", duration_ms=50),
        ],
    )
    start = datetime(2026, 12, 2, 6, tzinfo=UTC)
    stop = datetime(2026, 12, 3, 6, tzinfo=UTC)
    names = ("api_request", "tool_result")
    before = await usage_crud.event_day_sums(db, start, stop, names)
    module = _migration()
    await db.run_sync(lambda s: _run(s, module, "downgrade"))
    old_shape = await usage_crud.event_day_sums(db, start, stop, names)
    await db.run_sync(lambda s: _run(s, module, "upgrade"))
    after = await usage_crud.event_day_sums(db, start, stop, names)
    key = repr
    assert (
        sorted(before, key=key) == sorted(old_shape, key=key) == sorted(after, key=key)
    )
    counts = await usage_crud.request_day_counts(db, start, stop)
    assert sum(r["_value"] for r in counts) == 3.0
    jobs = (
        await db.execute(
            text(
                "SELECT j.hypertable_name, j.config::text FROM timescaledb_information.jobs j"
                " WHERE j.proc_name = 'policy_refresh_continuous_aggregate'"
            )
        )
    ).all()
    cagg = (
        await db.execute(
            text(
                "SELECT materialization_hypertable_name"
                " FROM timescaledb_information.continuous_aggregates"
                " WHERE view_name = 'claude_event_daily'"
            )
        )
    ).scalar_one()
    # One refresh policy, on the rebuilt view's materialized hypertable.
    assert [j[0] for j in jobs] == ["claude_event_daily"], jobs
    assert cagg.endswith(f"_{json.loads(jobs[0][1])['mat_hypertable_id']}"), (
        jobs,
        cagg,
    )
