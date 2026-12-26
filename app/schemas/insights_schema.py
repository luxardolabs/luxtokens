"""The agents' insights, as read from the store: each agent's context over time, the
compactions, and the events' figures per hook, tool, model, agent type, permission
decision, MCP transport, skill and slash command."""

from datetime import datetime

from pydantic import BaseModel, Field

from app.models.enum_model import AlertTone, ErrorKind, InsightRange


class ContextPoint(BaseModel):
    """An agent's largest context in one window: what a request sent the model (input + cache
    read + cache creation tokens)."""

    at: datetime
    tokens: int


class AgentSeries(BaseModel):
    """One agent's context over time: a session's main agent, or one of its subagents."""

    session_id: str
    host: str
    repo: str
    main: bool
    label: str
    model: str
    points: list[ContextPoint]


class CompactionRow(BaseModel):
    """One compaction: when, whose, how it was started (auto or manual), and the context
    before and after (None when not reported as a number)."""

    at: datetime
    session_id: str
    host: str
    repo: str
    trigger: str
    succeeded: bool
    before: int | None
    after: int | None


class RepoTime(BaseModel):
    """The time a hook took in one repo (`repo`: NONE_LABEL when the events name none)."""

    repo: str
    total_ms: float


class HookLine(BaseModel):
    """One hook event (PreToolUse, PostToolUse, …): how often it ran, the scripts it ran, the
    time they took (in all; a typical run, p50, and a slow one, p90; the slowest; how many ran
    past the slow-run threshold), when the last run and the last slow one happened, the midnight
    of the last day whose own slow run was past the p90 threshold (None when there was none), how
    often they blocked or erred, and the repos its time was spent in, the most first."""

    hook: str
    runs: int
    scripts: int
    total_ms: float
    p50_ms: float | None
    p90_ms: float | None
    slowest_ms: float | None
    slow_runs: int
    last_run: datetime | None
    last_slow: datetime | None
    slow_day: datetime | None = None
    blocked: int
    errors: int
    repos: list[RepoTime] = Field(default_factory=list)


class ToolUse(BaseModel):
    """One tool's runs, failures and run time: in all, a typical run (p50), a slow one (p90) and
    the slowest; and when it last failed (None when it did not)."""

    tool: str
    runs: int
    failed: int
    total_ms: float
    p50_ms: float | None
    p90_ms: float | None
    slowest_ms: float | None
    last_failed: datetime | None = None


class ModelLatency(BaseModel):
    """One model's requests, and the time to its first token and to the whole answer, each a
    typical one (p50) and a slow one (p90)."""

    model: str
    requests: int
    ttft_p50_ms: float | None
    ttft_p90_ms: float | None
    took_p50_ms: float | None
    took_p90_ms: float | None


class SubagentUse(BaseModel):
    """One agent type's runs, the mean tokens of those that reported them, and its time: a typical run (p50) and a
    slow one (p90)."""

    agent_type: str
    runs: int
    avg_tokens: float | None
    p50_ms: float | None
    p90_ms: float | None


class Tally(BaseModel):
    """How often something happened, how often it failed, and when it last did (None where that
    is not read, or no raw event holds it)."""

    item: str
    count: int
    failures: int
    last_failed: datetime | None = None


class ErrorLine(BaseModel):
    """One kind of error Claude Code reported (an API error, a refusal, an internal error), its
    HTTP status (None when it had none) and message ("" when it had none): how often, and when
    last."""

    kind: ErrorKind
    http_status: int | None
    message: str
    count: int
    last: datetime


class Alert(BaseModel):
    """One thing past a threshold: how it reads (`tone`: needs a look, or failing), what it is
    (`title`), its figures (`detail`), what to do about it (`advice`), when it last happened
    (None when only the day is known), the Insights section that shows it (`section`, its
    anchor), `line`, the whole of it in one line for the display, `mark`, when each part of the
    problem last happened (a JSON object of numbers): a snoozed alert comes back when a part is
    newer or new, and `items`, the lines of an alert that ranks several things (each hook past a
    threshold), the most first."""

    tone: AlertTone
    title: str
    detail: str
    advice: str
    last: datetime | None
    section: str
    line: str
    mark: str
    items: list[str] = Field(default_factory=list)


# An event's figures over a range per (event name, item), as the store answers them.
Timings = dict[tuple[str, str], dict[str, object]]


class TodayChecks(BaseModel):
    """Today's figures the thresholds judge: each hook and tool, what they are from, the MCP
    connection tries, and the errors Claude Code reported."""

    read_at: datetime
    hooks: list[HookLine]
    tools: list[ToolUse] = Field(default_factory=list)
    timed: Timings
    mcp: list[Tally]
    errors: list[ErrorLine]


class InsightFigures(BaseModel):
    """A range's figures per hook, tool, agent type, skill, compaction kind and MCP transport,
    and the errors Claude Code reported: the Insights page's tables, without its chart."""

    hooks: list[HookLine]
    tools: list[ToolUse]
    subagents: list[SubagentUse]
    skills: list[Tally]
    compaction_kinds: list[Tally]
    mcp: list[Tally]
    errors: list[ErrorLine]


class Insights(BaseModel):
    """The insights over a range, from the raw events of `[start, stop)`, but `compaction_kinds`,
    `permissions`, `skills` and `commands`: those count the rollup's days since `days_from`.
    `compactions` are the newest of the `compactions_in_all` the range holds."""

    range: InsightRange
    start: datetime
    stop: datetime
    days_from: datetime
    series: list[AgentSeries]
    compactions: list[CompactionRow]
    compactions_in_all: int
    hooks: list[HookLine]
    tools: list[ToolUse]
    latency: list[ModelLatency]
    subagents: list[SubagentUse]
    compaction_kinds: list[Tally]
    permissions: list[Tally]
    mcp: list[Tally]
    skills: list[Tally]
    commands: list[Tally]
    errors: list[ErrorLine]
