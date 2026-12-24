"""Every label of a page that ends its text in "…" (`long_mode: DOT`) and has no height of its own
is held to one line by its paint script (`one_line`, table_widgets.h). LVGL grows such a label to
fit its text, so without it a long name wraps onto a second line and pushes the page down. Read for
each page_<name>.yaml with a paint_<name>.yaml. Run with `make unit`, from firmware/d1001 (or pass
another directory of pages)."""

import re
import sys
from pathlib import Path

PAGES = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "common/d1001"


def held(paint, label):
    """`one_line` is called on the label, by its id or through the array that lists it."""
    names = [rf"id\({label}\)"]
    names += [rf"{array}\[\w+\]" for array in re.findall(rf"(\w+)\[\d*\] = \{{[^}}]*\bid\({label}\)", paint)]
    return any(re.search(rf"\bone_line\({name}\)", paint) for name in names)


seen, bad = 0, []
for page in sorted(PAGES.glob("page_*.yaml")):
    script = page.with_name(page.name.replace("page_", "paint_"))
    if not script.exists():
        continue
    paint = script.read_text(encoding="utf-8")
    for number, line in enumerate(page.read_text(encoding="utf-8").splitlines(), 1):
        label = re.search(r"- label: \{ id: (\w+),.*long_mode: DOT", line)
        if label is None or re.search(r"\bheight:", line):
            continue
        seen += 1
        if not held(paint, label[1]):
            bad.append(f"{page.name}:{number} {label[1]}")
for place in bad:
    print(f"FAIL {place}: a long text wraps onto a second line (one_line in its paint script)")
if not seen:
    print("FAIL no such label found: this test reads nothing")
if bad or not seen:
    sys.exit(1)
print(f"test_one_line_labels: ok ({seen} labels)")
