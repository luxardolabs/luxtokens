"""Claude Code's OpenTelemetry, as stored: one row per metric data point, one row per event.

Both tables are TimescaleDB hypertables partitioned on `time` (the migration creates them), so
every read is bounded by a time range. Every attribute Claude Code sent (its resource attributes
and the data point's or log record's own, the latter winning a clash) is kept in `attributes`; the
ones the page filters and groups by are also columns. A missing attribute is NULL and renders
`(none)`: no row is dropped for lacking one.

`series_key` identifies a data point's series (its name and every attribute), so the same delta
point re-sent by an exporter that retried is stored once: the unique index covers the series, the
point's window and its time.
"""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Double, Identity, Index, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.otlp_types import AttributeValue
from app.models.base_model import Base


class ClaudeMetric(Base):
    """One delta data point of a Claude Code metric (cost, tokens, sessions, lines, commits, …)."""

    __tablename__ = "claude_metric"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    # The end of the point's window: the instant the delta was measured to.
    time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    # The start of the point's window (OTLP start_time_unix_nano); NULL when the exporter sent 0.
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The metric's name, e.g. `claude_code.cost.usage`.
    name: Mapped[str] = mapped_column(Text)
    unit: Mapped[str | None] = mapped_column(Text)
    # The delta over the window (a sum point's value, or a gauge's).
    value: Mapped[float] = mapped_column(Double)
    session_id: Mapped[str | None] = mapped_column(Text)
    host_name: Mapped[str | None] = mapped_column(Text)
    repository: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    # The token or line type (`input`, `output`, `cacheRead`, `added`, …).
    type: Mapped[str | None] = mapped_column(Text)
    attributes: Mapped[dict[str, AttributeValue]] = mapped_column(JSONB)
    # md5 of the name and the canonical JSON of `attributes`.
    series_key: Mapped[str] = mapped_column(Text)

    __table_args__ = (
        Index("ix_claude_metric_name_time", "name", "time"),
        Index("ix_claude_metric_session_id_time", "session_id", "time"),
        Index(
            "uq_claude_metric_series_key_start_time_time",
            "series_key",
            "start_time",
            "time",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )


class ClaudeEvent(Base):
    """One Claude Code event (an OTLP log record): an API request, a tool result, a prompt, …"""

    __tablename__ = "claude_event"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    # The event's name (its `event.name` attribute, e.g. `api_request`); the record's body when
    # it carries none.
    name: Mapped[str] = mapped_column(Text)
    session_id: Mapped[str | None] = mapped_column(Text)
    host_name: Mapped[str | None] = mapped_column(Text)
    repository: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    attributes: Mapped[dict[str, AttributeValue]] = mapped_column(JSONB)
    # md5 of the name, the body and the canonical JSON of `attributes`.
    series_key: Mapped[str] = mapped_column(Text)

    __table_args__ = (
        Index("ix_claude_event_name_time", "name", "time"),
        Index("ix_claude_event_session_id_time", "session_id", "time"),
        Index("uq_claude_event_series_key_time", "series_key", "time", unique=True),
    )
