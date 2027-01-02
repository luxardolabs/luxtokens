"""An upgrade refused part way keeps every row, and the documented rerun ends at head;
the browser smoke's toggle journey clicks a choice that is off; a hostile label
stays inside its heatmap link's name."""

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.trends_schema import HeatCell, Heatmap
from app.web.templates import templates
from tests.conftest import FakeReader, signed_in_client
from tests.markup import elements
from tests.test_adversarial_a4_entry import CHILD

ROOT = Path(__file__).resolve().parent.parent
TOKYO = "Asia/Tokyo"
CHICAGO = "America/Chicago"
BEFORE_ZONE = "018_event_daily_group_indexes"
HEAD = ScriptDirectory(str(ROOT / "alembic")).get_current_head()


class Chain:
    """`alembic` as a deploy runs it, a process of its own, and the store's rows beside it."""

    def __init__(self, child: Path) -> None:
        self.child = child

    def run(self, *args: str, zone: str = CHICAGO) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, *args],
            capture_output=True,
            text=True,
            timeout=400,
            check=False,
            cwd=ROOT,
            env={**os.environ, "ENVIRONMENT": "dev", "DEFAULT_TIMEZONE": zone},
        )

    def alembic(self, *args: str, zone: str = CHICAGO) -> tuple[int, str]:
        done = self.run("-m", "alembic", *args, zone=zone)
        return done.returncode, done.stderr[-1500:]

    def must(self, *args: str, zone: str = CHICAGO) -> None:
        code, said = self.alembic(*args, zone=zone)
        assert code == 0, (args, zone, said)

    def down(self, revision: str) -> None:
        """Down to `revision`, for set-up: tried again when TimescaleDB's own job for the rollup holds
        the view the downgrade drops ("tuple concurrently updated")."""
        for _ in range(5):
            code, said = self.alembic("downgrade", revision)
            if code == 0:
                return
            time.sleep(2)
        raise AssertionError(said)

    def stands_at(self) -> str:
        done = self.run("-m", "alembic", "current")
        assert done.returncode == 0, done.stderr[-1500:]
        return done.stdout.split()[0] if done.stdout.split() else ""

    def store(self, *args: str) -> Any:
        done = self.run(str(self.child), *args)
        assert done.returncode == 0, done.stderr[-1500:]
        return json.loads(done.stdout)


@pytest.fixture
def chain(real_commits: None, tmp_path: Path) -> Iterator[Chain]:
    child = tmp_path / "child.py"
    child.write_text(CHILD)
    made = Chain(child)
    yield made
    try:
        made.down("base")
    finally:
        made.must("upgrade", "head")


def test_a_refused_zone_leaves_the_rows_and_the_documented_rerun_ends_at_head(
    chain: Chain,
) -> None:
    chain.down(BEFORE_ZONE)
    chain.store("put", "29", "0")
    chain.store("refresh", "40")
    before, rolled = chain.store("facts"), chain.store("rollup")
    code, said = chain.alembic("upgrade", "head", zone=TOKYO)
    assert code != 0 and "can no longer" in said
    assert chain.stands_at() != HEAD
    assert chain.store("facts") == before
    assert chain.store("rollup") == rolled
    chain.must("upgrade", "head", zone=CHICAGO)
    assert chain.stands_at() == HEAD
    assert chain.store("rollup") == rolled


# ── the browser smoke's toggle journey ───────────────────────────────────────────────────────────


@pytest.fixture
async def today(db: AsyncSession, reader: FakeReader) -> str:
    async with signed_in_client(db) as client:
        page: httpx.Response = await client.get("/")
    assert page.status_code == 200
    return page.text


def _journeys_button() -> str:
    source = (ROOT / "tests/browser/journeys.py").read_text()
    journey = source.split("def test_a_toggle_swaps_the_panel_in_place")[1]
    found = re.search(r'locator\("#by-([^"]+)"\)', journey)
    assert found is not None
    return found.group(1)


def test_the_toggle_journey_clicks_a_choice_that_is_not_already_on(today: str) -> None:
    """The journey's proof of a swap is the clicked button wearing `on`: one that wears it when
    the page opens proves nothing, with htmx broken or absent too."""
    buttons = elements(today, "button", id=f"by-{_journeys_button()}")
    assert len(buttons) == 1
    assert "on" not in buttons[0].classes


def test_control_the_choice_the_page_opens_with_is_on(today: str) -> None:
    assert "on" in elements(today, "button", id="by-repo")[0].classes


# ── the heatmap's names ──────────────────────────────────────────────────────────────────────────


def test_a_hostile_label_stays_inside_the_links_name() -> None:
    hostile = "\"><script>x</script>' onfocus=1"
    cell = HeatCell(
        x=0, y=0, size=1, level=1, label=hostile, value=1.0, url="/?a=" + hostile
    )
    drawn = Heatmap(
        width=1,
        height=1,
        unit="usd",
        cells=[cell],
        row_labels=[],
        col_labels=[],
        levels=[],
        empty=False,
    )
    html = str(templates.env.get_template("macros/ui.html").module.heatmap(drawn))
    assert elements(html, "script") == []
    link = elements(html, "a")[0]
    assert set(link.attrs) == {"href", "aria-label"}
    assert link.attrs["aria-label"].startswith(hostile)
