"""What the Insights page renders: the agents' insights shaped for display."""

from datetime import datetime

from pydantic import BaseModel

from app.models.enum_model import AlertTone
from app.schemas.context_chart_schema import ContextChart
from app.schemas.insights_schema import (
    HookLine,
    SubagentUse,
    Tally,
    ToolUse,
)
from app.schemas.trends_schema import LinkOption


class AlertRow(BaseModel):
    """One thing past a threshold as Today and Insights draw it: its tone, what it is, its
    figures, what to do, when it last happened (None: only the day is known), the link to the
    Insights section showing it, and its snooze: `key` names it in this browser's snoozes and
    `mark` says when each part of it last happened, which brings a snoozed one back (snooze.js). `advice` is
    empty on a row whose run says it under a later row; `said` is its advice all the same, shown
    when the rows after it in the run are snoozed. `items`: the ranked lines of an alert that
    lists several things."""

    tone: AlertTone
    title: str
    detail: str
    advice: str
    last: datetime | None
    url: str
    key: str
    mark: str
    said: str
    items: list[str]


class CompactionLine(BaseModel):
    """One compaction as the table shows it."""

    at: datetime
    host_short: str
    repo: str
    trigger: str
    succeeded: bool
    before: int | None
    after: int | None
    freed: int | None


class LatencyLine(BaseModel):
    """One model's latency, with its short name and color."""

    model_name: str
    model_color: int
    requests: int
    ttft_p50_ms: float | None
    ttft_p90_ms: float | None
    took_p50_ms: float | None
    took_p90_ms: float | None


class ErrorShown(BaseModel):
    """One error as the page says it: what Claude reported, how often, and when last."""

    said: str
    count: int
    last: datetime


class InsightsView(BaseModel):
    """The Insights page."""

    available: bool = True
    span_label: str
    # How the page writes a time's day (strftime): its weekday, or its date over a longer range.
    day_format: str
    # The by-day tables' first day (its midnight in the display zone).
    days_from: datetime
    range_options: list[LinkOption]
    context: ContextChart
    context_note: str
    compactions: list[CompactionLine]
    hooks: list[HookLine]
    tools: list[ToolUse]
    latency: list[LatencyLine]
    subagents: list[SubagentUse]
    compaction_kinds: list[Tally]
    permissions: list[Tally]
    mcp: list[Tally]
    skills: list[Tally]
    commands: list[Tally]
    errors: list[ErrorShown]
    # What is past a threshold (settings.thresholds): these hooks and tools, the MCP connections,
    # and each finding as a row at the top of the page.
    hot_hooks: set[str]
    hot_tools: set[str]
    mcp_hot: bool
    alerts: list[AlertRow]
    # A hook run past this many seconds counts as slow.
    slow_run_s: float


class InsightsUnavailable(BaseModel):
    """The store could not be read."""

    available: bool = False
    reason: str
