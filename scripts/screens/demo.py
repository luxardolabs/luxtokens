"""`make docs-pictures`: a made-up team's Claude Code usage, so the pictures in the docs show no one's
real usage. It runs on past now, so sessions are still live while the pictures are taken: a page
reads nothing later than now. Runs only in the throwaway stack (scripts/screens/run.sh), into its
empty store."""

import asyncio
import random
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, insert, select

from app.core.config import settings
from app.core.otlp_types import AttributeValue
from app.db.database import get_db_context
from app.models.telemetry_model import ClaudeEvent, ClaudeMetric

type Row = dict[str, object]
type Attributes = dict[str, AttributeValue]

SEED = 2026
DAYS = 125
# The days a page reads request by request; before them one request stands for COARSE, which leaves
# the days' totals as they would be with far fewer rows.
FINE_DAYS = 32
COARSE = 8
AHEAD = timedelta(minutes=20)
OPUS, SONNET, HAIKU = "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"
# Dollars per million tokens, near enough for a picture: input, output, cache read, cache write.
PRICES = {
    OPUS: (4.0, 20.0, 0.2, 5.0),
    SONNET: (2.0, 10.0, 0.1, 2.5),
    HAIKU: (0.1, 0.5, 0.01, 0.125),
}
REPOS = {
    "web-shop": 34,
    "api": 22,
    "mobile-app": 15,
    "infra": 9,
    "data-pipeline": 8,
    "billing": 7,
    "docs-site": 5,
}
HOSTS = {"studio": 40, "laptop": 30, "build-01": 20, "homelab": 10}
USERS = {"alex@example.com": 60, "sam@example.com": 40}
AGENTS = ("Explore", "code-reviewer", "test-runner", "general-purpose")
SKILLS = ("release", "code-review", "db-migration", "write-docs")
MCP = ("tracker", "postgres", "browser")
# Each tool's share of the calls and its typical run, ms; each hook's the same.
TOOLS = {
    "Bash": (34, 2600),
    "Read": (26, 45),
    "Edit": (18, 70),
    "Grep": (10, 160),
    "Write": (5, 60),
    "Agent": (4, 95000),
    "WebFetch": (3, 3800),
}
HOOKS = {
    ("PreToolUse", "PreToolUse:Bash"): (40, 180),
    ("PostToolUse", "PostToolUse:Edit"): (30, 900),
    ("UserPromptSubmit", "UserPromptSubmit"): (12, 120),
    ("Stop", "Stop"): (8, 2400),
    ("SessionStart", "SessionStart:startup"): (4, 650),
}
START_HOURS = (8.5, 9, 9.5, 10, 10.5, 11, 13, 13.5, 14, 14.5, 15, 16, 20)
OPEN_MINUTES = (205, 128, 74, 31)
CONTEXT_WINDOW = 1_000_000
COMPACT_AT = 830_000


def pick[T](rng: random.Random, weights: Mapping[T, int]) -> T:
    return rng.choices(list(weights), list(weights.values()))[0]


@dataclass
class Usage:
    """The rows made so far; one later than `end` is left out."""

    end: datetime
    metrics: list[Row] = field(default_factory=list)
    events: list[Row] = field(default_factory=list)
    usd: float = 0.0


@dataclass
class Subagent:
    name: str
    id: str
    model: str
    until: datetime
    context: int = 18_000


class Session:
    """One session: its tags, and the rows it adds to the usage."""

    def __init__(self, rng: random.Random, usage: Usage, stands_for: int) -> None:
        self.rng = rng
        self.stands_for = stands_for
        self.usage = usage
        self.id = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        self.host = pick(rng, HOSTS)
        self.repo = pick(rng, REPOS)
        self.model = pick(rng, {OPUS: 62, SONNET: 32, HAIKU: 6})
        self.effort = pick(rng, {"high": 55, "medium": 30, "xhigh": 15})
        user = pick(rng, USERS)
        self.base: Attributes = {
            "user.email": user,
            "user.id": user.split("@")[0],
            "service.name": "claude-code",
        }

    def _row(
        self, name: str, at: datetime, model: str | None, attributes: Attributes
    ) -> Row:
        return {
            "time": at,
            "name": name,
            "session_id": self.id,
            "host_name": self.host,
            "repository": self.repo,
            "model": model,
            "attributes": self.base | attributes,
            "series_key": uuid.UUID(int=self.rng.getrandbits(128)).hex,
        }

    def metric(
        self,
        name: str,
        at: datetime,
        value: float,
        attributes: Attributes | None = None,
        *,
        model: str | None = None,
        kind: str | None = None,
    ) -> None:
        if at > self.usage.end:
            return
        row = self._row(f"claude_code.{name}", at, model, attributes or {})
        row |= {
            "start_time": at - timedelta(seconds=60),
            "unit": None,
            "value": value,
            "type": kind,
        }
        self.usage.metrics.append(row)

    def event(
        self, name: str, at: datetime, attributes: Attributes, model: str | None = None
    ) -> None:
        if at > self.usage.end:
            return
        tags: Attributes = {"model": model} if model else {}
        row = self._row(name, at, model, tags | attributes)
        self.usage.events.append(row | {"body": None})

    def request(
        self, at: datetime, model: str, context: int, fresh: int, agent: Attributes
    ) -> None:
        """One request: its event, and the cost and token points it adds to the totals."""
        rng = self.rng
        output = int(rng.lognormvariate(6.6, 0.8))
        plain = rng.randint(3, 60)
        read = max(context - fresh - plain, 0)
        output, plain, read, fresh = (
            count * self.stands_for for count in (output, plain, read, fresh)
        )
        p_in, p_out, p_read, p_write = PRICES[model]
        usd = (plain * p_in + output * p_out + read * p_read + fresh * p_write) / 1e6
        ttft = int(rng.lognormvariate(7.2 if model == OPUS else 6.6, 0.45))
        tags: Attributes = {"effort": self.effort} | agent
        if rng.random() < 0.16:
            tags["skill.name"] = rng.choice(SKILLS)
        if rng.random() < 0.14:
            tags["mcp_server.name"] = rng.choice(MCP)
        counts: Attributes = {
            "input_tokens": plain,
            "output_tokens": output,
            "cache_read_tokens": read,
            "cache_creation_tokens": fresh,
            "cache_creation_5m_tokens": fresh,
            "cache_creation_1h_tokens": 0,
            "context_window_size": CONTEXT_WINDOW,
            "cost_usd": round(usd, 6),
            "ttft_ms": ttft,
            "duration_ms": ttft + output * rng.randint(9, 16),
        }
        self.event("api_request", at, tags | counts, model)
        self.metric("cost.usage", at, usd, tags, model=model)
        self.usage.usd += usd
        kinds = {
            "input": plain,
            "output": output,
            "cacheRead": read,
            "cacheCreation": fresh,
        }
        for kind, count in kinds.items():
            self.metric("token.usage", at, count, tags, model=model, kind=kind)

    def tool(self, at: datetime) -> None:
        rng = self.rng
        name = pick(rng, {t: share for t, (share, _) in TOOLS.items()})
        accepted = rng.random() < 0.985
        self.event(
            "tool_decision",
            at,
            {
                "tool_name": name,
                "decision": "accept" if accepted else "reject",
                "source": "config" if rng.random() < 0.9 else "user_temporary",
            },
        )
        if accepted:
            ran = int(TOOLS[name][1] * rng.lognormvariate(0, 0.7))
            ok = "true" if rng.random() < 0.97 else "false"
            self.event(
                "tool_result",
                at,
                {"tool_name": name, "success": ok, "duration_ms": ran},
            )

    def hook(self, at: datetime) -> None:
        hook = pick(self.rng, {h: share for h, (share, _) in HOOKS.items()})
        self.event(
            "hook_execution_complete",
            at,
            {
                "hook_event": hook[0],
                "hook_name": hook[1],
                "num_hooks": 1,
                "num_success": 1,
                "num_blocking": 0,
                "num_non_blocking_error": 0,
                "num_cancelled": 0,
                "total_duration_ms": int(
                    HOOKS[hook][1] * self.rng.lognormvariate(0, 0.5)
                ),
            },
        )

    def subagent(self, at: datetime, agent: Subagent | None) -> Subagent | None:
        """The session's subagent, one request further on: a new one now and then, and None
        once it is done."""
        rng = self.rng
        if agent is None:
            if rng.random() >= 0.08:
                return None
            name = rng.choice(AGENTS)
            return Subagent(
                name,
                uuid.UUID(int=rng.getrandbits(128)).hex[:16],
                HAIKU if name == "Explore" else SONNET,
                at + timedelta(minutes=rng.randint(3, 14)),
            )
        if at >= agent.until:
            self.event(
                "subagent_completed",
                at,
                {
                    "agent_type": agent.name,
                    "agent_id": agent.id,
                    "duration_ms": rng.randint(45_000, 420_000),
                    "total_tokens": agent.context * 6,
                    "total_tool_uses": rng.randint(4, 40),
                },
                agent.model,
            )
            return None
        grown = rng.randint(2_000, 9_000)
        agent.context += grown
        tags: Attributes = {
            "query_source": f"agent:custom:{agent.name}",
            "agent.name": agent.name,
            "agent_id": agent.id,
        }
        self.request(at, agent.model, agent.context, grown, tags)
        return agent

    def work(self, at: datetime) -> None:
        """What goes on around a request: tools, hooks, prompts, lines and commits."""
        rng = self.rng
        for _ in range(rng.randint(1, 3)):
            self.tool(at + timedelta(seconds=rng.randint(1, 20)))
            self.hook(at + timedelta(seconds=rng.randint(1, 20)))
        if rng.random() < 0.12:
            self.event("user_prompt", at, {"prompt_length": rng.randint(20, 600)})
        if rng.random() < 0.3:
            added = rng.randint(3, 90) * self.stands_for
            removed = rng.randint(0, 40) * self.stands_for
            self.metric("lines_of_code.count", at, added, kind="added")
            self.metric("lines_of_code.count", at, removed, kind="removed")
        if rng.random() < 0.035 * self.stands_for:
            self.metric("commit.count", at, 1)

    def run(self, start: datetime, stop: datetime) -> None:
        """From `start` to `stop`: a request about once a minute, the context growing until it
        is compacted, and now and then a subagent beside it."""
        rng = self.rng
        self.metric("session.count", start, 1)
        for server in MCP:
            self.event(
                "mcp_server_connection",
                start,
                {
                    "status": "connected",
                    "transport_type": "stdio" if server == "postgres" else "http",
                    "duration_ms": rng.randint(120, 1400),
                },
            )
        at, context = start, rng.randint(28_000, 60_000)
        agent: Subagent | None = None
        main: Attributes = {"query_source": "repl_main_thread"}
        while at < stop:
            fresh = int(rng.lognormvariate(8.4, 0.8))
            context += fresh
            if context > COMPACT_AT:
                self.event(
                    "compaction",
                    at,
                    {
                        "trigger": "auto",
                        "success": "true",
                        "pre_tokens": context,
                        "post_tokens": 48_000,
                        "duration_ms": rng.randint(38_000, 90_000),
                    },
                )
                context = fresh = 48_000
            self.request(at, self.model, context, fresh, main)
            agent = self.subagent(at, agent)
            self.work(at)
            at += timedelta(seconds=rng.uniform(25, 95) * self.stands_for)


def spans(rng: random.Random, now: datetime) -> Iterator[tuple[datetime, datetime]]:
    """Each session's start and stop: weekdays full, weekends light, the late morning and the
    mid-afternoon busiest; and the ones still open now."""
    zone = ZoneInfo(settings.default_timezone)
    today = now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    for back in range(DAYS, -1, -1):
        day = today - timedelta(days=back)
        count = rng.randint(0, 2) if day.weekday() >= 5 else rng.randint(5, 9)
        for _ in range(count):
            hours = rng.choice(START_HOURS)
            start = day + timedelta(hours=hours, minutes=rng.randint(0, 40))
            stop = start + timedelta(minutes=rng.lognormvariate(4.2, 0.55))
            if stop < now - timedelta(minutes=20):
                yield start.astimezone(UTC), stop.astimezone(UTC)
    for minutes in OPEN_MINUTES:
        yield now - timedelta(minutes=minutes), now + AHEAD


async def main() -> None:
    now = datetime.now(UTC)
    usage = Usage(now + AHEAD)
    rng = random.Random(SEED)
    for start, stop in spans(rng, now):
        coarse = now - start > timedelta(days=FINE_DAYS)
        Session(rng, usage, COARSE if coarse else 1).run(start, stop)
    async with get_db_context() as db:
        for model, rows in (
            (ClaudeMetric, usage.metrics),
            (ClaudeEvent, usage.events),
        ):
            if await db.scalar(select(func.count()).select_from(model)):
                raise SystemExit(f"{model.__tablename__} is not empty: refusing")
            for i in range(0, len(rows), 1000):
                await db.execute(insert(model), rows[i : i + 1000])
    print(
        f"made up {len(usage.metrics):,} points and {len(usage.events):,} events:"
        f" ${usage.usd:,.0f} in {DAYS} days"
    )


if __name__ == "__main__":
    asyncio.run(main())
