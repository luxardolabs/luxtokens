"""The events' daily rollup (claude_event_daily, migration 010) never errors on an attribute's
value: only a plain decimal of bounded size is summed, so no value, and no sum of them, can
overflow float8 and stall the refresh (a stalled refresh would leave a whole day unmaterialized,
then lost when its raw events are dropped). A refresh materializes by running the aggregate's
partial view over the range (the INSERT … SELECT * FROM _partial_view TimescaleDB runs); these
tests run that same SELECT on the test's rolled-back transaction, plus the real-time read of
today."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud import telemetry_crud
from app.schemas.telemetry_schema import EventRecord

PROBE = "adv_probe"
VIEW = "claude_event_daily"
FAR = datetime(2001, 3, 10, 18, tzinfo=UTC)


def _ev(at: datetime, key: str, name: str = PROBE, **attrs: object) -> EventRecord:
    return EventRecord(
        time=at,
        name=name,
        session_id="s",
        host_name="h",
        repository="r",
        model=None,
        body=None,
        attributes=dict(attrs),
        series_key=key,
    )


async def _materialize_2001_march(db: AsyncSession) -> int:
    """What refresh_continuous_aggregate runs for the range: the partial view's rows in it."""
    partial = (
        await db.execute(
            text(
                "SELECT partial_view_schema || '.' || partial_view_name"
                " FROM _timescaledb_catalog.continuous_agg WHERE user_view_name = :v"
            ),
            {"v": VIEW},
        )
    ).scalar_one()
    return len(
        (
            await db.execute(
                text(
                    f"SELECT * FROM {partial} WHERE day >= '2001-03-01' AND day < '2001-04-01'"
                )
            )
        ).all()
    )


async def test_control_a_sane_string_number_materializes(db: AsyncSession) -> None:
    await telemetry_crud.insert_events(
        db, [_ev(FAR, "ok", "tool_result", duration_ms="120")]
    )
    assert await _materialize_2001_march(db) == 1


async def test_an_overflowing_number_string_does_not_stall_the_refresh(
    db: AsyncSession,
) -> None:
    # "1e400" reads as a number but is out of float8's range.
    await telemetry_crud.insert_events(
        db, [_ev(FAR, "big", "tool_result", duration_ms="1e400")]
    )
    try:
        await _materialize_2001_march(db)
    except DBAPIError as e:
        pytest.fail(f"the refresh errors, so the policy stalls: {e.orig}")


async def test_an_underflowing_number_string_does_not_stall_the_refresh(
    db: AsyncSession,
) -> None:
    await telemetry_crud.insert_events(
        db, [_ev(FAR, "tiny", "api_request", ttft_ms="1e-400")]
    )
    try:
        await _materialize_2001_march(db)
    except DBAPIError as e:
        pytest.fail(f"the refresh errors, so the policy stalls: {e.orig}")


def _now() -> datetime:
    return datetime.now(UTC) - timedelta(minutes=5)


async def _realtime_n(db: AsyncSession, name: str) -> int | None:
    return (
        await db.execute(
            text(f"SELECT sum(n) FROM {VIEW} WHERE name = :n"), {"n": name}
        )
    ).scalar()


async def test_control_a_sane_value_today_reads_in_real_time(db: AsyncSession) -> None:
    await telemetry_crud.insert_events(
        db, [_ev(_now(), "c", "api_request", ttft_ms=700)]
    )
    assert await _realtime_n(db, "api_request") == 1


async def test_two_huge_finite_ttfts_today_do_not_break_the_rollup(
    db: AsyncSession,
) -> None:
    # Two finite doubles (an OTLP double_value passes the intake's isfinite check) whose sum
    # overflows float8: sum() raises "value out of range: overflow".
    await telemetry_crud.insert_events(
        db,
        [
            _ev(_now(), "a", "api_request", ttft_ms=1.7e308),
            _ev(_now() + timedelta(seconds=1), "b", "api_request", ttft_ms=1.7e308),
        ],
    )
    try:
        (n, ttft) = (
            await db.execute(
                text(f"SELECT n, ttft_ms_sum FROM {VIEW} WHERE name = 'api_request'")
            )
        ).one()
        assert n == 2
    except DBAPIError as e:
        pytest.fail(f"the rollup's read (and its refresh) errors: {e.orig}")


async def test_control_the_fall_back_day_is_one_chicago_day(db: AsyncSession) -> None:
    await telemetry_crud.insert_events(
        db,
        [
            _ev(datetime(2026, 11, 1, 5, 30, tzinfo=UTC), "d1"),  # 00:30 CDT Nov 1
            _ev(datetime(2026, 11, 2, 5, 30, tzinfo=UTC), "d2"),  # 23:30 CST Nov 1
        ],
    )
    rows = (
        await db.execute(
            text(
                f"SELECT (day AT TIME ZONE 'America/Chicago')::date, n FROM {VIEW}"
                " WHERE name = :n"
            ),
            {"n": PROBE},
        )
    ).all()
    assert [(str(d), n) for d, n in rows] == [("2026-11-01", 2)]
