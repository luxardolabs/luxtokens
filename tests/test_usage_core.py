"""The usage snapshot: sums, "(none)" rows, live-session merging, the ticker, and the stale path.

The usage figures are read from rows inserted in the test's database; the hosts' charts from a
fake InfluxDB."""

from datetime import UTC, datetime, timedelta

import pytest
from influxdb_client.client.exceptions import InfluxDBError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.otlp_types import AttributeValue
from app.models.enum_model import BreakdownDimension, HostBand
from app.services.core import usage_core_service as core
from tests.conftest import NOW, FakeReader
from tests.store_rows import COMMITS, LINES, TOKENS, cost, event, insert, metric

HOST10 = "host10.example.net"
HOST11 = "host11.example.net"
OPUS = "claude-opus-5-5"


def _t(minutes_ago: float) -> datetime:
    return NOW - timedelta(minutes=minutes_ago)


async def _seed(db: AsyncSession) -> None:
    """12.5 USD today: by repo luxpm 8.0 and (none) 4.5; by source main 10.0 and subagent 2.5;
    session s1 (seen 1 min ago) 1.0 untagged + 2.0 in luxpm, s2 (last seen 60 min ago) 9.0, and
    0.5 with no session, host or model. A point before the data floor and one at the read's
    instant are outside every window."""
    await insert(
        db,
        cost(_t(14), 1.0, session="s1", host=HOST10, model=OPUS, query_source="main"),
        cost(
            _t(1),
            2.0,
            session="s1",
            host=HOST10,
            repo="luxpm",
            model=OPUS,
            query_source="main",
        ),
        # 21:00, exactly the last hour's start: inside it.
        cost(
            _t(60),
            6.0,
            session="s2",
            host=HOST11,
            repo="luxpm",
            model=OPUS,
            query_source="main",
        ),
        # 20:38, exactly the data floor: inside today.
        cost(
            core.DATA_FLOOR,
            1.0,
            session="s2",
            host=HOST11,
            model=OPUS,
            query_source="main",
        ),
        cost(
            _t(70), 2.0, session="s2", host=HOST11, model=OPUS, query_source="subagent"
        ),
        cost(_t(13), 0.5, query_source="subagent"),
        cost(core.DATA_FLOOR - timedelta(seconds=1), 100.0, session="s1", host=HOST10),
        cost(NOW, 50.0, session="s1", host=HOST10),
        metric(TOKENS, _t(20), 4_000_000.0, kind="cacheRead", model=OPUS),
        metric(TOKENS, _t(10), 1_000_000.0, kind="cacheRead", model=OPUS),
        metric(TOKENS, _t(10), 1200.0, kind="output", model=OPUS),
        metric(LINES, _t(30), 300.0, kind="added", repo="luxpm"),
        metric(LINES, _t(20), 40.0, kind="added", repo="luxpm"),
        metric(LINES, _t(20), 25.0, kind="removed", repo="luxpm"),
        metric(COMMITS, _t(20), 2.0, repo="luxpm"),
        event(
            "api_request",
            _t(0.5),
            {
                "model": OPUS,
                "cost_usd": 0.06,
                "output_tokens": 555,
                "duration_ms": 6106,
                "input_tokens": 2,
                "cache_read_tokens": 140_000,
                "cache_creation_tokens": 3000,
            },
            host=HOST10,
        ),
        # Not an api_request: never in the ticker.
        event("user_prompt", _t(0.5), {"prompt_length": 12}, host=HOST10),
    )


async def test_the_snapshot_sums_and_labels_missing_tags_none(
    db: AsyncSession, hosts: FakeReader
) -> None:
    await _seed(db)
    snap, stale = await core.usage_core_service.snapshot(
        BreakdownDimension.REPO, now=NOW
    )
    assert stale is False
    assert snap.spend.today == snap.spend.week == snap.spend.month == 12.5
    assert snap.rate_hour == 9.5  # 21:00 to 22:00: 6.0 + 1.0 + 0.5 + 2.0
    assert [(b.label, b.usd) for b in snap.breakdown] == [
        ("luxpm", 8.0),
        ("(none)", 4.5),
    ]
    assert [(s.source, s.usd) for s in snap.share] == [
        ("main", 10.0),
        ("subagent", 2.5),
    ]
    # Every 5-minute window from the floor (20:38) to the read's instant (22:00), stamped with
    # its end: 20:40, 20:45, ... 21:55, then 22:00; the untagged series first.
    ends = [
        datetime(2026, 11, 20, 20, 40, tzinfo=UTC) + timedelta(minutes=5 * i)
        for i in range(16)
    ]
    ends.append(NOW)
    by_model: dict[str, dict[datetime, float | None]] = {}
    for p in snap.spark:
        by_model.setdefault(p.model, {})[p.at] = p.usd
    assert [p.model for p in snap.spark] == ["(none)"] * 17 + [OPUS] * 17
    assert [p.at for p in snap.spark] == ends + ends
    assert {t: v for t, v in by_model["(none)"].items() if v} == {_t(10): 0.5}
    assert {t: v for t, v in by_model[OPUS].items() if v} == {
        datetime(2026, 11, 20, 20, 40, tzinfo=UTC): 1.0,  # the point at the floor
        datetime(2026, 11, 20, 20, 55, tzinfo=UTC): 2.0,
        datetime(2026, 11, 20, 21, 5, tzinfo=UTC): 6.0,
        _t(10): 1.0,
        NOW: 2.0,
    }
    assert all(v == 0.0 for v in by_model[OPUS].values() if not v)  # empty windows: 0
    assert (
        snap.tokens.cache_read == 5_000_000
        and snap.tokens.output == 1200
        and snap.tokens.input == 0
    )
    assert (
        snap.activity.lines_added,
        snap.activity.lines_removed,
        snap.activity.commits,
        snap.activity.sessions,
    ) == (340, 25, 2, 0)  # removed lines are never counted as added


async def test_an_active_session_merges_its_tagged_and_untagged_points(
    db: AsyncSession, hosts: FakeReader
) -> None:
    await _seed(db)
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    assert len(snap.active) == 1  # s2 has no point inside the active window
    s1 = snap.active[0]
    assert (s1.session_id, s1.host, s1.repo, s1.usd) == ("s1", HOST10, "luxpm", 3.0)
    assert s1.last_seen == _t(1)


def _req(
    minutes_ago: float, sid: str, source: str, ctx: int, **extra: AttributeValue
) -> object:
    attrs: dict[str, AttributeValue] = {
        "query_source": source,
        "input_tokens": 2,
        "cache_read_tokens": ctx - 12,
        "cache_creation_tokens": 10,
        **extra,
    }
    return event("api_request", _t(minutes_ago), attrs, session=sid)


async def test_each_agent_shows_its_latest_context_size(
    db: AsyncSession, hosts: FakeReader
) -> None:
    await _seed(db)
    await insert(
        db,
        _req(10, "s1", "repl_main_thread", 100_000),
        _req(2, "s1", "repl_main_thread", 200_000, model=OPUS),  # latest
        _req(1, "s1", "agent:builtin:general-purpose", 50_000, agent_id="a1"),
        _req(3, "s1", "agent:builtin:general-purpose", 40_000, agent_id="a1"),
        # a subagent last seen before the active window: not shown
        _req(
            12,
            "s1",
            "agent:builtin:Explore",
            70_000,
            agent_id="a2",
            **{"agent.name": "Explore"},
        ),
        _req(0.5, "s1", "agent_summary", 999),  # not an agent
        _req(0.5, "s2", "repl_main_thread", 5),  # another session's
        # Before the context lookback (15 min): never read.
        _req(16, "s1", "repl_main_thread", 900_000),
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    s1 = snap.active[0]
    assert (s1.context_tokens, s1.model) == (200_000, OPUS)
    assert [(a.label, a.tokens) for a in s1.subagents] == [("general-purpose", 50_000)]


async def test_a_session_with_no_agent_request_has_no_context(
    db: AsyncSession, hosts: FakeReader
) -> None:
    await _seed(db)
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    assert snap.active[0].context_tokens is None
    assert snap.active[0].subagents == []


async def test_the_ticker_shows_the_last_hours_api_requests(
    db: AsyncSession, hosts: FakeReader
) -> None:
    await _seed(db)
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    assert [
        (r.model, r.usd, r.output_tokens, r.host, r.repo) for r in snap.requests
    ] == [(OPUS, 0.06, 555, HOST10, "(none)")]
    assert snap.requests[0].context_tokens == 2 + 140_000 + 3000


async def test_the_ticker_is_newest_first_and_at_most_requests_shown(
    db: AsyncSession, hosts: FakeReader
) -> None:
    await insert(
        db,
        *(
            event("api_request", _t(50) + timedelta(seconds=i), {"output_tokens": i})
            for i in range(core.REQUESTS_SHOWN + 5)
        ),
        # An hour and a second ago: outside the ticker's hour.
        event("api_request", _t(60) - timedelta(seconds=1), {"output_tokens": 999}),
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    shown = [r.output_tokens for r in snap.requests]
    assert shown == list(range(core.REQUESTS_SHOWN + 4, 4, -1))


async def test_the_breakdown_groups_by_the_chosen_tag(
    db: AsyncSession, hosts: FakeReader
) -> None:
    await _seed(db)
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.HOST, now=NOW)
    assert [(b.label, b.usd) for b in snap.breakdown] == [
        (HOST11, 9.0),
        (HOST10, 3.0),
        ("(none)", 0.5),
    ]


async def test_the_breakdown_reads_a_tag_kept_in_attributes(
    db: AsyncSession, hosts: FakeReader
) -> None:
    await insert(
        db,
        cost(_t(5), 1.5, **{"skill.name": "commit"}),
        cost(_t(4), 0.5, **{"skill.name": "commit"}),
        cost(
            _t(3), 2.0, **{"skill.name": ""}
        ),  # empty: (none), with the untagged point
        cost(_t(2), 0.25),
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.SKILL, now=NOW)
    assert [(b.label, b.usd) for b in snap.breakdown] == [
        ("(none)", 2.25),
        ("commit", 2.0),
    ]


async def test_every_usage_read_is_bounded_by_the_floor_and_the_read_instant(
    reader: FakeReader,
) -> None:
    await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    reads = [(q, p) for q, p in reader.received if isinstance(q, core.StoreRead)]
    day = [p for q, p in reads if q in (core.Q_CACHE, core.Q_TOOLS, core.Q_HOOKS)]
    base = [p for q, p in reads if q not in (core.Q_CACHE, core.Q_TOOLS, core.Q_HOOKS)]
    assert len(base) == 13  # 11, the last hour's spend and the breakdown
    assert all(p["start"] >= core.DATA_FLOOR and p["stop"] == NOW for p in base)
    assert day and all(core.DATA_FLOOR <= p["start"] < p["stop"] <= NOW for p in day)


async def test_host_queries_read_the_system_bucket_for_the_configured_hosts(
    reader: FakeReader,
) -> None:
    reader.answer(core.Q_TOTAL, [{"_value": 12.5}])
    await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    host = [f for f in reader.sent if f.startswith('from(bucket: "system")')]
    assert len(host) == 3  # cpu series, mem series, latest sizes
    hosts = " or ".join(
        f'r.host == "{name}.example.net"'
        for name in ("host10", "host11", "host30", "host20", "host21", "host22")
    )
    for f in host:
        # One filter, all equalities, the hosts among them: storage applies all of it, so only
        # these hosts' series are read (contains() is not pushed down; LUXTOKENS-19).
        assert f.count("|> filter(") == 1
        assert "contains(" not in f
        assert f") and ({hosts}))" in f
    # Host metrics are not Claude data: the 6 h series start before the test-data floor.
    series = [f for f in host if "aggregateWindow" in f]
    assert len(series) == 2
    assert all("range(start: 2026-11-20T16:00:00.000000Z)" in f for f in series)


async def test_host_metrics_keep_the_configured_order_and_a_silent_host(
    reader: FakeReader,
) -> None:
    reader.answer(core.Q_TOTAL, [{"_value": 12.5}])
    ll10_host = "host10.example.net"

    def cpu(field: str, minutes_ago: int, value: float | None) -> dict[str, object]:
        return {
            "host": ll10_host,
            "_measurement": "cpu",
            "_field": field,
            "_time": _t(minutes_ago),
            "_value": value,
        }

    reader.answer(
        core.Q_HOST_CPU,
        [
            cpu("usage_user", 5, 40.0),
            cpu("usage_user", 10, 20.0),
            cpu("usage_user", 15, None),
            cpu("usage_system", 5, 3.0),
            {**cpu("usage_user", 5, 99.0), "host": "elsewhere.example.net"},
        ],
    )
    reader.answer(
        core.Q_HOST_MEM,
        [
            {
                "host": ll10_host,
                "_measurement": "mem",
                "_field": "used_percent",
                "_time": _t(5),
                "_value": 30.0,
            }
        ],
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    assert [h.host for h in snap.hosts] == [
        f"{name}.example.net"
        for name in ("host10", "host11", "host30", "host20", "host21", "host22")
    ]
    host10, host11 = snap.hosts[:2]
    # Bands in stacking order, each in time order; the null mean dropped; a band the host did
    # not send (iowait) is left out.
    assert [(b.band, [p.value for p in b.points]) for b in host10.cpu] == [
        (HostBand.USER, [20.0, 40.0]),
        (HostBand.SYSTEM, [3.0]),
    ]
    # No total memory reported, so no cache band (it is a percent of the total).
    assert [(b.band, [p.value for p in b.points]) for b in host10.mem] == [
        (HostBand.USED, [30.0])
    ]
    assert host11.cpu == [] and host11.mem == [] and host11.swap == []
    assert (host11.cores, host11.mem_used_bytes, host11.mem_total_bytes) == (
        None,
        None,
        None,
    )


async def test_cache_is_cached_plus_buffered_over_the_latest_total_and_swap_is_read(
    reader: FakeReader,
) -> None:
    reader.answer(core.Q_TOTAL, [{"_value": 12.5}])
    host = "host10.example.net"

    def row(measurement: str, field: str, value: float) -> dict[str, object]:
        return {
            "host": host,
            "_measurement": measurement,
            "_field": field,
            "_time": _t(5),
            "_value": value,
        }

    reader.answer(
        core.Q_HOST_MEM,
        [
            row("mem", "used_percent", 30.0),
            row("mem", "cached", 40e9),
            row("mem", "buffered", 10e9),
            row("swap", "used_percent", 45.0),
        ],
    )
    reader.answer(core.Q_HOST_NOW, [row("mem", "total", 100e9)])
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    host10 = snap.hosts[0]
    assert [(b.band, [p.value for p in b.points]) for b in host10.mem] == [
        (HostBand.USED, [30.0]),
        (HostBand.CACHE, [50.0]),  # (40 + 10) GB of 100 GB
    ]
    assert [p.value for p in host10.swap] == [45.0]


async def test_the_host_queries_ask_for_each_band(reader: FakeReader) -> None:
    reader.answer(core.Q_TOTAL, [{"_value": 12.5}])
    await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    cpu = next(f for f in reader.sent if '"cpu"' in f and "aggregateWindow" in f)
    mem = next(f for f in reader.sent if '"swap"' in f and "aggregateWindow" in f)
    for field in ("usage_user", "usage_system", "usage_iowait"):
        assert f'r._field == "{field}"' in cpu
    assert "usage_idle" not in cpu
    for field in ("used_percent", "cached", "buffered"):
        assert f'r._field == "{field}"' in mem


async def test_host_sizes_come_from_the_latest_mem_and_system_points(
    reader: FakeReader,
) -> None:
    reader.answer(core.Q_TOTAL, [{"_value": 12.5}])
    host10 = "host10.example.net"
    reader.answer(
        core.Q_HOST_NOW,
        [
            {
                "_time": _t(1),
                "host": host10,
                "_measurement": "system",
                "_field": "n_cpus",
                "_value": 32,
            },
            {
                "_time": _t(1),
                "host": host10,
                "_measurement": "mem",
                "_field": "used",
                "_value": 41e9,
            },
            {
                "_time": _t(1),
                "host": host10,
                "_measurement": "mem",
                "_field": "total",
                "_value": 134e9,
            },
            {
                "_time": _t(1),
                "host": "elsewhere",
                "_measurement": "system",
                "_field": "n_cpus",
                "_value": 8,
            },
        ],
    )
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    first = snap.hosts[0]
    assert (first.cores, first.mem_used_bytes, first.mem_total_bytes) == (
        32,
        41_000_000_000,
        134_000_000_000,
    )
    sent = [f for f in reader.sent if 'r._field == "n_cpus"' in f]
    assert len(sent) == 1 and "|> last()" in sent[0]


@pytest.mark.parametrize(("minutes", "on"), [(1, True), (15, True), (16, False)])
async def test_a_host_quiet_for_over_15_minutes_is_not_reporting(
    reader: FakeReader, minutes: int, on: bool
) -> None:
    """Its sizes go with it; its chart keeps what it sent, the cache against its last total."""
    reader.answer(core.Q_TOTAL, [{"_value": 12.5}])

    def row(field: str, value: float) -> dict[str, object]:
        return {
            "host": "host10.example.net",
            "_measurement": "mem",
            "_field": field,
            "_time": _t(minutes),
            "_value": value,
        }

    reader.answer(core.Q_HOST_MEM, [row("used_percent", 30.0), row("cached", 50e9)])
    reader.answer(core.Q_HOST_NOW, [row("total", 100e9)])
    snap, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    host10, host11 = snap.hosts[:2]
    assert host10.reporting is on
    assert (host10.mem_total_bytes is not None) is on
    assert [(b.band, b.points[0].value) for b in host10.mem] == [
        (HostBand.USED, 30.0),
        (HostBand.CACHE, 50.0),
    ]
    assert host11.reporting is False  # it has sent nothing at all


async def test_an_influx_failure_shows_the_last_snapshot_as_stale(
    reader: FakeReader,
) -> None:
    reader.answer(core.Q_TOTAL, [{"_value": 12.5}])
    first, _ = await core.usage_core_service.snapshot(BreakdownDimension.REPO, now=NOW)
    reader.error = InfluxDBError(message="down")
    again, stale = await core.usage_core_service.snapshot(
        BreakdownDimension.REPO, now=NOW
    )
    assert stale is True
    assert again == first


async def test_an_influx_failure_with_nothing_earlier_is_unavailable(
    reader: FakeReader,
) -> None:
    reader.error = TimeoutError()
    with pytest.raises(core.UsageUnavailableError):
        await core.usage_core_service.snapshot(
            BreakdownDimension.MODEL, now=datetime.now(UTC)
        )
