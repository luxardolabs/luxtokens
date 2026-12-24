"""A long admin page scrolls: `.page` is a flex column that scrolls, and a flex item shrinks by
default, so without a rule keeping each block's height a card whose content clips (`overflow:
hidden`) is squeezed to fit the window and nothing is left to scroll. The rule is read from the
stylesheet the image compiles."""

import re
from pathlib import Path

CSS = Path("app/static/css/input.css").read_text()


def rule(selector: str) -> str:
    match = re.search(rf"(?m)^{re.escape(selector)}\s*\{{([^}}]*)\}}", CSS)
    assert match is not None, selector
    return match.group(1)


def test_the_page_column_scrolls() -> None:
    page = rule(".page")
    assert "overflow-y: auto" in page
    assert "flex-direction: column" in page


def test_each_block_of_the_page_keeps_its_height() -> None:
    assert "flex-shrink: 0" in rule(".page > *")
