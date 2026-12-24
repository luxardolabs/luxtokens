"""`make docs-shape`: the shape of real usage, for the docs' made-up usage (demo.py) to follow.

    psql -At < shape.sql | python3 scripts/screens/shape.py > scripts/screens/shape.json

Only totals over the four weeks leave here, each a proportion: no session, no day and no amount is in
them. A session's own blocks, whatever its names, amounts and week are swapped for, tell which others
ran beside it, and so when: demo.py draws every session of its own.
"""

import json
import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import TypedDict

BLOCKS_AN_HOUR = 4
HOURS_A_WEEK = 7 * 24
WEEKS = 4
# Projects and machines past these are counted in the last one.
REPOS, HOSTS = 7, 4
# A spread is given at these points of 20: its ends, one real day's or session's own, are left out.
POINTS = range(1, 20, 2)


class Shape(TypedDict):
    """What shape.json holds. Its weeks begin on a Saturday."""

    # Each hour of the week's part of the spend, in thousandths.
    hours: list[float]
    # Each repo's and host's part of the spend, the most spent on first, in hundredths.
    repos: list[int]
    hosts: list[int]
    # The subagents' part of the spend, in hundredths.
    subagents: int
    # How unevenly days spend, against the average day, and how many quarter hours sessions work.
    days: list[float]
    lengths: list[int]
    sessions_a_week: int


def spread(values: Sequence[float]) -> list[float]:
    """The values at POINTS of 20 along their order, each between its two nearest."""
    ordered = sorted(values)
    at = [(len(ordered) - 1) * point / 20 for point in POINTS]
    return [
        ordered[int(x)]
        + (x % 1) * (ordered[min(int(x) + 1, len(ordered) - 1)] - ordered[int(x)])
        for x in at
    ]


def shape(lines: Iterable[str]) -> Shape:
    """shape.sql's rows, summed."""
    hours = [0.0] * HOURS_A_WEEK
    repos, hosts = [0.0] * REPOS, [0.0] * HOSTS
    days = [0.0] * (7 * WEEKS)
    lengths: dict[int, set[int]] = defaultdict(set)
    by_agents = 0.0
    for line in lines:
        block, session, repo, host, main, subagents = line.strip().split("|")
        usd = float(main) + float(subagents)
        hour = int(block) // BLOCKS_AN_HOUR
        hours[hour % HOURS_A_WEEK] += usd
        days[hour // 24] += usd
        repos[min(int(repo), REPOS) - 1] += usd
        hosts[min(int(host), HOSTS) - 1] += usd
        lengths[int(session)].add(int(block))
        by_agents += float(subagents)
    # One quiet day is a week's own; more, and the span begins before the data or ends after it.
    if any(days[7 * week : 7 * week + 7].count(0) > 1 for week in range(WEEKS)):
        raise SystemExit(
            "REFUSING: a week of these four has no usage on two days or more"
        )
    total = sum(days)
    return {
        "hours": [round(1000 * usd / total, 1) for usd in hours],
        "repos": [round(100 * usd / total) for usd in repos],
        "hosts": [round(100 * usd / total) for usd in hosts],
        "subagents": round(100 * by_agents / total),
        "days": [round(usd * len(days) / total, 1) for usd in spread(days)],
        "lengths": [
            max(round(n), 1) for n in spread([len(x) for x in lengths.values()])
        ],
        "sessions_a_week": round(len(lengths) / WEEKS),
    }


if __name__ == "__main__":
    json.dump(shape(sys.stdin), sys.stdout, separators=(",", ":"))
    print()
