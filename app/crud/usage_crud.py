"""The usage reads of the telemetry hypertables: sums, maxima and events over a time range.

Each read answers rows of one shape, a dict per group: the summed `_value`, the instant `_time`,
and each tag the read groups by under its OTel name (`host.name`, `vcs.repository.name`,
`session.id`, `model`, `type`, `query_source`, …). A tag the row does not carry (NULL, or
empty) is None, its own group: the page shows it as "(none)", and no row is dropped for it.

Metric values are per-window DELTAS, so every figure is a SUM over its range, never the last
value. Every read is bounded by its range on both sides: `start <= time < stop`.

Event attributes keep their JSON types. A number read from them is a JSON number, or a string
that spells one; anything else (a word, a bool, an object) is absent, and the read uses its
default for it.
"""

# file-size: one domain, the usage reads of the telemetry store; every cluster (sums, latest, timings, the rollup's days, a crowded day's names) is a read of the same two hypertables and their rollup for the usage pages, with no entity, lifecycle or actor of its own — 1589

import math
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import NamedTuple

from sqlalchemy import (
    ColumnElement,
    DateTime,
    Double,
    Numeric,
    SQLColumnExpression,
    String,
    Text,
    and_,
    case,
    cast,
    column,
    false,
    func,
    literal,
    or_,
    select,
    table,
    true,
    union_all,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, array, distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import LateralFromClause

from app.core.otlp_types import AttributeValue
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric
from app.schemas.usage_schema import NONE_LABEL

Row = dict[str, object]

COST = "claude_code.cost.usage"
TOKENS = "claude_code.token.usage"
LINES = "claude_code.lines_of_code.count"
COMMITS = "claude_code.commit.count"
SESSIONS = "claude_code.session.count"

API_REQUEST = "api_request"
TOOL_DECISION = "tool_decision"
TOOL_RESULT = "tool_result"
HOOK_DONE = "hook_execution_complete"

CACHE_RESULT = "cache"
LATENCY_RESULT = "latency"
LONG_TIER = "long"
SHORT_TIER = "short"

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

type _Attributes = ColumnElement[dict[str, AttributeValue]]

# The tags the store keeps as columns, by their OTel names; any other tag is a key of
# `attributes`.
_METRIC_COLUMNS: dict[str, ColumnElement[str | None]] = {
    "vcs.repository.name": ClaudeMetric.repository.expression,
    "host.name": ClaudeMetric.host_name.expression,
    "model": ClaudeMetric.model.expression,
    "type": ClaudeMetric.type.expression,
    "session.id": ClaudeMetric.session_id.expression,
}

# A string that spells a number: digits with an optional point and a short exponent, so the cast
# to numeric always succeeds.
_NUMBER_TEXT = r"^[-+]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][-+]?[0-9]{1,3})?$"
_NUMBER_TEXT_MAX = 64


def spelled_number(text: str) -> float | str:
    """The number `text` spells, as the reads take one from an event's attribute; `text` itself
    when it spells none."""
    if len(text) <= _NUMBER_TEXT_MAX and re.fullmatch(_NUMBER_TEXT, text, re.ASCII):
        return float(text)
    return text


class TagIs(NamedTuple):
    """A filter on one tag: the tag is one of `values`, or, with `missing`, absent or empty (the
    page shows such a row as "(none)"). `everything` matches every row: a dimension the viewer
    did not filter. No values and not `missing` match nothing."""

    tag: str
    values: tuple[str, ...] = ()
    missing: bool = False
    everything: bool = False


# A row's user: its `user.email`, else its `user.id` (Claude Code sends both on every point).
USER_TAG = "user"


def _user() -> ColumnElement[str | None]:
    attributes = ClaudeMetric.attributes.expression
    return func.coalesce(
        func.nullif(_text(attributes, "user.email"), ""),
        func.nullif(_text(attributes, "user.id"), ""),
    )


def metric_tag(tag: str) -> ColumnElement[str | None]:
    """A metric row's tag by its OTel name (or USER_TAG), None when absent or empty."""
    if tag == USER_TAG:
        return _user()
    column = _METRIC_COLUMNS.get(tag)
    value = (
        column if column is not None else _text(ClaudeMetric.attributes.expression, tag)
    )
    return func.nullif(value, "", type_=String)


def _text(attributes: _Attributes, key: str) -> ColumnElement[str]:
    """One attribute as text (a JSON number or bool as its JSON spelling), None when absent."""
    return attributes.op("->>", return_type=String)(literal(key, Text))


def _number(attributes: _Attributes, key: str) -> ColumnElement[Decimal | None]:
    """One event attribute as a number; None when absent or not a number (see the module doc)."""
    kind = func.jsonb_typeof(
        attributes.op("->", return_type=String)(literal(key, Text)), type_=String
    )
    text = _text(attributes, key)
    return case(
        (kind == "number", cast(text, Numeric)),
        (
            and_(
                kind == "string",
                func.length(text) <= _NUMBER_TEXT_MAX,
                text.regexp_match(_NUMBER_TEXT),
            ),
            cast(text, Numeric),
        ),
        else_=None,
    )


# A stored point past this is no figure: its sum is unknown (NaN, which the pages show as a dash).
# The intake refuses one; without the bound, two of them overflow the sum, which fails the read.
VALUE_MAX = 1e15


def _sum(value: ColumnElement[float]) -> ColumnElement[float]:
    """The sum of points' values, which cannot overflow; NaN when one is past VALUE_MAX."""
    return func.sum(
        case(
            (func.abs(value) > literal(VALUE_MAX, Double), literal(math.nan, Double)),
            else_=value,
        ),
        type_=Double,
    )


def _float(value: object) -> object:
    """A numeric sum as the float a page reads (NULL stays None)."""
    return float(value) if isinstance(value, Decimal) else value


def _int(value: object) -> object:
    """A sum of whole numbers as an int (NULL stays None)."""
    return int(value) if isinstance(value, Decimal) else value


async def metric_total(
    db: AsyncSession, name: str, start: datetime, stop: datetime
) -> list[Row]:
    """The sum of every point of metric `name` in the range: one row, or none when there is no
    point."""
    stmt = select(_sum(ClaudeMetric.value.expression), func.count()).where(
        ClaudeMetric.name == name, ClaudeMetric.time >= start, ClaudeMetric.time < stop
    )
    total, points = (await db.execute(stmt)).one()
    return [{"_value": total}] if points else []


async def metric_sums(
    db: AsyncSession,
    names: Sequence[str],
    tags: Sequence[str],
    start: datetime,
    stop: datetime,
    *,
    by_name: bool = False,
) -> list[Row]:
    """The sum per combination of `tags` (and per metric, as `_measurement`, with `by_name`) of
    the points of `names` in the range."""
    inner = (
        select(
            ClaudeMetric.name.label("name"),
            ClaudeMetric.value.label("value"),
            *(metric_tag(t).label(f"t{i}") for i, t in enumerate(tags)),
        )
        .where(
            ClaudeMetric.name.in_(names),
            ClaudeMetric.time >= start,
            ClaudeMetric.time < stop,
        )
        .subquery()
    )
    keys = [inner.c[f"t{i}"] for i in range(len(tags))]
    if by_name:
        keys.insert(0, inner.c.name)
    stmt = select(*keys, _sum(inner.c.value)).group_by(*keys).order_by(*keys)
    out: list[Row] = []
    for found in (await db.execute(stmt)).all():
        values = list(found)
        row: Row = {}
        if by_name:
            row["_measurement"] = values.pop(0)
        row.update(zip(tags, values[:-1], strict=True))
        row["_value"] = values[-1]
        out.append(row)
    return out


def window_ends(start: datetime, stop: datetime, every: timedelta) -> list[datetime]:
    """The ends of the windows that cut [start, stop) at multiples of `every` from the epoch:
    each boundary inside the range, then `stop` itself (the last window ends there)."""
    if start >= stop:
        return []
    steps = (start - _EPOCH) // every + 1
    ends = []
    end = _EPOCH + every * steps
    while end < stop:
        ends.append(end)
        end += every
    ends.append(stop)
    return ends


# The values a read did not keep apart, summed as one series. No stored tag equals it: PostgreSQL
# text holds no NUL.
MERGED = "\x00other"


async def metric_windows(
    db: AsyncSession,
    name: str,
    tag: str,
    start: datetime,
    stop: datetime,
    every: timedelta,
    *,
    keep: int,
) -> list[Row]:
    """Per value of `tag` seen in the range, the sum of each window (see window_ends), stamped
    with the window's end; a window without a point is present with `_value` None. The `keep`
    values with the largest sums over the range are series of their own, the rest one, MERGED."""
    bin_start = func.date_bin(
        every, ClaudeMetric.time, _EPOCH, type_=DateTime(timezone=True)
    )
    end = func.least(bin_start + every, stop, type_=DateTime(timezone=True)).label(
        "end"
    )
    inner = (
        select(metric_tag(tag).label("tag"), end, ClaudeMetric.value.label("value"))
        .where(
            ClaudeMetric.name == name,
            ClaudeMetric.time >= start,
            ClaudeMetric.time < stop,
        )
        .subquery()
    )
    totals = (
        select(
            inner.c.tag,
            func.row_number()
            .over(order_by=(_sum(inner.c.value).desc(), inner.c.tag))
            .label("place"),
        )
        .group_by(inner.c.tag)
        .subquery()
    )
    rest = (totals.c.place > keep).label("rest")
    shown = case((totals.c.place <= keep, inner.c.tag)).label("shown")
    stmt = (
        select(rest, shown, inner.c.end, _sum(inner.c.value))
        # A missing tag is NULL and never "" (metric_tag), so the two sides meet as text, which
        # the planner can hash; IS NOT DISTINCT FROM would compare every row with every value.
        .join(
            totals,
            func.coalesce(inner.c.tag, "") == func.coalesce(totals.c.tag, ""),
        )
        .group_by(rest, shown, inner.c.end)
    )
    sums: dict[str | None, dict[datetime, object]] = {}
    for merged, value, at, total in (await db.execute(stmt)).all():
        sums.setdefault(MERGED if merged else value, {})[at] = total
    ends = window_ends(start, stop, every)
    # The untagged series first, then by value.
    order = sorted(sums, key=lambda v: (v is not None, v or ""))
    return [
        {"_time": at, tag: value, "_value": sums[value].get(at)}
        for value in order
        for at in ends
    ]


async def first_metric(db: AsyncSession, start: datetime, stop: datetime) -> list[Row]:
    """The time of the oldest metric row in the range; no row when it holds none."""
    stmt = (
        select(ClaudeMetric.time)
        .where(ClaudeMetric.time >= start, ClaudeMetric.time < stop)
        .order_by(ClaudeMetric.time)
        .limit(1)
    )
    return [{"_time": at} for at in (await db.execute(stmt)).scalars()]


async def last_seen(
    db: AsyncSession, name: str, tag: str, start: datetime, stop: datetime
) -> list[Row]:
    """Per value of `tag`, the time of its newest point of metric `name` in the range."""
    inner = (
        select(metric_tag(tag).label("tag"), ClaudeMetric.time.label("time"))
        .where(
            ClaudeMetric.name == name,
            ClaudeMetric.time >= start,
            ClaudeMetric.time < stop,
        )
        .subquery()
    )
    stmt = select(inner.c.tag, func.max(inner.c.time)).group_by(inner.c.tag)
    return [{tag: value, "_time": at} for value, at in (await db.execute(stmt)).all()]


async def session_costs(
    db: AsyncSession, since: datetime, start: datetime, stop: datetime
) -> list[Row]:
    """What each session with a cost point in [since, stop) spent in the range, per host and
    repo it sent from (`_value`), and when it first (`first`) and last (`_time`) sent from
    there."""
    active = select(ClaudeMetric.session_id).where(
        ClaudeMetric.name == COST,
        ClaudeMetric.time >= since,
        ClaudeMetric.time < stop,
        ClaudeMetric.session_id != "",
    )
    session, host = metric_tag("session.id"), metric_tag("host.name")
    repo = metric_tag("vcs.repository.name")
    stmt = (
        select(
            session,
            host,
            repo,
            _sum(ClaudeMetric.value.expression),
            func.min(ClaudeMetric.time),
            func.max(ClaudeMetric.time),
        )
        .where(
            ClaudeMetric.name == COST,
            ClaudeMetric.time >= start,
            ClaudeMetric.time < stop,
            ClaudeMetric.session_id.in_(active),
        )
        .group_by(session, host, repo)
        .order_by(session, host, repo)
    )
    return [
        {
            "session.id": sid,
            "host.name": sent_from,
            "vcs.repository.name": in_repo,
            "_value": usd,
            "first": first,
            "_time": last,
        }
        for sid, sent_from, in_repo, usd, first, last in (await db.execute(stmt)).all()
    ]


def _event_tag(column: SQLColumnExpression[str | None]) -> ColumnElement[str | None]:
    return func.nullif(column, "", type_=String)


# What the live views read of a request. A value of more than _REQUEST_VALUE_MAX characters of
# JSON is no name and no number, and reads as "".
_REQUEST_KEYS = (
    "query_source",
    "agent_id",
    "agent.name",
    "model",
    "input_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "cost_usd",
    "output_tokens",
    "duration_ms",
)
_REQUEST_VALUE_MAX = 1024


def _request_record(attributes: _Attributes) -> LateralFromClause:
    """The _REQUEST_KEYS of `attributes`, a column each, read in one pass over an object that may
    be megabytes long."""
    return (
        func.jsonb_to_record(attributes)
        .table_valued(*(column(key, JSONB) for key in _REQUEST_KEYS))
        .render_derived(with_types=True)
        .lateral()
    )


def _record_text(record: LateralFromClause, key: str) -> ColumnElement[str]:
    """One of the record's values as text, None when absent."""
    return record.c[key].op("#>>", return_type=String)(literal([], ARRAY(Text)))


def _request_json(record: LateralFromClause) -> ColumnElement[str]:
    """An object of the _REQUEST_KEYS sent, as JSON text, each value of the type it was sent
    as."""
    pairs: list[ColumnElement[object]] = []
    for key in _REQUEST_KEYS:
        value = record.c[key]
        too_long = func.length(cast(value, Text)) > _REQUEST_VALUE_MAX
        pairs += [
            literal(key, Text),
            case((too_long, func.to_jsonb(literal("", Text))), else_=value),
        ]
    return cast(func.jsonb_strip_nulls(func.jsonb_build_object(*pairs)), Text)


async def latest_events(
    db: AsyncSession, name: str, start: datetime, stop: datetime, limit: int
) -> list[Row]:
    """The newest `limit` events named `name` in the range, newest first: each one's time, host,
    repo and _REQUEST_KEYS (`_value`, as JSON text)."""
    newest = (
        select(
            ClaudeEvent.time,
            ClaudeEvent.id,
            ClaudeEvent.attributes,
            _event_tag(ClaudeEvent.host_name).label("host"),
            _event_tag(ClaudeEvent.repository).label("repo"),
        )
        .where(
            ClaudeEvent.name == name, ClaudeEvent.time >= start, ClaudeEvent.time < stop
        )
        .order_by(ClaudeEvent.time.desc(), ClaudeEvent.id.desc())
        .limit(limit)
        .subquery()
    )
    record = _request_record(newest.c.attributes)
    stmt = (
        select(newest.c.time, _request_json(record), newest.c.host, newest.c.repo)
        .join_from(newest, record, true())
        .order_by(newest.c.time.desc(), newest.c.id.desc())
    )
    return [
        {"_time": at, "_value": attrs, "host.name": host, "vcs.repository.name": repo}
        for at, attrs, host, repo in (await db.execute(stmt)).all()
    ]


async def agents_latest(
    db: AsyncSession, start: datetime, stop: datetime, limit: int
) -> list[Row]:
    """Each agent's latest api_request in the range (a session's main agent, or a subagent by its
    source and agent_id), `limit` of them: every main agent before any subagent, then the newest
    first. Each one's time, session and _REQUEST_KEYS (`_value`, as JSON text). A request no
    agent made is left out."""
    record = _request_record(ClaudeEvent.attributes.expression)
    source, agent = (
        _record_text(record, "query_source"),
        _record_text(record, "agent_id"),
    )
    latest = (
        select(
            ClaudeEvent.time.label("time"),
            _request_json(record).label("value"),
            ClaudeEvent.session_id.label("session"),
            (source == MAIN_THREAD).label("main"),
        )
        .join_from(ClaudeEvent, record, true())
        .ext(distinct_on(ClaudeEvent.session_id, source, agent))
        .where(
            ClaudeEvent.name == API_REQUEST,
            ClaudeEvent.time >= start,
            ClaudeEvent.time < stop,
            ClaudeEvent.session_id != "",
            or_(source == MAIN_THREAD, source.like(SUBAGENT_SOURCE)),
        )
        .order_by(
            ClaudeEvent.session_id,
            source,
            agent,
            ClaudeEvent.time.desc(),
            ClaudeEvent.id,
        )
        .subquery()
    )
    stmt = (
        select(latest.c.time, latest.c.value, latest.c.session)
        .order_by(latest.c.main.desc(), latest.c.time.desc())
        .limit(limit)
    )
    return [
        {"_time": at, "_value": value, "session.id": sid}
        for at, value, sid in (await db.execute(stmt)).all()
    ]


def _upto(top: float) -> ColumnElement[Decimal]:
    """`top` as a numeric literal: a JSON number past float8's range compares without error."""
    return literal(Decimal(repr(top)), Numeric)


def _between(value: ColumnElement[Decimal], top: float) -> ColumnElement[bool]:
    return and_(value >= 0, value <= _upto(top))


def _within(
    value: ColumnElement[Decimal | None], top: float
) -> ColumnElement[Decimal | None]:
    """`value` when it is in [0, top], else None."""
    return case((and_(value >= 0, value <= _upto(top)), value))


async def request_tokens(
    db: AsyncSession,
    start: datetime,
    stop: datetime,
    *,
    long_prompt: int,
    max_count: float,
    max_ms: float,
) -> list[Row]:
    """The api_request events of the range, two ways (`result` tells them apart):

    - "cache": per model and prompt-size tier, the token split summed (a request's prompt is
      input + cache read + both cache writes; over `long_prompt` it is "long"). A request with a
      count outside [0, max_count] is left out; counts are whole (the fraction dropped).
    - "latency": each request's model, time to first token and duration (-1: not reported),
      for every request whose times are at most `max_ms`.
    """
    attrs = ClaudeEvent.attributes.expression
    inner = (
        select(
            func.coalesce(_text(attrs, "model"), "").label("model"),
            *(
                func.coalesce(_number(attrs, key), 0).label(label)
                for label, key in (
                    ("input", "input_tokens"),
                    ("read", "cache_read_tokens"),
                    ("w1", "cache_creation_1h_tokens"),
                )
            ),
            # A request that names no 5-minute writes: what its total holds past the 1-hour ones,
            # the shorter and cheaper kind.
            func.coalesce(
                _number(attrs, "cache_creation_5m_tokens"),
                func.greatest(
                    _number(attrs, "cache_creation_tokens")
                    - func.coalesce(_number(attrs, "cache_creation_1h_tokens"), 0),
                    0,
                ),
                0,
            ).label("w5"),
            func.coalesce(_number(attrs, "ttft_ms"), -1).label("ttft"),
            func.coalesce(_number(attrs, "duration_ms"), -1).label("took"),
        )
        .where(
            ClaudeEvent.name == API_REQUEST,
            ClaudeEvent.time >= start,
            ClaudeEvent.time < stop,
        )
        .subquery()
    )
    whole = [func.trunc(inner.c[f]) for f in ("input", "read", "w5", "w1")]
    tier = case(
        (whole[0] + whole[1] + whole[2] + whole[3] > long_prompt, LONG_TIER),
        else_=SHORT_TIER,
    ).label("tier")
    counted = (
        select(inner.c.model, tier, *(w.label(f"n{i}") for i, w in enumerate(whole)))
        .where(
            *(_between(inner.c[f], max_count) for f in ("input", "read", "w5", "w1"))
        )
        .subquery()
    )
    cache_stmt = (
        select(
            counted.c.model,
            counted.c.tier,
            *(func.sum(counted.c[f"n{i}"]) for i in range(4)),
        )
        .group_by(counted.c.model, counted.c.tier)
        .order_by(counted.c.model, counted.c.tier)
    )
    out: list[Row] = [
        {
            "result": CACHE_RESULT,
            "model": model,
            "tier": tier_name,
            "input": _int(n_input),
            "read": _int(n_read),
            "w5": _int(n_w5),
            "w1": _int(n_w1),
        }
        for model, tier_name, n_input, n_read, n_w5, n_w1 in (
            await db.execute(cache_stmt)
        ).all()
    ]
    latency_stmt = select(inner.c.model, inner.c.ttft, inner.c.took).where(
        inner.c.ttft <= _upto(max_ms), inner.c.took <= _upto(max_ms)
    )
    out.extend(
        {
            "result": LATENCY_RESULT,
            "model": model,
            "ttft": _float(ttft),
            "took": _float(took),
        }
        for model, ttft, took in (await db.execute(latency_stmt)).all()
    )
    return out


async def tool_use(
    db: AsyncSession, start: datetime, stop: datetime, *, max_ms: float
) -> list[Row]:
    """Per tool (its `tool_name`; "" when absent), from the tool_decision and tool_result events
    of the range: decisions, rejections (a decision other than "accept"), runs, failures (a
    result whose `success` is false), and the run time summed and its slowest run, in whole ms.
    A result whose duration is outside [0, max_ms] is left out."""
    attrs = ClaudeEvent.attributes.expression
    decided = ClaudeEvent.name == TOOL_DECISION
    decision = _text(attrs, "decision")
    inner = (
        select(
            func.coalesce(_text(attrs, "tool_name"), "").label("tool"),
            case((decided, 1), else_=0).label("decided"),
            case(
                (and_(decided, decision.is_not(None), decision != "accept"), 1),
                else_=0,
            ).label("rejected"),
            case((decided, 0), else_=1).label("ran"),
            case(
                (and_(~decided, _text(attrs, "success") == "false"), 1), else_=0
            ).label("failed"),
            case(
                (~decided, func.coalesce(_number(attrs, "duration_ms"), 0)),
                else_=literal(0, Numeric),
            ).label("ms"),
        )
        .where(
            ClaudeEvent.name.in_((TOOL_DECISION, TOOL_RESULT)),
            ClaudeEvent.time >= start,
            ClaudeEvent.time < stop,
        )
        .subquery()
    )
    ms = func.trunc(inner.c.ms)
    stmt = (
        select(
            inner.c.tool,
            func.sum(inner.c.decided),
            func.sum(inner.c.rejected),
            func.sum(inner.c.ran),
            func.sum(inner.c.failed),
            func.sum(ms),
            func.greatest(func.max(ms), 0),
        )
        .where(_between(inner.c.ms, max_ms))
        .group_by(inner.c.tool)
        .order_by(inner.c.tool)
    )
    return [
        {
            "tool": tool,
            "decided": _int(n_decided),
            "rejected": _int(n_rejected),
            "ran": _int(n_ran),
            "failed": _int(n_failed),
            "ms": _int(total_ms),
            "slowest": _int(slowest),
        }
        for tool, n_decided, n_rejected, n_ran, n_failed, total_ms, slowest in (
            await db.execute(stmt)
        ).all()
    ]


async def hook_runs(
    db: AsyncSession, start: datetime, stop: datetime, *, max_ms: float
) -> list[Row]:
    """Per session ("" when absent), the hook_execution_complete events of the range: how many
    ran and their `total_duration_ms` summed in whole ms (absent: 0). An event whose duration is
    outside [0, max_ms] is left out."""
    attrs = ClaudeEvent.attributes.expression
    inner = (
        select(
            func.coalesce(_event_tag(ClaudeEvent.session_id), "").label("session"),
            func.coalesce(_number(attrs, "total_duration_ms"), 0).label("ms"),
        )
        .where(
            ClaudeEvent.name == HOOK_DONE,
            ClaudeEvent.time >= start,
            ClaudeEvent.time < stop,
        )
        .subquery()
    )
    stmt = (
        select(inner.c.session, func.count(), func.sum(func.trunc(inner.c.ms)))
        .where(_between(inner.c.ms, max_ms))
        .group_by(inner.c.session)
        .order_by(inner.c.session)
    )
    return [
        {"session": session, "runs": runs, "ms": _int(total_ms)}
        for session, runs, total_ms in (await db.execute(stmt)).all()
    ]


SUBAGENT_DONE = "subagent_completed"
MCP_CONNECTION = "mcp_server_connection"
# The events with a duration, each with what names its item and the attribute holding its time.
TIMED_EVENTS = {
    API_REQUEST: ("model", "duration_ms"),
    TOOL_RESULT: ("tool_name", "duration_ms"),
    HOOK_DONE: ("hook_name", "total_duration_ms"),
    SUBAGENT_DONE: ("agent_type", "duration_ms"),
    MCP_CONNECTION: ("transport_type", "duration_ms"),
}
SKILL_USED = "skill_activated"
COMPACTION = "compaction"
# The events counted beside them, each with what names its item.
COUNTED_EVENTS = {SKILL_USED: "skill.name", COMPACTION: "trigger"}
# What says a tool run, an MCP connection or a compaction failed; a hook run failed when it says
# it had an error (`num_non_blocking_error`). As claude_event_daily counts `failures`.
_FAILURES = {
    TOOL_RESULT: ("success", "false"),
    COMPACTION: ("success", "false"),
    MCP_CONNECTION: ("status", "failed"),
}
ERROR_EVENTS = ("api_error", "api_refusal", "internal_error")
# An error's message is shown cut to this many characters.
ERROR_TEXT_MAX = 160


def _percentiles(value: ColumnElement[Decimal | None]) -> list[ColumnElement[object]]:
    """The p50 and p90 of `value` (continuous, NULLs left out). To a millionth: the percentile is
    computed as float8, which refuses a number too small for it ("1e-400")."""
    kept = func.round(value, 6, type_=Numeric)
    return [func.percentile_cont(q).within_group(kept) for q in (0.5, 0.9)]


def _item(name: ColumnElement[str]) -> ColumnElement[str]:
    """What an event's figures are for, "" when absent: one spelled as the pages spell an absent
    one is it, so the two are one row."""
    return func.coalesce(func.nullif(name, NONE_LABEL), "").label("item")


async def event_timings(
    db: AsyncSession,
    start: datetime,
    stop: datetime,
    *,
    max_ms: float,
    slow_ms: float,
    max_count: float,
) -> list[Row]:
    """Per timed or counted event (TIMED_EVENTS, COUNTED_EVENTS) and item ("" when absent), over
    the raw events of the range: how many (`n`), how many failed (`failures`, _FAILURES) and when
    the last failure happened, whether or not they took a time. Of those that reported a time:
    its sum, p50, p90 and largest (ms), how many took over `slow_ms`, and when the last run and the
    last over `slow_ms` happened; for api_request also the time to first token's p50 and p90. For a hook, the scripts it ran and how many blocked; for a
    subagent, the mean of its runs' tokens, over the runs that reported them. A time outside
    [0, max_ms] or a count outside [0, max_count] is left out."""
    attrs = ClaudeEvent.attributes.expression
    hook, subagent = ClaudeEvent.name == HOOK_DONE, ClaudeEvent.name == SUBAGENT_DONE
    failed = or_(
        *(
            and_(ClaudeEvent.name == name, _text(attrs, key) == value)
            for name, (key, value) in _FAILURES.items()
        ),
        and_(hook, _number(attrs, "num_non_blocking_error") > 0),
    )
    item_keys = {name: key for name, (key, _) in TIMED_EVENTS.items()} | COUNTED_EVENTS
    item = case(
        *(
            (ClaudeEvent.name == name, _text(attrs, key))
            for name, key in item_keys.items()
        )
    )
    took = case(
        *(
            (ClaudeEvent.name == name, _number(attrs, ms))
            for name, (_, ms) in TIMED_EVENTS.items()
        )
    )
    first = case((ClaudeEvent.name == API_REQUEST, _number(attrs, "ttft_ms")))
    inner = (
        select(
            ClaudeEvent.name.label("name"),
            _item(item),
            took.label("took"),
            first.label("first"),
            ClaudeEvent.time.label("time"),
            case((failed, ClaudeEvent.time)).label("failed_at"),
            case((hook, _number(attrs, "num_hooks"))).label("scripts"),
            case((hook, _number(attrs, "num_blocking"))).label("blocked"),
            case((subagent, _number(attrs, "total_tokens"))).label("tokens"),
        )
        .where(
            ClaudeEvent.name.in_(tuple(item_keys)),
            ClaudeEvent.time >= start,
            ClaudeEvent.time < stop,
        )
        # Kept a step of its own, so each attribute is read once a row and not once a figure.
        .offset(0)
        .subquery()
    )
    sane = _between(inner.c.took, max_ms)
    took_ok = case((sane, inner.c.took))
    first_ok = case((_between(inner.c.first, max_ms), inner.c.first))
    stmt = (
        select(
            inner.c.name,
            inner.c.item,
            func.count(),
            func.count(inner.c.failed_at),
            func.sum(took_ok),
            *_percentiles(took_ok),
            func.max(took_ok),
            func.count().filter(and_(sane, inner.c.took > _upto(slow_ms))),
            *_percentiles(first_ok),
            func.max(inner.c.time).filter(sane),
            func.max(inner.c.time).filter(and_(sane, inner.c.took > _upto(slow_ms))),
            func.max(inner.c.failed_at),
            func.sum(_within(inner.c.scripts, max_count)),
            func.sum(_within(inner.c.blocked, max_count)),
            func.avg(_within(inner.c.tokens, max_count)),
        )
        .group_by(inner.c.name, inner.c.item)
        .order_by(inner.c.name, inner.c.item)
    )
    return [
        {
            "name": name,
            "item": item_name,
            "n": n,
            "failures": failures,
            "duration_ms_sum": _float(total),
            "p50": _float(p50),
            "p90": _float(p90),
            "duration_ms_max": _float(largest),
            "slow": slow,
            "first_p50": _float(f50),
            "first_p90": _float(f90),
            "last": last,
            "last_slow": last_slow,
            "last_failed": last_failed,
            "hooks_run": _float(scripts),
            "blocked": _float(blocked),
            "tokens_mean": _float(tokens),
        }
        for (
            name,
            item_name,
            n,
            failures,
            total,
            p50,
            p90,
            largest,
            slow,
            f50,
            f90,
            last,
            last_slow,
            last_failed,
            scripts,
            blocked,
            tokens,
        ) in (await db.execute(stmt)).all()
    ]


async def event_errors(db: AsyncSession, start: datetime, stop: datetime) -> list[Row]:
    """The API errors, refusals and internal errors (ERROR_EVENTS) of the range, per kind, HTTP
    status ("" when absent) and message (`error`, cut to ERROR_TEXT_MAX; "" when absent): how
    many, and the last one's time."""
    attrs = ClaudeEvent.attributes.expression
    error = _text(attrs, "error")
    # A cut message loses the run of address characters it ends in: half an email address has no
    # shape the mask knows.
    message = case(
        (
            func.length(error) > ERROR_TEXT_MAX,
            func.regexp_replace(func.left(error, ERROR_TEXT_MAX), r"[\w.%+@-]+$", ""),
        ),
        else_=error,
    )
    inner = (
        select(
            ClaudeEvent.name.label("name"),
            func.coalesce(_text(attrs, "status_code"), "").label("status"),
            func.coalesce(message, "").label("message"),
            ClaudeEvent.time.label("time"),
        )
        .where(
            ClaudeEvent.name.in_(ERROR_EVENTS),
            ClaudeEvent.time >= start,
            ClaudeEvent.time < stop,
        )
        .subquery()
    )
    stmt = (
        select(
            inner.c.name,
            inner.c.status,
            inner.c.message,
            func.count(),
            func.max(inner.c.time),
        )
        .group_by(inner.c.name, inner.c.status, inner.c.message)
        .order_by(func.count().desc(), inner.c.name)
    )
    return [
        {"name": name, "status": status, "message": message, "n": n, "_time": last}
        for name, status, message, n, last in (await db.execute(stmt)).all()
    ]


def _matches(filters: Iterable[TagIs]) -> list[ColumnElement[bool]]:
    """One condition per filter that is not `everything`."""
    out: list[ColumnElement[bool]] = []
    for f in filters:
        if f.everything:
            continue
        tag = metric_tag(f.tag)
        terms: list[ColumnElement[bool]] = []
        # PostgreSQL text holds no NUL (and the intake stores none): such a value matches nothing.
        values = [v for v in f.values if "\x00" not in v]
        if values:
            terms.append(tag.in_(values))
        if f.missing:
            terms.append(tag.is_(None))
        out.append(or_(*terms) if terms else false())
    return out


# The most combinations of tag values a day's read answers. A busy day of this fleet has a few
# hundred.
DAY_COMBINATIONS_MAX = 5_000
# The name of every tag value a crowded day does not keep (day_names), in its dimension.
REST_LABEL = "(all others)"


def _kept(tag: ColumnElement[str | None], keep: TagIs) -> ColumnElement[str | None]:
    """A tag as a crowded day names it: absent stays None, a kept value itself, any other
    REST_LABEL. The kept values are a set the server hashes, however many they are."""
    kept = select(func.unnest(literal(list(keep.values), ARRAY(Text)), type_=String))
    return case((tag.is_(None), None), (tag.in_(kept), tag), else_=literal(REST_LABEL))


def _metric_keys(
    tags: Sequence[str], keep: Sequence[TagIs]
) -> list[ColumnElement[str | None]]:
    """A metric row's `tags`, folded by `keep` (one TagIs per tag) when it is given."""
    keys = [metric_tag(t) for t in tags]
    return [_kept(k, f) for k, f in zip(keys, keep, strict=True)] if keep else keys


def _metric_type(types: Sequence[str]) -> ColumnElement[str | None]:
    """A metric row's `type` where it is one of `types`; any other, a missing one too, is None."""
    return case((ClaudeMetric.type.in_(types), ClaudeMetric.type), else_=None)


async def day_sums(
    db: AsyncSession,
    names: Sequence[str],
    tags: Sequence[str],
    start: datetime,
    stop: datetime,
    zone: str,
    *,
    most: int = DAY_COMBINATIONS_MAX,
    kind: str | None = None,
    other_than: Sequence[str] = (),
    types: Sequence[str] = (),
    keep: Sequence[TagIs] = (),
) -> list[Row]:
    """Per day of `zone` (midnight to midnight there, DST included) and combination of `tags`,
    the sum of the points of `names` in the range (of `type` `kind` only, when given, or of every
    type but `other_than`, a missing one included). Each row
    carries its metric (`_measurement`), its `type` where it is one of `types` (None otherwise,
    all of them summed together), and `_time`, its day's midnight. A day, metric and type with
    more than `most` combinations answers `most` + 1 of them, which says so. With `keep` (one
    TagIs per tag) each tag's other values are one, REST_LABEL."""
    day = func.date_trunc(
        "day", ClaudeMetric.time, zone, type_=DateTime(timezone=True)
    ).label("day")
    conditions = [
        ClaudeMetric.name.in_(names),
        ClaudeMetric.time >= start,
        ClaudeMetric.time < stop,
    ]
    if kind is not None:
        conditions.append(ClaudeMetric.type == kind)
    if other_than:
        conditions.append(
            func.coalesce(ClaudeMetric.type, "").not_in(tuple(other_than))
        )
    inner = (
        select(
            day,
            ClaudeMetric.name.label("name"),
            _metric_type(types).label("type"),
            ClaudeMetric.value.label("value"),
            *(k.label(f"t{i}") for i, k in enumerate(_metric_keys(tags, keep))),
        )
        .where(*conditions)
        .subquery()
    )
    part = [inner.c.day, inner.c.name, inner.c.type]
    keys = [*part, *(inner.c[f"t{i}"] for i in range(len(tags)))]
    # Numbered in the answer's own order, so the two take one sort.
    place = func.row_number().over(partition_by=part, order_by=keys[len(part) :])
    summed = (
        select(*keys, _sum(inner.c.value).label("total"), place.label("place"))
        .group_by(*keys)
        .subquery()
    )
    shown = [summed.c[k.name] for k in keys]
    stmt = (
        select(*shown, summed.c.total)
        .where(summed.c.place <= most + 1)
        .order_by(*shown)
    )
    out: list[Row] = []
    for found in (await db.execute(stmt)).all():
        at, name, type_, *values, total = found
        row: Row = {"_time": at, "_measurement": name, "type": type_}
        row.update(zip(tags, values, strict=True))
        row["_value"] = total
        out.append(row)
    return out


async def hour_sums(
    db: AsyncSession,
    name: str,
    start: datetime,
    stop: datetime,
    filters: Iterable[TagIs],
) -> list[Row]:
    """Per quarter of an hour, the sum of the points of metric `name` in the range that match
    every filter; `_time` is the quarter's start. Every zone's hours start on a quarter of UTC's,
    not all on its hours, so the caller can sum the quarters into its own zone's hours."""
    quarter = func.date_bin(
        timedelta(minutes=15), ClaudeMetric.time, _EPOCH, type_=DateTime(timezone=True)
    ).label("quarter")
    inner = (
        select(quarter, ClaudeMetric.value.label("value"))
        .where(
            ClaudeMetric.name == name,
            ClaudeMetric.time >= start,
            ClaudeMetric.time < stop,
            *_matches(filters),
        )
        .subquery()
    )
    stmt = (
        select(inner.c.quarter, _sum(inner.c.value))
        .group_by(inner.c.quarter)
        .order_by(inner.c.quarter)
    )
    return [
        {"_time": at, "_value": total} for at, total in (await db.execute(stmt)).all()
    ]


# ── The agents' insights: context over time, compactions, the events' daily rollup ──────────────

# A request's query_source for the session's main agent, and the prefix of a subagent's.
MAIN_THREAD = "repl_main_thread"
SUBAGENT_SOURCE = "agent:%"
MAIN_KEY = "main"


def _latest(
    value: ColumnElement[str], time: ColumnElement[datetime]
) -> ColumnElement[str]:
    """The group's latest `value` that is not empty; None when each is."""
    return func.last(value, time, type_=String).filter(value != "")


async def context_points(
    db: AsyncSession,
    start: datetime,
    stop: datetime,
    every: timedelta,
    *,
    max_count: float,
    mains_only: bool,
) -> list[Row]:
    """Each agent's largest context in each `every` window of the range (`_time`, the window's
    start): what one api_request sent the model, input + cache read + cache creation tokens.
    An agent is a session's main thread (`thread` "main") or one subagent (its agent_id, else
    its query_source); a request no agent made (a title, a summary) is left out, and so is one
    with a count outside [0, max_count]. `label` (a subagent's name), `model` and the session's
    host and repo are those of the window's latest request that names one: where the agent is, and
    on what, after a switch inside the window. With `mains_only`, the main threads alone."""
    attrs = ClaudeEvent.attributes.expression
    source = _text(attrs, "query_source")
    parts = [
        _number(attrs, key)
        for key in ("input_tokens", "cache_read_tokens", "cache_creation_tokens")
    ]
    window = func.date_bin(
        every, ClaudeEvent.time, _EPOCH, type_=DateTime(timezone=True)
    )
    thread = case(
        (source == MAIN_THREAD, literal(MAIN_KEY)),
        else_=func.coalesce(func.nullif(_text(attrs, "agent_id"), ""), source),
    )
    label = func.coalesce(
        func.nullif(_text(attrs, "agent.name"), ""),
        # The source's last part ("agent:builtin:Explore" -> "Explore"), as Today names it.
        func.regexp_replace(source, "^.*:", ""),
    )
    tokens = (
        func.coalesce(parts[0], 0)
        + func.coalesce(parts[1], 0)
        + func.coalesce(parts[2], 0)
    )
    agents = (
        source == MAIN_THREAD
        if mains_only
        else or_(source == MAIN_THREAD, source.like(SUBAGENT_SOURCE))
    )
    inner = (
        select(
            window.label("window"),
            _event_tag(ClaudeEvent.session_id).label("session"),
            thread.label("thread"),
            label.label("label"),
            func.coalesce(_text(attrs, "model"), "").label("model"),
            _event_tag(ClaudeEvent.host_name).label("host"),
            _event_tag(ClaudeEvent.repository).label("repo"),
            tokens.label("tokens"),
            ClaudeEvent.time.label("time"),
        )
        .where(
            ClaudeEvent.name == API_REQUEST,
            ClaudeEvent.time >= start,
            ClaudeEvent.time < stop,
            agents,
            # An absent part counts 0; one present must be a sane count.
            *(_between(func.coalesce(p, 0, type_=Numeric), max_count) for p in parts),
        )
        .subquery()
    )
    stmt = (
        select(
            inner.c.window,
            inner.c.session,
            inner.c.thread,
            _latest(inner.c.label, inner.c.time),
            _latest(inner.c.model, inner.c.time),
            _latest(inner.c.host, inner.c.time),
            _latest(inner.c.repo, inner.c.time),
            func.max(inner.c.tokens),
        )
        .group_by(inner.c.window, inner.c.session, inner.c.thread)
        .order_by(inner.c.window)
    )
    return [
        {
            "_time": at,
            "session.id": session,
            "thread": thread_key,
            "label": name,
            "model": model,
            "host.name": host,
            "vcs.repository.name": repo,
            "_value": _int(top),
        }
        for at, session, thread_key, name, model, host, repo, top in (
            await db.execute(stmt)
        ).all()
    ]


async def compactions(
    db: AsyncSession, start: datetime, stop: datetime, limit: int, *, max_count: float
) -> list[Row]:
    """The newest `limit` compaction events of the range, newest first: each one's time,
    session, host, repo, trigger (auto or manual), success, and the context before and after
    (None when not a number in [0, max_count]); and on each, how many the range holds (`of`)."""
    attrs = ClaudeEvent.attributes.expression
    stmt = (
        select(
            ClaudeEvent.time,
            _event_tag(ClaudeEvent.session_id),
            _event_tag(ClaudeEvent.host_name),
            _event_tag(ClaudeEvent.repository),
            _text(attrs, "trigger"),
            _text(attrs, "success"),
            _within(_number(attrs, "pre_tokens"), max_count),
            _within(_number(attrs, "post_tokens"), max_count),
            func.count().over(),
        )
        .where(
            ClaudeEvent.name == COMPACTION,
            ClaudeEvent.time >= start,
            ClaudeEvent.time < stop,
        )
        .order_by(ClaudeEvent.time.desc(), ClaudeEvent.id.desc())
        .limit(limit)
    )
    return [
        {
            "_time": at,
            "session.id": session,
            "host.name": host,
            "vcs.repository.name": repo,
            "trigger": trigger,
            "success": success,
            "pre": _int(pre),
            "post": _int(post),
            "of": of,
        }
        for at, session, host, repo, trigger, success, pre, post, of in (
            await db.execute(stmt)
        ).all()
    ]


# The events' daily rollup (migration 010): a continuous aggregate, one row per day (in
# DEFAULT_TIMEZONE, migration 020),
# event name, host, repo, model and item.
_DAILY_SUMS = (
    "n",
    "failures",
    "duration_ms_sum",
    "duration_n",
    "ttft_ms_sum",
    "ttft_n",
    "tokens_sum",
    "hooks_run",
    "blocked",
)
_DAILY_MAXES = ("duration_ms_max", "ttft_ms_max")
_EVENT_DAILY = table(
    "claude_event_daily",
    column("day", DateTime(timezone=True)),
    column("name", Text),
    column("host_name", Text),
    column("repository", Text),
    column("model", Text),
    column("item", Text),
    # A request's other tags (migration 013): NULL on every other event.
    column("user_name", Text),
    column("effort", Text),
    column("skill", Text),
    column("mcp", Text),
    *(column(c, Numeric) for c in _DAILY_SUMS + _DAILY_MAXES),
)


async def event_day_sums(
    db: AsyncSession, start: datetime, stop: datetime, names: Sequence[str]
) -> list[Row]:
    """Per event name, item and model, the rollup's figures over the days that start in
    `[start, stop)`: its counts and sums added up, its maxima the largest. A NULL item or model
    is its own group (None)."""
    c = _EVENT_DAILY.c
    stmt = (
        select(
            c.name,
            c.item,
            c.model,
            *(func.sum(c[f]) for f in _DAILY_SUMS),
            *(func.max(c[f]) for f in _DAILY_MAXES),
        )
        .where(c.day >= start, c.day < stop, c.name.in_(names))
        .group_by(c.name, c.item, c.model)
    )
    out: list[Row] = []
    for name, item, model, *figures in (await db.execute(stmt)).all():
        row: Row = {"name": name, "item": item, "model": model}
        row.update(zip(_DAILY_SUMS + _DAILY_MAXES, map(_float, figures), strict=True))
        out.append(row)
    return out


async def hook_repo_sums(
    db: AsyncSession,
    start: datetime,
    stop: datetime,
    days_from: datetime,
    zone: str,
    *,
    max_ms: float,
    p90_ms: float,
) -> list[Row]:
    """Per hook (`item`; "" when absent), repo (`repo`; None when absent) and day of `zone`
    (`_time`, its midnight), the hook's runs in the raw events of the range that reported a time
    (one outside [0, max_ms] left out, as event_timings leaves it): how many (`n`), their time
    summed (`duration_ms_sum`), and how many took over `p90_ms` (`past`). Which repos a hook's
    time is spent in, and on which days it was slow: the range's first day is counted whole, from
    its midnight `days_from` (its time summed only from `start`), so it is judged as it was while
    the range held all of it."""
    attrs = ClaudeEvent.attributes.expression
    name_key, ms_key = TIMED_EVENTS[HOOK_DONE]
    inner = (
        select(
            _item(_text(attrs, name_key)),
            _event_tag(ClaudeEvent.repository).label("repo"),
            _number(attrs, ms_key).label("took"),
            func.date_trunc(
                "day", ClaudeEvent.time, zone, type_=DateTime(timezone=True)
            ).label("day"),
            (ClaudeEvent.time >= start).label("inside"),
        )
        .where(
            ClaudeEvent.name == HOOK_DONE,
            ClaudeEvent.time >= days_from,
            ClaudeEvent.time < stop,
        )
        # A step of its own, as event_timings' is.
        .offset(0)
        .subquery()
    )
    took = _within(inner.c.took, max_ms)
    stmt = select(
        inner.c.item,
        inner.c.repo,
        inner.c.day,
        func.count(took),
        func.sum(took).filter(inner.c.inside),
        func.count().filter(took > _upto(p90_ms)),
    ).group_by(inner.c.item, inner.c.repo, inner.c.day)
    return [
        {
            "item": item,
            "repo": repo,
            "_time": day,
            "n": n,
            "duration_ms_sum": _float(ms),
            "past": past,
        }
        for item, repo, day, n, ms, past in (await db.execute(stmt)).all()
    ]


# The rollup's column of each of a request's tags, by the tag's OTel name (or USER_TAG).
_REQUEST_COLUMNS: dict[str, ColumnElement[str | None]] = {
    "host.name": _EVENT_DAILY.c.host_name,
    "vcs.repository.name": _EVENT_DAILY.c.repository,
    "model": _EVENT_DAILY.c.model,
    "query_source": _EVENT_DAILY.c["item"],
    USER_TAG: _EVENT_DAILY.c.user_name,
    "effort": _EVENT_DAILY.c.effort,
    "skill.name": _EVENT_DAILY.c.skill,
    "mcp_server.name": _EVENT_DAILY.c.mcp,
}
# The key each of those tags has in a request row.
REQUEST_KEYS = {
    "host": "host.name",
    "repo": "vcs.repository.name",
    "model": "model",
    "source": "query_source",
    "user": USER_TAG,
    "effort": "effort",
    "skill": "skill.name",
    "mcp": "mcp_server.name",
}
# What the metrics call a subagent's requests, and every request of neither it nor MAIN_KEY.
SUBAGENT_KEY = "subagent"
AUXILIARY_KEY = "auxiliary"


def _request_tag(tag: str) -> ColumnElement[str | None]:
    """A request's tag as the metrics name it, None when absent or empty."""
    value: ColumnElement[str | None] = func.nullif(
        _REQUEST_COLUMNS[tag], literal(""), type_=String
    )
    if tag != "query_source":
        return value
    return case(
        (value.is_(None), None),
        (func.split_part(value, ":", 1) == MAIN_THREAD, MAIN_KEY),
        (func.split_part(value, ":", 1) == "agent", SUBAGENT_KEY),
        else_=AUXILIARY_KEY,
    )


def _requests_of(start: datetime, stop: datetime) -> ColumnElement[bool]:
    c = _EVENT_DAILY.c
    return and_(c.day >= start, c.day < stop, c.name == API_REQUEST)


async def day_names(
    db: AsyncSession,
    names: Sequence[str],
    tags: Sequence[str],
    types: Sequence[str],
    start: datetime,
    stop: datetime,
    requests_from: datetime,
    *,
    most: int,
) -> list[Row]:
    """The values of each tag that a crowded day keeps, the most telling first: the `most` with
    the largest share of any one figure of the range. The figures are each metric of `names` per
    `type` (`types`, the rest as one) and the API requests of the rollup's days that start in
    `[requests_from, stop)`, so a repo's sessions count for as much as another's spend. A value
    with an unknown figure (NaN) comes first: folded, it would make the rest's unknown too."""
    c = _EVENT_DAILY.c
    figure = func.concat(ClaudeMetric.name, ":", _metric_type(types), type_=String)
    metrics = (
        select(
            *(k.label(f"t{i}") for i, k in enumerate(_metric_keys(tags, ()))),
            figure.label("figure"),
            _sum(ClaudeMetric.value.expression).label("total"),
        )
        .where(
            ClaudeMetric.name.in_(names),
            ClaudeMetric.time >= start,
            ClaudeMetric.time < stop,
        )
        .group_by(*(f"t{i}" for i in range(len(tags))), "figure")
    )
    requests = (
        select(
            *(_request_tag(t).label(f"t{i}") for i, t in enumerate(tags)),
            literal(API_REQUEST, String).label("figure"),
            cast(func.sum(c.n), Double).label("total"),
        )
        .where(_requests_of(requests_from, stop))
        .group_by(*(f"t{i}" for i in range(len(tags))), "figure")
    )
    cells = union_all(metrics, requests).cte("cells")
    # Each combination once per tag: (value, the tag's place in `tags` from 1).
    named = (
        func.unnest(array([cells.c[f"t{i}"] for i in range(len(tags))]))
        .table_valued(column("value", Text), with_ordinality="tag", name="named")
        .render_derived()
    )
    by_name = (
        select(
            named.c.tag,
            named.c.value,
            cells.c.figure,
            func.sum(cells.c.total, type_=Double).label("total"),
        )
        .select_from(cells.join(named, true()))
        .where(named.c.value.is_not(None))
        .group_by(named.c.tag, named.c.value, cells.c.figure)
        .subquery()
    )
    nan = literal(math.nan, Double)
    known = case((by_name.c.total != nan, func.abs(by_name.c.total)))
    whole = func.sum(known, type_=Double).over(
        partition_by=(by_name.c.tag, by_name.c.figure)
    )
    shares = select(
        by_name.c.tag,
        by_name.c.value,
        case(
            (by_name.c.total == nan, literal(1.0, Double)),
            else_=known / func.nullif(whole, 0.0, type_=Double),
        ).label("share"),
    ).subquery()
    share = func.coalesce(func.max(shares.c.share), 0.0)
    place = func.row_number().over(
        partition_by=shares.c.tag, order_by=(share.desc(), shares.c.value)
    )
    ranked = (
        select(shares.c.tag, shares.c.value, place.label("place"))
        .group_by(shares.c.tag, shares.c.value)
        .subquery()
    )
    stmt = (
        select(ranked.c.tag, ranked.c.value)
        .where(ranked.c.place <= most)
        .order_by(ranked.c.tag, ranked.c.place)
    )
    return [
        {"tag": tags[number - 1], "value": value}
        for number, value in (await db.execute(stmt)).all()
    ]


async def day_combinations(
    db: AsyncSession,
    names: Sequence[str],
    start: datetime,
    stop: datetime,
    requests_from: datetime,
    keep: Sequence[TagIs],
    *,
    most: int,
) -> list[Row]:
    """How many combinations of tag values the range holds once folded by `keep` (one TagIs per
    tag), each counted to `most` + 1: of the points of `names` (`metrics`) and of the API
    requests of the rollup's days that start in `[requests_from, stop)` (`requests`)."""
    tags = [f.tag for f in keep]
    metrics = select(*_labelled(_metric_keys(tags, keep))).where(
        ClaudeMetric.name.in_(names),
        ClaudeMetric.time >= start,
        ClaudeMetric.time < stop,
    )
    requests = select(*_labelled(_kept(_request_tag(f.tag), f) for f in keep)).where(
        _requests_of(requests_from, stop)
    )
    counted = [
        select(func.count())
        .select_from(found.distinct().limit(most + 1).subquery())
        .scalar_subquery()
        for found in (metrics, requests)
    ]
    n_metrics, n_requests = (await db.execute(select(*counted))).one()
    return [{"metrics": n_metrics, "requests": n_requests}]


def _labelled(
    keys: Iterable[ColumnElement[str | None]],
) -> list[ColumnElement[str | None]]:
    return [k.label(f"t{i}") for i, k in enumerate(keys)]


async def request_day_counts(
    db: AsyncSession,
    start: datetime,
    stop: datetime,
    *,
    most: int = DAY_COMBINATIONS_MAX,
    keep: Sequence[TagIs] = (),
) -> list[Row]:
    """Per day (the rollup's midnight, `_time`) and request tags, the API requests counted
    over the days that start in `[start, stop)` (`_value`). The tags are keyed by the history's
    dimension names: `host`, `repo`, `model`, `source` (the query source), `user`, `effort`,
    `skill` and `mcp`; one the request did not carry is None. A day with more than `most`
    combinations answers `most` + 1 of them, which says so. With `keep` (one TagIs per tag) each
    tag's other values are one, REST_LABEL, and the query source is named as the metrics name
    it."""
    c = _EVENT_DAILY.c
    folds = {f.tag: f for f in keep}
    tags = {
        key: _kept(_request_tag(tag), folds[tag]) if keep else _REQUEST_COLUMNS[tag]
        for key, tag in REQUEST_KEYS.items()
    }
    inner = (
        select(c.day, c.n, *(tag.label(key) for key, tag in tags.items()))
        .where(_requests_of(start, stop))
        .subquery()
    )
    keys = [inner.c.day, *(inner.c[key] for key in tags)]
    place = func.row_number().over(partition_by=inner.c.day)
    summed = (
        select(*keys, func.sum(inner.c.n).label("total"), place.label("place"))
        .group_by(*keys)
        .subquery()
    )
    stmt = select(*(summed.c[k.name] for k in keys), summed.c.total).where(
        summed.c.place <= most + 1
    )
    out: list[Row] = []
    for day, *values, n in (await db.execute(stmt)).all():
        row: Row = {"_time": day, "_value": _float(n)}
        row.update(zip(tags, values, strict=True))
        out.append(row)
    return out
