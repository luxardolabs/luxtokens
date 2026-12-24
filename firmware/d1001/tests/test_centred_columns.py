"""Every column that centres its children across (`flex_align_cross: CENTER`) also centres them as a
block (`flex_align_track: CENTER`). LVGL makes the block as wide as its widest child and, without
the second, stands it at the column's left edge, so the children are centred on each other and not
in the column. Run with `make unit`, from firmware/d1001 (or pass another directory of pages)."""

import re
import sys
from pathlib import Path

PAGES = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "common"


def layouts(text):
    """Each `layout:` block of a page: its line number and its lines, comments dropped."""
    lines = [line.split(" #", 1)[0].rstrip() for line in text.splitlines()]
    for number, line in enumerate(lines, 1):
        if not re.match(r"\s*(- )?layout:", line):
            continue
        indent, block = len(line) - len(line.lstrip()), [line]
        for inner in lines[number:]:
            if inner.strip() and len(inner) - len(inner.lstrip()) <= indent:
                break
            block.append(inner)
        yield number, "\n".join(block)


def centred(block, key):
    return re.search(rf"\b{key}:\s*CENTER\b", block) is not None


seen, bad = 0, []
for page in sorted(PAGES.rglob("*.yaml")):
    for number, block in layouts(page.read_text(encoding="utf-8")):
        if re.search(r"\bflex_flow:\s*COLUMN", block) and centred(block, "flex_align_cross"):
            seen += 1
            if not centred(block, "flex_align_track"):
                bad.append(f"{page.name}:{number}")
for place in bad:
    print(f"FAIL {place}: a centred column whose block stands at its left edge (flex_align_track: CENTER)")
if not seen:
    print("FAIL no centred column found: this test reads nothing")
if bad or not seen:
    sys.exit(1)
print(f"test_centred_columns: ok ({seen} columns)")
