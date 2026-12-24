"""`make docs-pictures`: a made-up team's Claude Code usage, so the pictures in the docs show no one's
real usage. Which hours of the week it spends in, and how unevenly, follow real weeks' totals
(shape.json, written by shape.py); every session, name, amount, request and tool run is made up. It
stores the usage up to now, says so, and stays, storing each later row as its time comes, so the
sessions are still live while the pictures are taken. Runs only in the throwaway stack (scripts/screens/run.sh), into its empty store.

    python demo.py <shape.json>
"""

import asyncio
import json
import random
import sys
import uuid
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import TypedDict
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
# The days a page draws request by request (each agent's context); before them one request stands
# for about COARSE, which leaves the days' totals as they would be with far fewer rows.
FINE_DAYS = 2
COARSE = 8
# How long after its start it still has rows to store.
AHEAD = timedelta(minutes=20)
EVERY = timedelta(seconds=5)
OPUS, SONNET, HAIKU = "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"
# Dollars per million tokens, near enough for a picture: input, output, cache read, cache write.
PRICES = {
    OPUS: (4.0, 20.0, 0.2, 5.0),
    SONNET: (2.0, 10.0, 0.1, 2.5),
    HAIKU: (0.1, 0.5, 0.01, 0.125),
}
# The main agent's models: Haiku runs as a subagent alone.
MAIN_MODELS = {OPUS: 76, SONNET: 24}
# In the order of the shape's shares: the most spent on first, and every smaller one in the last.
REPOS = (
    "web-shop",
    "api",
    "infra",
    "data-pipeline",
    "billing",
    "docs-site",
    "mobile-app",
)
HOSTS = ("studio", "laptop", "build-01", "homelab")
USERS = {"alex@example.com": 60, "sam@example.com": 40}
AGENTS = ("Explore", "code-reviewer", "test-runner", "general-purpose")
SKILL_USES = {"code-review": 45, "write-docs": 25, "release": 18, "db-migration": 12}
SKILLS = tuple(SKILL_USES)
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
BLOCK = timedelta(minutes=15)
BLOCKS_A_DAY = 96
# At most this many requests in a block: one agent at work, not a machine gun.
MOST_REQUESTS = 60
# What the made-up team spends in an ordinary week: enough to fill a page, in few enough rows to
# load in a minute or two; and the most in one session's block.
WEEK_USD = 1000.0
MOST_USD = 9.0
# The sessions still open, a repo each, by how long ago they began; and today's finished ones, each
# a repo and a host by number, and when it began and ended, in minutes ago.
OPEN_MINUTES = (205, 128, 74, 31)
FINISHED_TODAY = (
    (6, 0, 352, 214),
    (4, 1, 318, 251),
    (5, 1, 268, 242),
    (1, 0, 236, 141),
)
CONTEXT_WINDOW = 1_000_000
COMPACT_AT = 830_000


class Shape(TypedDict):
    """shape.json, as shape.py describes it: proportions alone."""

    hours: list[float]
    repos: list[int]
    hosts: list[int]
    subagents: int
    days: list[float]
    lengths: list[int]
    sessions_a_week: int


@dataclass
class Work:
    """One made-up session's blocks: when each starts, and what its main agent and its subagents
    spend in it, in dollars."""

    repo: str
    host: str
    blocks: list[tuple[datetime, float, float]]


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

    def __init__(self, rng: random.Random, usage: Usage, repo: str, host: str) -> None:
        self.rng = rng
        # How many requests the next one stands for: a coarse block sets it by its dollars.
        self.stands_for = 1.0
        self.usage = usage
        self.id = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        self.host = host
        self.repo = repo
        self.model = pick(rng, MAIN_MODELS)
        self.context = rng.randint(28_000, 60_000)
        # What its requests cost lately: how many of them a block's dollars buy.
        self.typical_usd = 0.08
        self.agent: Subagent | None = None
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
    ) -> float:
        """One request: its event, and the cost and token points it adds to the totals. Its cost."""
        rng = self.rng
        output = int(rng.lognormvariate(6.6, 0.8))
        plain = rng.randint(3, 60)
        read = max(context - fresh - plain, 0)
        output, plain, read, fresh = (
            round(count * self.stands_for) for count in (output, plain, read, fresh)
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
        # A point names its source more broadly than the request's event does.
        tags |= {"query_source": "subagent" if "agent_id" in agent else "main"}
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
        self.typical_usd = 0.9 * self.typical_usd + 0.1 * usd / self.stands_for
        return usd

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

    def subagent(self, at: datetime) -> float:
        """One request of the session's subagent, a new one when none is at work. Its cost."""
        rng = self.rng
        agent = self.agent
        if agent is not None and at >= agent.until:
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
            agent = None
        if agent is None:
            name = rng.choice(AGENTS)
            agent = Subagent(
                name,
                uuid.UUID(int=rng.getrandbits(128)).hex[:16],
                HAIKU if name == "Explore" else rng.choice((SONNET, SONNET, OPUS)),
                at + timedelta(minutes=rng.randint(3, 14)),
            )
        grown = rng.randint(2_000, 9_000)
        agent.context += grown
        self.agent = agent
        tags: Attributes = {
            "query_source": f"agent:custom:{agent.name}",
            "agent.name": agent.name,
            "agent_id": agent.id,
        }
        return self.request(at, agent.model, agent.context, grown, tags)

    def work(self, at: datetime) -> None:
        """What goes on around a request: tools, hooks, prompts, lines and commits."""
        rng = self.rng
        for _ in range(rng.randint(1, 3)):
            self.tool(at + timedelta(seconds=rng.randint(1, 20)))
            self.hook(at + timedelta(seconds=rng.randint(1, 20)))
        if rng.random() < 0.12:
            self.event("user_prompt", at, {"prompt_length": rng.randint(20, 600)})
        if rng.random() < 0.05:
            skill: Attributes = {
                "skill.name": pick(rng, SKILL_USES),
                "invocation_trigger": rng.choice(("user-slash", "claude-proactive")),
            }
            self.event("skill_activated", at, skill)
        if rng.random() < 0.3:
            added = round(rng.randint(3, 90) * self.stands_for)
            removed = round(rng.randint(0, 40) * self.stands_for)
            self.metric("lines_of_code.count", at, added, kind="added")
            self.metric("lines_of_code.count", at, removed, kind="removed")
        if rng.random() < 0.035 * self.stands_for:
            self.metric("commit.count", at, 1)

    def main(self, at: datetime) -> float:
        """One request of the main agent, its context growing until it is compacted. Its cost."""
        rng = self.rng
        fresh = int(rng.lognormvariate(8.4, 0.8))
        self.context += fresh
        if self.context > COMPACT_AT:
            self.event(
                "compaction",
                at,
                {
                    "trigger": "auto",
                    "success": "true",
                    "pre_tokens": self.context,
                    "post_tokens": 48_000,
                    "duration_ms": rng.randint(38_000, 90_000),
                },
            )
            self.context = fresh = 48_000
        source: Attributes = {"query_source": "repl_main_thread"}
        return self.request(at, self.model, self.context, fresh, source)

    def open(self, at: datetime) -> None:
        self.metric("session.count", at, 1)
        for server in MCP:
            self.event(
                "mcp_server_connection",
                at,
                {
                    "status": "connected",
                    "transport_type": "stdio" if server == "postgres" else "http",
                    "duration_ms": self.rng.randint(120, 1400),
                },
            )

    def block(
        self, start: datetime, main_usd: float, subagents_usd: float, coarse: int = 1
    ) -> None:
        """15 minutes of work: as many requests as its dollars buy, at uneven moments, or one for
        about every `coarse` of them."""
        rng = self.rng
        # Now and then the model is changed, so no repo's month is all one model by its one session.
        if rng.random() < 0.2:
            self.model = pick(rng, MAIN_MODELS)
        requests = (main_usd + subagents_usd) / self.typical_usd
        count = min(max(round(requests / coarse), 1), MOST_REQUESTS)
        self.stands_for = requests / count if coarse > 1 else 1
        for moment in sorted(rng.random() for _ in range(count)):
            at = start + BLOCK * moment
            # The one with more left to spend goes next, so the two run beside each other.
            if subagents_usd > main_usd:
                subagents_usd -= self.subagent(at)
            else:
                main_usd -= self.main(at)
            self.work(at)

    def run(self, start: datetime, stop: datetime) -> None:
        """From `start` to `stop`: a request about once a minute, and now and then a subagent's."""
        self.open(start)
        at = start
        while at < stop:
            self.main(at)
            if self.agent is not None or self.rng.random() < 0.08:
                self.subagent(at)
            self.work(at)
            at += timedelta(seconds=self.rng.uniform(25, 95))


def drawn(rng: random.Random, spread: Sequence[float]) -> float:
    """A value from anywhere along a spread's points."""
    at = rng.uniform(0, len(spread) - 1)
    low, high = spread[int(at)], spread[min(int(at) + 1, len(spread) - 1)]
    return low + (at % 1) * (high - low)


def works(rng: random.Random, now: datetime, shape: Shape) -> Iterator[Work]:
    """The sessions of the last DAYS days, week by week, older weeks spending less."""
    zone = ZoneInfo(settings.default_timezone)
    today = now.astimezone(zone).date()
    saturday = today - timedelta(days=(today.weekday() - 5) % 7)
    for back in range(DAYS // 7 + 1):
        first = saturday - timedelta(weeks=back)
        usd = WEEK_USD * (1 - 0.03 * back)
        for repo, host, blocks in made_up_week(rng, shape, usd):
            kept = [
                (start, main_usd, subagents_usd)
                for at, main_usd, subagents_usd in blocks
                if (start := _block_start(first, at, zone)) < now
            ]
            if kept:
                yield Work(REPOS[repo], HOSTS[host], kept)


def made_up_week(
    rng: random.Random, shape: Shape, usd: float
) -> list[tuple[int, int, list[tuple[int, float, float]]]]:
    """One week's sessions, each a repo and a host by number and its blocks: the block of the week,
    and what its main agent and its subagents spend. The people at work are there or away by the
    hour, the busier the hour the surer, and every session keeps to when they are there."""
    hours, days = shape["hours"], [drawn(rng, shape["days"]) for _ in range(7)]
    usual = sum(hours) / len(hours)
    there = [rng.random() < 2 * share / usual for share in hours]
    open_blocks = [at for at in range(BLOCKS_A_DAY * 7) if there[at // 4]]
    likely = [hours[at // 4] * days[at // BLOCKS_A_DAY] for at in open_blocks]
    sessions: list[list[int]] = []
    in_hour: dict[int, list[tuple[int, int, float]]] = defaultdict(list)
    for n in range(round(shape["sessions_a_week"] * rng.uniform(0.8, 1.2))):
        start = rng.choices(range(len(open_blocks)), likely)[0]
        length = round(drawn(rng, shape["lengths"]))
        worked = [at for at in open_blocks[start:] if rng.random() < 0.8][:length]
        sessions.append(worked)
        for at in worked:
            in_hour[at // 4].append((n, at, rng.lognormvariate(0, 0.6)))
    spent: dict[tuple[int, int], float] = {}
    for hour, at_work in in_hour.items():
        budget = usd * days[hour // 24] * hours[hour] / sum(hours)
        weights = sum(weight for _, _, weight in at_work)
        for n, at, weight in at_work:
            spent[n, at] = min(budget * weight / weights, MOST_USD)
    made = []
    part = shape["subagents"] / 100
    owed = [sum(spent.values()) * share / 100 for share in shape["repos"]]
    for n, worked in sorted(enumerate(sessions), key=lambda s: -len(s[1])):
        by_agents = rng.betavariate(2 * part, 2 * (1 - part))
        blocks = [
            (at, spent[n, at] * (1 - by_agents), spent[n, at] * by_agents)
            for at in worked
        ]
        # The repos furthest behind their share are the likeliest, so each has work every week.
        repo = rng.choices(range(len(owed)), [max(left, 0.1) for left in owed])[0]
        owed[repo] -= sum(spent[n, at] for at in worked)
        shares = [max(share, 1) for share in shape["hosts"]]
        host = rng.choices(range(len(shares)), shares)[0]
        made.append((repo, host, blocks))
    return made


def _block_start(first: date, at: int, zone: ZoneInfo) -> datetime:
    day, block = divmod(at, BLOCKS_A_DAY)
    return _local(first + timedelta(days=day), block, zone)


def _local(day: date, block: int, zone: ZoneInfo) -> datetime:
    midnight = datetime.combine(day, time(), zone)
    return (midnight + BLOCK * block).astimezone(UTC)


def usage_until(now: datetime, shape: Shape) -> Usage:
    """All of it: the weeks' sessions, today's, and the ones open while the pictures are taken."""
    rng = random.Random(SEED)
    usage = Usage(now + AHEAD)
    for work in works(rng, now, shape):
        start = work.blocks[0][0]
        session = Session(rng, usage, work.repo, work.host)
        session.open(start)
        for at, main_usd, subagents_usd in work.blocks:
            old = now - at > timedelta(days=FINE_DAYS) + BLOCK
            session.block(at, main_usd, subagents_usd, COARSE if old else 1)
    for repo, host, began, ended in FINISHED_TODAY:
        session = Session(rng, usage, REPOS[repo], HOSTS[host])
        session.run(now - timedelta(minutes=began), now - timedelta(minutes=ended))
    for i, minutes in enumerate(OPEN_MINUTES):
        session = Session(rng, usage, REPOS[i], HOSTS[i % 2])
        session.run(now - timedelta(minutes=minutes), now + AHEAD)
    return usage


def due(rows: list[Row], after: datetime | None, until: datetime) -> list[Row]:
    """The rows whose time is past `after` (all the earlier ones, without it) and not past `until`."""
    return [
        row
        for row in rows
        if isinstance(at := row["time"], datetime)
        and at <= until
        and (after is None or at > after)
    ]


async def store(usage: Usage, after: datetime | None, until: datetime) -> None:
    async with get_db_context() as db:
        for model, made in ((ClaudeMetric, usage.metrics), (ClaudeEvent, usage.events)):
            if after is None and await db.scalar(
                select(func.count()).select_from(model)
            ):
                raise SystemExit(f"{model.__tablename__} is not empty: refusing")
            rows = due(made, after, until)
            for i in range(0, len(rows), 1000):
                await db.execute(insert(model), rows[i : i + 1000])


def now() -> datetime:
    return datetime.now(UTC)


async def main(shape: Shape) -> None:
    stored = now()
    usage = usage_until(stored, shape)
    await store(usage, None, stored)
    print(
        f"made up {len(usage.metrics):,} points and {len(usage.events):,} events:"
        f" ${usage.usd:,.0f} in {DAYS} days",
        flush=True,
    )
    while stored < usage.end:
        until = now()
        await store(usage, stored, until)
        stored = until
        await asyncio.sleep(EVERY.total_seconds())


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as file:
        asyncio.run(main(json.load(file)))
