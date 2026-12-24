"""Adversarial round 3 (LUXTOKENS-135): Today on a phone with live-shaped data.

docs/DESIGN.md §13: names are never cut. Rendered at 402 px, Today's request ticker cut a repo
("luxcapital-platform-services" to 47 px) and the tools table cut MCP tool names, while the
active list kept its names whole: only the active list had a phone rule. Every list now keeps
its names whole on a phone: a cell is never narrower than its text (no ellipsis), and the list
scrolls sideways inside its section.

Bite: scope the phone rule back to `.rows.active`, or restore the ellipsis, and these go red.
"""

import re
from pathlib import Path

CSS = (
    Path(__file__).resolve().parents[1] / "app" / "static" / "css" / "input.css"
).read_text()


def _phone() -> str:
    blocks = []
    for match in re.finditer(r"@media \(max-width: 30rem\) \{", CSS):
        depth, i = 1, match.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(CSS[i], 0)
            i += 1
        blocks.append(CSS[match.end() : i - 1])
    return "\n".join(blocks)


def _phone_rule(selector: str) -> str:
    for found, body in re.findall(r"([^{}]+)\{([^}]*)\}", _phone()):
        if selector in (
            part.strip() for part in found.strip().splitlines()[-1].split(",")
        ):
            return body
    raise AssertionError(f"no phone rule for {selector}")


def test_every_lists_cells_keep_their_text_whole_on_a_phone() -> None:
    cells = _phone_rule(".rows .row > span")
    assert "min-width: max-content" in cells
    assert "text-overflow: clip" in cells


def test_every_list_scrolls_sideways_inside_its_section_on_a_phone() -> None:
    assert "overflow-x: auto" in _phone_rule(".section > .rows")


def test_control_the_rule_is_the_phones_alone() -> None:
    # Outside the phone block a list's cells still give way to the window (Today fills it).
    base = re.search(r"\n\.rows \.row > span, \.bar-label \{([^}]*)\}", CSS)
    assert base and "min-width: 0" in base.group(1)
