"""docs/DESIGN.md §13, narrow screens, held on the stylesheet, the macros and the chart views.
`make screens` renders every page at a phone's, a narrow window's and a desktop's width and checks
them drawn; these hold the rules that make it pass, in the suite.

- The top bar: on a phone the page links take a row of their own, in one line; so do the tabs.
- On a phone the page is one document: Today's sections show all their rows, the page scrolls.
- Tiles fill whole rows: two to a row on a phone, three in a narrow window, the headline widening.
- Insights' tables share a row only with room for their names (34rem a column).
- A scrolling table pins its names at the left and never cuts them; a pair breaks at its dot.
- A heatmap keeps nine tenths of its drawn size and scrolls; a calendar opens on its latest weeks.
- A card's subtitle wraps under its title on a narrow screen instead of being cut.

Bite: take a rule out of its media block, put `truncate` back on the subtitle, drop the calendar
flag or the `heat-scroll` wrapper, or put a space back between a pair's halves, and the matching
test goes red.
"""

import re
from datetime import date
from pathlib import Path

from app.services.views.chart_view_service import ChartViewService, Day
from app.web.templates import templates

APP = Path(__file__).resolve().parents[1] / "app"
CSS = (APP / "static" / "css" / "input.css").read_text()
TEMPLATES = APP / "templates" / "web"


def _media(width: str) -> str:
    """Every rule inside `@media (max-width: <width>)` blocks, joined."""
    blocks = []
    for match in re.finditer(
        r"@media \(max-width: " + re.escape(width) + r"\) \{", CSS
    ):
        depth, i = 1, match.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(CSS[i], 0)
            i += 1
        blocks.append(CSS[match.end() : i - 1])
    return "\n".join(blocks)


PHONE = _media("30rem")
NARROW = _media("40rem")


def _rule(css: str, selector: str) -> str:
    match = re.search(r"(?:^|\n)\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match, f"no rule for {selector}"
    return match.group(1)


def test_on_a_phone_the_page_links_take_their_own_row_in_one_line() -> None:
    nav = _rule(PHONE, ".appnav")
    assert "order: 3" in nav
    assert "flex: 1 0 100%" in nav
    assert "flex-wrap: nowrap" in _rule(PHONE, ".appnav ul")
    assert "flex-wrap: wrap" in _rule(PHONE, ".appbar")
    assert "flex-wrap: nowrap" in _rule(PHONE, ".toggle.tabs ul")


def test_on_a_phone_the_page_is_one_scrolling_document() -> None:
    assert "height: auto" in _rule(PHONE, "html, body, .wrap")
    assert "overflow: visible" in _rule(PHONE, "#panel, .page")
    sections = _rule(PHONE, ".section.fit, .section.fill")
    assert "flex: none" in sections
    assert "overflow: visible" in sections


def test_tiles_go_three_to_a_row_narrow_and_two_on_a_phone() -> None:
    assert "repeat(3, minmax(0, 1fr))" in _rule(
        NARROW, ".cards, .cards:has(> :nth-child(7))"
    )
    assert "repeat(2, minmax(0, 1fr))" in _rule(
        PHONE, ".cards, .cards:has(> :nth-child(7))"
    )
    # The headline widens to fill what the last row would leave empty.
    assert ":first-child:nth-last-child(3n+2) { grid-column: span 2; }" in NARROW
    assert ":first-child:nth-last-child(2n+1) { grid-column: 1 / -1; }" in PHONE


def test_insights_tables_share_a_row_only_with_room_for_their_names() -> None:
    grid = _rule(CSS, ".insights-grid")
    width = re.search(r"minmax\(min\(100%, ([\d.]+)rem\)", grid)
    assert width and float(width.group(1)) >= 34


def test_a_scrolling_tables_names_are_pinned_and_never_cut() -> None:
    names = _rule(
        CSS,
        ".rows.token-rows .row > :first-child, .rows.breakdown-rows .row > :first-child",
    )
    assert "position: sticky" in names
    assert "left: 0" in names
    assert "text-overflow: clip" in names
    assert "white-space: normal" in names
    for table in (".rows.token-rows", ".rows.breakdown-rows"):
        assert "width: max-content" in _rule(CSS, table)


def test_a_pair_breaks_only_at_its_dot() -> None:
    page = (TEMPLATES / "pages" / "breakdowns.html").read_text()
    assert (
        '<span class="name-part">{{ r.value }}</span>{% if r.then is not none %}'
        '<span class="name-part dim">· {{ r.then }}</span>'
    ) in page
    assert "display: inline-block" in _rule(CSS, ".name-part")


def test_a_heatmap_scrolls_narrow_at_nine_tenths_of_its_size() -> None:
    assert "overflow-x: auto" in _rule(NARROW, ".heat-scroll")
    assert "min-width: calc(var(--w) * .9px)" in _rule(NARROW, ".heat-scroll svg")
    assert "flex-direction: row-reverse" in _rule(
        NARROW, ".heatmap.calendar .heat-scroll"
    )


def test_a_calendar_is_marked_and_drawn_to_open_on_its_latest_weeks() -> None:
    days = [Day(date(2026, 12, 1), 3.0, "Tue Dec 1", "/d/1")]
    calendar = ChartViewService.calendar(days, "usd")
    hours = ChartViewService.hour_grid({(0, 0): 1.0}, "usd")
    assert calendar.calendar is True
    assert hours.calendar is False
    out = templates.env.from_string(
        '{% from "macros/ui.html" import heatmap %}{{ heatmap(c) }}{{ heatmap(h) }}'
    ).render(c=calendar, h=hours)
    figures = re.findall(r'<figure class="([^"]*)">\s*<div class="heat-scroll">', out)
    assert figures == ["heatmap full calendar", "heatmap full"]


def test_a_card_subtitle_wraps_narrow_instead_of_being_cut() -> None:
    out = templates.env.from_string(
        '{% from "macros/cards.html" import section_card %}'
        '{% call(part) section_card("Size", "a long subtitle") %}{% endcall %}'
    ).render()
    subtitle = re.search(r'<span class="([^"]*)">a long subtitle</span>', out)
    assert subtitle
    classes = subtitle.group(1).split()
    assert "truncate" not in classes
    assert "sm:truncate" in classes
