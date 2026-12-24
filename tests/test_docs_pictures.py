"""`make docs-pictures` (scripts/screens/): what it leans on in the app is where it expects it, it
draws every theme pack, and its usage names no one's real account."""

import asyncio
import itertools
import json
import random
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.core.config import settings
from scripts.screens import demo, shape

ROOT = Path(__file__).resolve().parents[1]
SCREENS = ROOT / "scripts" / "screens"


def _packs(text: str, opening: str) -> list[str]:
    listed = text.split(opening, 1)[1].split("]", 1)[0]
    return re.findall(r'"([a-z]+)"', listed)


def test_the_pictures_find_the_first_day_of_data_to_move() -> None:
    """run.sh moves DATA_FLOOR back a year for its own run, by this line's spelling."""
    pattern = re.search(r"sed 's/\^(.+?)/", (SCREENS / "run.sh").read_text())
    assert pattern is not None
    module = (ROOT / "app/services/core/usage_core_service.py").read_text()
    assert f"\n{pattern.group(1)}" in module


def test_the_pictures_draw_every_theme_pack() -> None:
    offered = _packs((ROOT / "app/static/js/display.js").read_text(), "theme: [")
    drawn = _packs((SCREENS / "pictures.js").read_text(), "const PACKS = [")
    assert drawn == offered
    # The sheets of every pack (docs_images.sh), and the display's pictures they are made of.
    for script, opening in (
        ("docs_images.sh", 'packs="'),
        ("display_pictures.sh", "for pack in "),
    ):
        listed = (SCREENS / script).read_text().split(opening, 1)[1]
        assert re.split(r'[";]', listed, maxsplit=1)[0].split() == offered, script


NOW = datetime(2026, 12, 24, 22, 0, tzinfo=UTC)


def _shape() -> demo.Shape:
    made: demo.Shape = json.loads((SCREENS / "shape.json").read_text())
    return made


def _times(rows: list[demo.Row]) -> list[datetime]:
    times = [at for r in rows if isinstance(at := r["time"], datetime)]
    assert len(times) == len(rows)
    return times


def test_an_open_session_is_live_now_and_names_no_real_account() -> None:
    usage = demo.Usage(NOW + demo.AHEAD)
    session = demo.Session(random.Random(1), usage, demo.REPOS[0], demo.HOSTS[0])
    session.run(NOW - timedelta(minutes=30), NOW + demo.AHEAD)
    rows = [*usage.metrics, *usage.events]
    times = _times(rows)
    assert len(rows) > 50
    assert max(times) <= NOW + demo.AHEAD
    assert any(NOW - timedelta(minutes=5) < at <= NOW for at in times)
    assert all(user.endswith("@example.com") for user in demo.USERS)
    assert {(r["repository"], r["host_name"]) for r in rows} == {
        (demo.REPOS[0], demo.HOSTS[0])
    }


def test_usage_is_stored_as_its_time_comes_and_never_ahead_of_it() -> None:
    """Today reads up to now and the history to the day's end: a row ahead of now would part them."""
    usage = demo.Usage(NOW + demo.AHEAD)
    session = demo.Session(random.Random(5), usage, demo.REPOS[0], demo.HOSTS[0])
    session.run(NOW - timedelta(minutes=30), NOW + demo.AHEAD)
    later = NOW + timedelta(minutes=3)
    first = demo.due(usage.events, None, NOW)
    second = demo.due(usage.events, NOW, later)
    assert first and second
    assert max(_times(first)) <= NOW < min(_times(second))
    assert max(_times(second)) <= later
    assert len(first) + len(second) == len(demo.due(usage.events, None, later))


def test_the_run_stores_each_row_once_and_none_before_its_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [NOW]
    spans: list[tuple[datetime | None, datetime]] = []

    async def store(_: demo.Usage, after: datetime | None, until: datetime) -> None:
        assert until <= clock[0]
        spans.append((after, until))

    async def sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)

    monkeypatch.setattr(demo, "now", lambda: clock[0])
    monkeypatch.setattr(demo, "store", store)
    monkeypatch.setattr(demo.asyncio, "sleep", sleep)
    monkeypatch.setattr(
        demo, "usage_until", lambda at, _: demo.Usage(at + timedelta(minutes=2))
    )
    asyncio.run(demo.main(_shape()))
    assert spans[0] == (None, NOW)
    assert len(spans) > 20
    assert all(b[0] == a[1] for a, b in itertools.pairwise(spans))
    assert spans[-1][1] >= NOW + timedelta(minutes=2)


def test_today_has_every_repo_and_no_long_gap_before_now() -> None:
    usage = demo.usage_until(NOW, _shape())
    recent = [r for r in usage.events if NOW - timedelta(hours=5) < _at(r) <= NOW]
    assert {r["repository"] for r in recent} == set(demo.REPOS)
    times = sorted(_at(r) for r in recent)
    assert max(b - a for a, b in itertools.pairwise(times)) < timedelta(minutes=15)


def _at(row: demo.Row) -> datetime:
    at = row["time"]
    assert isinstance(at, datetime)
    return at


def test_haiku_works_as_a_subagent_alone() -> None:
    """At its price a session's whole spend would be billions of its tokens in one repo."""
    models = {
        demo.Session(random.Random(i), demo.Usage(NOW), "api", "studio").model
        for i in range(300)
    }
    assert models == {demo.OPUS, demo.SONNET}


def test_no_repos_model_jumps_out_of_all_proportion_between_periods() -> None:
    """Breakdowns shows each repo's change per model over 30 days: figures a reader believes."""
    usage = demo.usage_until(NOW, _shape())
    spent: dict[tuple[str, str, int], float] = {}
    for row in usage.metrics:
        at, usd = row["time"], row["value"]
        if row["name"] != "claude_code.cost.usage":
            continue
        assert isinstance(at, datetime) and isinstance(usd, float)
        key = (str(row["repository"]), str(row["model"]), max((NOW - at).days, 0) // 30)
        spent[key] = spent.get(key, 0.0) + usd
    now = {k[:2]: usd for k, usd in spent.items() if k[2] == 0 and usd > 20}
    grown = {k: usd / spent.get((*k, 1), 0.01) for k, usd in now.items()}
    assert len(grown) > 8
    assert max(grown.values()) < 6, grown


def test_spend_names_its_source_as_claude_code_does_and_skills_are_used() -> None:
    usage = demo.Usage(NOW)
    session = demo.Session(random.Random(4), usage, demo.REPOS[0], demo.HOSTS[0])
    session.run(NOW - timedelta(hours=4), NOW)
    points = [r["attributes"] for r in usage.metrics if "usage" in str(r["name"])]
    sources = {a["query_source"] for a in points if isinstance(a, dict)}
    assert sources == {"main", "subagent"}
    assert "skill_activated" in {r["name"] for r in usage.events}


def test_a_block_spends_about_its_dollars_within_its_quarter_hour() -> None:
    usage = demo.Usage(NOW)
    session = demo.Session(random.Random(2), usage, demo.REPOS[0], demo.HOSTS[0])
    start = NOW - timedelta(hours=3)
    for i in range(8):
        session.block(start + demo.BLOCK * i, 2.0, 1.0)
    assert 16 < usage.usd < 32
    costs = [r for r in usage.metrics if r["name"] == "claude_code.cost.usage"]
    assert all(start <= at < start + demo.BLOCK * 8 for at in _times(costs))


def test_the_weeks_spend_by_the_shapes_hours_and_reach_back_past_the_month_before() -> (
    None
):
    zone = ZoneInfo(settings.default_timezone)
    works = list(demo.works(random.Random(demo.SEED), NOW, _shape()))
    blocks = [block for work in works for block in work.blocks]
    assert max(at for at, _, _ in blocks) < NOW
    assert min(at for at, _, _ in blocks) < NOW - timedelta(days=100)
    spent = [0.0] * 168
    for at, main_usd, subagents_usd in blocks:
        local = at.astimezone(zone)
        spent[(local.weekday() + 2) % 7 * 24 + local.hour] += main_usd + subagents_usd
    hours = _shape()["hours"]
    busy = sorted(range(168), key=lambda hour: hours[hour])
    assert sum(spent[h] for h in busy[-56:]) > 5 * sum(spent[h] for h in busy[:56])
    assert all(spent[hour] == 0 for hour in range(168) if hours[hour] == 0)


def test_the_older_weeks_spend_what_the_shape_says_too() -> None:
    """A coarse session's few requests stand for more, and add up to its blocks' dollars."""
    usage = demo.Usage(NOW)
    session = demo.Session(random.Random(3), usage, demo.REPOS[0], demo.HOSTS[0])
    for i in range(200):
        session.block(NOW - timedelta(days=9) + demo.BLOCK * i, 0.2, 0.1, demo.COARSE)
    assert 45 < usage.usd < 75


def test_no_agent_of_the_last_day_holds_more_than_its_window() -> None:
    """A session days old is drawn request by request in its last hours, as a new one is."""
    usage = demo.usage_until(NOW, _shape())
    held = [
        sum(
            n
            for k in ("input_tokens", "cache_read_tokens", "cache_creation_tokens")
            if isinstance(n := a[k], int)
        )
        for r in usage.events
        if r["name"] == "api_request"
        and isinstance(at := r["time"], datetime)
        and at > NOW - timedelta(days=demo.FINE_DAYS)
        and isinstance(a := r["attributes"], dict)
    ]
    assert len(held) > 500
    assert max(held) < demo.CONTEXT_WINDOW


def test_the_shape_holds_proportions_alone() -> None:
    """No session, day, name or amount: what is there is this many shares and spreads."""
    made = _shape()
    assert {k: len(v) if isinstance(v, list) else 1 for k, v in made.items()} == {
        "hours": 168,
        "repos": len(demo.REPOS),
        "hosts": len(demo.HOSTS),
        "subagents": 1,
        "days": len(shape.POINTS),
        "lengths": len(shape.POINTS),
        "sessions_a_week": 1,
    }
    assert abs(sum(made["hours"]) - 1000) < 10
    for spread in (made["days"], made["lengths"]):
        assert spread == sorted(spread)


def _lines(rng: random.Random, usd: float) -> list[str]:
    return [
        f"{at}|{at // 40}|{at % 9 + 1}|1|{usd * rng.uniform(0.5, 1.5)}|{usd / 4}"
        for at in range(0, 2688, 3)
    ]


def test_a_shape_gives_away_no_amount_and_not_which_week_or_session_spent_it() -> None:
    lines = _lines(random.Random(1), 10.0)
    made = shape.shape(lines)
    assert made == shape.shape(_lines(random.Random(1), 70.0))
    # The four weeks in another order, and so every session in another week, are the same shape.
    moved = []
    for line in lines:
        block, rest = line.split("|", 1)
        moved.append(f"{(int(block) + 2 * 672) % 2688}|{rest}")
    assert shape.shape(moved) == made


def test_a_shape_of_no_usage_is_refused() -> None:
    """Four weeks partly before the data, or past now, would empty the committed shape."""
    begun = [f"{at}|1|1|1|10.0|0" for at in range(600, 2688)]
    for lines in ([], [f"{at}|1|1|1|10.0|0" for at in range(672)], begun):
        with pytest.raises(SystemExit, match="no usage"):
            shape.shape(lines)
