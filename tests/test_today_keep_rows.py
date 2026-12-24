"""Today's "active now" keeps its first two agent rows in view however tight the window
(docs/DESIGN.md §13): the `section` macro marks it `data-keep-rows`, and whole-rows.js gives the
section that floor before it cuts any list to whole rows. `make screens` checks it rendered.

Bite: drop `keep_rows=2` from "active now", have the macro forget `data-keep-rows`, or take the
`keepRows()` call out of `wholeRows()` (or move it after the cutting loop), and a test goes red.
"""

import re
from pathlib import Path

from app.web.templates import templates

APP = Path(__file__).resolve().parents[1] / "app"
PANEL = (APP / "templates" / "web" / "partials" / "panel.html").read_text()
WHOLE_ROWS = (APP / "static" / "js" / "whole-rows.js").read_text()
SCREENS = (APP.parent / "scripts" / "screens" / "screens.js").read_text()


def _section(**kwargs: object) -> str:
    args = ", ".join(f"{k}={v!r}" for k, v in kwargs.items())
    source = (
        '{% from "macros/ui.html" import section %}'
        f'{{% call section("active now", {args}) %}}<ul class="rows"></ul>{{% endcall %}}'
    )
    return templates.env.from_string(source).render()


def test_a_section_that_keeps_rows_says_how_many() -> None:
    out = _section(size="fit", keep_rows=2)
    assert 'data-keep-rows="2"' in out


def test_a_section_keeps_no_rows_unless_asked() -> None:
    assert "data-keep-rows" not in _section(size="fit")


def test_active_now_keeps_two_rows() -> None:
    call = re.search(r'section\("active now"[^)]*\)', PANEL)
    assert call, "panel.html draws no active now section"
    assert re.search(r"keep_rows=2\b", call.group(0))


def test_whole_rows_sets_the_floor_before_it_cuts() -> None:
    body = re.search(r"function wholeRows\(\) \{(.*?)\n\}", WHOLE_ROWS, re.S)
    assert body, "whole-rows.js has no wholeRows()"
    first = body.group(1).strip().splitlines()[0].strip()
    assert first == "keepRows();"
    assert re.search(r"function keepRows\(\)", WHOLE_ROWS)
    assert "data-keep-rows" in WHOLE_ROWS


def test_screens_fails_a_page_that_shows_fewer_kept_rows() -> None:
    assert ".section[data-keep-rows]" in SCREENS
    assert (
        "out.crowded.push"
        in SCREENS.split(".section[data-keep-rows]", 1)[1].split("\n  }\n", 1)[0]
    )
