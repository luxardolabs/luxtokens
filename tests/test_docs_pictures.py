"""`make docs-pictures` (scripts/screens/): what it leans on in the app is where it expects it, it
draws every theme pack, and its usage names no one's real account."""

import random
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scripts.screens import demo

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


def test_the_made_up_usage_is_live_now_and_names_no_real_account() -> None:
    now = datetime(2026, 12, 24, 22, 0, tzinfo=UTC)
    rng = random.Random(demo.SEED)
    usage = demo.Usage(now + demo.AHEAD)
    start, stop = list(demo.spans(rng, now))[-1]
    demo.Session(rng, usage, 1).run(start, stop)
    rows = [*usage.metrics, *usage.events]
    times = [at for r in rows if isinstance(at := r["time"], datetime)]
    assert len(times) == len(rows) > 50
    assert max(times) <= now + demo.AHEAD
    assert any(now - timedelta(minutes=5) < at <= now for at in times)
    assert all(user.endswith("@example.com") for user in demo.USERS)
    assert {r["repository"] for r in rows} <= set(demo.REPOS)
