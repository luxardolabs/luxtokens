"""Canned rows of the usage reads, of the shape the store's reads answer (usage_crud): a page and
its board are driven from these through the reads' seam (FakeReader). What the store's SQL makes
of real rows is tested on the database (test_usage_core, test_usage_store_reads)."""

import json
from datetime import datetime, timedelta

from app.crud.usage_crud import Row
from app.services.core import usage_core_service as core
from tests.conftest import NOW, FakeReader


def _t(minutes_ago: int) -> datetime:
    return NOW - timedelta(minutes=minutes_ago)


def seed(reader: FakeReader) -> None:
    """A day of usage: 12.5 USD, two sessions (s1 live), tokens, lines, one ticker request (and
    one whose attributes are not JSON)."""
    reader.answer(core.Q_TOTAL, [{"_value": 12.5}])
    reader.answer(
        core.Q_SPARK,
        [
            {"_time": _t(10), "model": "claude-opus-5-5", "_value": 1.0},
            {"_time": _t(5), "model": "claude-opus-5-5", "_value": None},
            {"_time": _t(10), "_value": 0.5},  # model tag missing
        ],
    )
    reader.answer(
        core.Q_SHARE,
        [
            {"query_source": "subagent", "_value": 2.5},
            {"query_source": "main", "_value": 10.0},
        ],
    )
    reader.answer(
        core.Q_BREAKDOWN,
        [
            {"vcs.repository.name": "luxpm", "_value": 8.0},
            {"_value": 4.5},
        ],  # second: tag missing
    )
    reader.answer(
        core.Q_SESSION_COST,
        [
            {"session.id": "s1", "host.name": "host10.example.net", "_value": 1.0},
            {
                "session.id": "s1",
                "host.name": "host10.example.net",
                "vcs.repository.name": "luxpm",
                "_value": 2.0,
            },
            {"session.id": "s2", "host.name": "host11.example.net", "_value": 9.0},
        ],
    )
    reader.answer(core.Q_SESSION_SEEN, [{"session.id": "s1", "_time": _t(1)}])
    reader.answer(
        core.Q_TOKENS,
        [
            {"type": "cacheRead", "_value": 5_000_000.0},
            {"type": "output", "_value": 1200.0},
        ],
    )
    reader.answer(
        core.Q_ACTIVITY,
        [
            {
                "_measurement": "claude_code.lines_of_code.count",
                "type": "added",
                "_value": 340.0,
            },
            {
                "_measurement": "claude_code.lines_of_code.count",
                "type": "removed",
                "_value": 25.0,
            },
            {"_measurement": "claude_code.commit.count", "_value": 2.0},
        ],
    )
    reader.answer(
        core.Q_REQUESTS,
        [
            {
                "_time": _t(0),
                "host.name": "host10.example.net",
                "_value": json.dumps(
                    {
                        "model": "claude-opus-5-5",
                        "cost_usd": 0.06,
                        "output_tokens": 555,
                        "duration_ms": 6106,
                        "input_tokens": 2,
                        "cache_read_tokens": 140_000,
                        "cache_creation_tokens": 3000,
                    }
                ),
            },
            {"_time": _t(1), "_value": "not json"},
        ],
    )


def req(minutes_ago: int, sid: str, source: str, ctx: int, **extra: object) -> Row:
    """One api_request row of Q_CONTEXTS: an agent's request of `ctx` context tokens."""
    attrs = {
        "query_source": source,
        "input_tokens": 2,
        "cache_read_tokens": ctx - 12,
        "cache_creation_tokens": 10,
        **extra,
    }
    return {"_time": _t(minutes_ago), "session.id": sid, "_value": json.dumps(attrs)}
