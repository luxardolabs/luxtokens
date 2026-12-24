"""Migration 013 rebuilds claude_event_daily (drop, create, policy) only while the raw events still
hold every materialized event: each materialized day is compared with the raw events of that
Chicago day (raw chunks are dropped whole, at UTC boundaries inside a Chicago day), and when any
day counts more than they hold the drop would lose it, so the migration refuses and changes
nothing. Its view, built by `alembic upgrade head` in the test database, is tested in
test_breakdowns; its guard on the real database in test_adversarial_event_daily_rebuild*."""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "013_event_daily_request_tags.py"
)

Days = list[tuple[datetime, int]]


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_013", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Result:
    def __init__(self, value: object) -> None:
        self.value = value

    def scalar(self) -> object:
        return self.value

    def all(self) -> object:
        return self.value


class _Bind:
    """Answers the reads in order: the materialized table's name, its events per day, then the
    raw events per Chicago day."""

    def __init__(self, rolled_up: Days, raw: Days) -> None:
        self.answers: list[object] = [
            "_timescaledb_internal._materialized_hypertable_9",
            rolled_up,
            raw,
        ]
        self.params: list[object] = []

    def execute(self, _statement: object, params: object = None) -> _Result:
        self.params.append(params)
        return _Result(self.answers.pop(0))


class _Op:
    def __init__(self, bind: _Bind) -> None:
        self.bind = bind
        self.executed: list[str] = []

    def get_bind(self) -> _Bind:
        return self.bind

    def execute(self, sql: str) -> None:
        self.executed.append(sql)


# Chicago days (CST is UTC-6).
NOV_20 = datetime(2026, 11, 20, 6, tzinfo=UTC)
NOV_21 = datetime(2026, 11, 21, 6, tzinfo=UTC)
NOV_25 = datetime(2026, 11, 25, 6, tzinfo=UTC)


def _run(
    monkeypatch: pytest.MonkeyPatch,
    rolled_up: Days,
    raw: Days,
    direction: str = "upgrade",
) -> _Op:
    module = _migration()
    op = _Op(_Bind(rolled_up, raw))
    monkeypatch.setattr(module, "op", op)
    getattr(module, direction)()
    return op


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_a_rolled_up_day_whose_raw_events_are_gone_refuses_the_rebuild(
    monkeypatch: pytest.MonkeyPatch, direction: str
) -> None:
    with pytest.raises(RuntimeError, match="nothing was changed") as refused:
        _run(monkeypatch, [(NOV_20, 120), (NOV_21, 80)], [(NOV_21, 80)], direction)
    assert "1 day(s)" in str(refused.value)


def test_a_day_the_chunk_drop_cut_in_part_refuses_the_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Chicago's Nov 25 lost its hours before a chunk's 00:00Z start: the raw events keep 9 of 40.
    with pytest.raises(RuntimeError):
        _run(monkeypatch, [(NOV_25, 40)], [(NOV_25, 9)])


def test_another_day_s_events_cannot_hide_a_loss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Nov 21 holds more raw events than were rolled up (stored late); Nov 20 lost some.
    with pytest.raises(RuntimeError):
        _run(monkeypatch, [(NOV_20, 10), (NOV_21, 5)], [(NOV_20, 4), (NOV_21, 50)])


@pytest.mark.parametrize(
    ("rolled_up", "raw"),
    [
        ([], []),
        ([(NOV_20, 3)], [(NOV_20, 3)]),
        # A store that begins on a Chicago evening: every event it rolled up is still raw.
        ([(NOV_25, 3)], [(NOV_25, 3)]),
        # Events stored after the day was materialized only raise the raw count.
        ([(NOV_20, 3), (NOV_21, 2)], [(NOV_20, 3), (NOV_21, 7)]),
    ],
)
def test_the_rebuild_runs_while_the_raw_events_hold_every_rolled_up_event(
    monkeypatch: pytest.MonkeyPatch, rolled_up: Days, raw: Days
) -> None:
    op = _run(monkeypatch, rolled_up, raw)
    drop, create, policy = op.executed
    assert drop == "DROP MATERIALIZED VIEW claude_event_daily"
    assert "user_name" in create and "WITH NO DATA" in create
    assert "add_continuous_aggregate_policy" in policy


def test_the_raw_read_is_bounded_by_the_rolled_up_days(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    op = _run(monkeypatch, [(NOV_20, 1), (NOV_25, 1)], [(NOV_20, 1), (NOV_25, 1)])
    bounds = op.bind.params[2]
    assert isinstance(bounds, dict)
    assert bounds["first"] == NOV_20 and bounds["stop"] > NOV_25


def test_the_downgrade_rebuilds_without_the_request_tags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    op = _run(monkeypatch, [(NOV_20, 1)], [(NOV_20, 1)], "downgrade")
    create = op.executed[1]
    assert "user_name" not in create and "GROUP BY 1, 2, 3, 4, 5, 6\n" in create
