"""Templates, view services and page scripts draw colour from docs/DESIGN.md's palette only
(luxcapital's tests/unit/test_palette.py, on luxtokens' packs): one neutral family (§1), and the
meanings brand, emerald, amber and red (§3). Tailwind's slate, gray, zinc and stone are a second
neutral; green, yellow and blue sit beside emerald, amber and the accent and read as a second,
slightly different success, warning and brand. Every pack maps only the names it means.

Bite: put `text-slate-400` back on a page, or `bg-green-500` in a macro, and
`test_no_off_palette_colour` goes red naming the file and line.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "app"
SOURCES = [
    *sorted((ROOT / "templates").rglob("*.html")),
    *sorted((ROOT / "services" / "views").glob("*.py")),
    *sorted(p for p in (ROOT / "static" / "js").glob("*.js")),
]
OFF_PALETTE = re.compile(
    r"\b(?:text|bg|border|ring|from|via|to|fill|stroke|divide|placeholder|shadow|outline)"
    r"-(?:slate|gray|zinc|stone|green|yellow|blue)-\d+"
)


def test_no_off_palette_colour() -> None:
    assert SOURCES
    found = [
        f"{path.relative_to(ROOT)}:{number}: {match.group(0)}"
        for path in SOURCES
        for number, line in enumerate(path.read_text().splitlines(), 1)
        for match in OFF_PALETTE.finditer(line)
    ]
    assert found == []


def test_the_stylesheet_applies_no_second_neutral() -> None:
    """input.css's @apply lists are classes too."""
    css = (ROOT / "static" / "css" / "input.css").read_text()
    assert re.findall(r"@apply[^;]*\b(?:slate|gray|zinc|stone)-\d+", css) == []
