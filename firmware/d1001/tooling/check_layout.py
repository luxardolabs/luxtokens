"""Fail a usage page whose blocks are placed by coordinates written into the page (DESIGN.md, "Laid
out by flow"). A usage page is its top bar and one body: a box under the bar, laid out by FLEX or
GRID, whose blocks follow one another as their content sizes them. No widget whose parent is the
page or a FLEX or GRID box carries an x or a y. A box with no layout of its own is a paint area: the
page's paint script places what is inside it from the data (WHEN's grid, HOSTS' rows), so its
children may carry a starting x and y.

Reads the pages as ESPHome does: an `!include` block is read from its file with its vars
substituted, and `!lambda` is text.

Usage (the Makefile's layout-check): python tooling/check_layout.py common/d1001
"""

import re
import sys
from pathlib import Path

import yaml

# The pages the rotation shows (the Makefile's DOT_PAGES), by file.
USAGE_PAGES = [
    "page_header",
    "page_sessions",
    "page_requests",
    "page_today_a",
    "page_today_b",
    "page_breakdown",
    "page_hosts",
    "page_trends",
    "page_when",
    "page_days",
    "page_spark",
    "page_now",
    "page_month",
    "page_clock",
]
# Blocks laid over the page rather than in it: the top bar (the band every usage page shares), a
# table's detail panel (a modal, centred on the panel) and TRENDS' filter menu (a panel under its
# range row).
OVERLAYS = {"web_top.yaml", "web_detail.yaml", "web_filters.yaml"}

Props = dict[str, object]


class Include(dict[str, object]):
    pass


class Loader(yaml.SafeLoader):
    pass


def _include(loader: yaml.SafeLoader, node: yaml.Node) -> Include:
    if not isinstance(node, yaml.MappingNode):
        raise yaml.constructor.ConstructorError(None, None, "!include takes a mapping", node.start_mark)
    return Include(loader.construct_mapping(node, deep=True))


def _text(loader: yaml.SafeLoader, node: yaml.Node) -> str:
    if not isinstance(node, yaml.ScalarNode):
        raise yaml.constructor.ConstructorError(None, None, "!lambda takes text", node.start_mark)
    return str(loader.construct_scalar(node))


Loader.add_constructor("!include", _include)
Loader.add_constructor("!lambda", _text)


def load(path: Path, values: object = None) -> object:
    text = path.read_text()
    if isinstance(values, dict):
        for key, value in values.items():
            text = text.replace("${" + str(key) + "}", str(value))
    return yaml.load(text, Loader=Loader)


def expand(item: object, here: Path) -> list[tuple[str, Props]]:
    """A widgets-list entry as (kind, props) pairs, an include read from its file."""
    if isinstance(item, Include):
        name = str(item["file"])
        if name in OVERLAYS:
            return []
        block = load(here / name, item.get("vars"))
        entries = block if isinstance(block, list) else [block]
        out: list[tuple[str, Props]] = []
        for entry in entries:
            out.extend(expand(entry, here))
        return out
    if not isinstance(item, dict):
        return []
    if len(item) == 1:
        kind, props = next(iter(item.items()))
        if isinstance(props, dict):
            return [(str(kind), {str(k): v for k, v in props.items()})]
    # An include file whose body is one widget's props (web_card.yaml) is an obj.
    return [("obj", {str(k): v for k, v in item.items()})]


def has_layout(props: Props) -> bool:
    layout = props.get("layout")
    if isinstance(layout, str):
        # ESPHome's shorthand: "vertical", "horizontal" (FLEX), "2x3" (GRID).
        return layout.lower() != "none"
    return isinstance(layout, dict) and str(layout.get("type", "")).upper() in {"FLEX", "GRID"}


def walk(children: list[object], here: Path, parent: str, laid_out: bool, faults: list[str]) -> None:
    for item in children:
        for kind, props in expand(item, here):
            name = str(props.get("id", kind))
            if laid_out and ("x" in props or "y" in props):
                faults.append(f"{name} is placed at x/y in {parent}, which lays out by flow")
            inner = props.get("widgets")
            if isinstance(inner, list):
                walk(inner, here, name, has_layout(props), faults)


def check_page(path: Path) -> list[str]:
    page = load(path)
    if not isinstance(page, dict):
        return ["the page is not a widget"]
    here = path.parent
    widgets = page.get("widgets")
    children: list[object] = widgets if isinstance(widgets, list) else []
    faults: list[str] = []
    blocks = [block for item in children for block in expand(item, here)]
    if len(blocks) != 1 or not has_layout(blocks[0][1]):
        faults.append(f"{len(blocks)} blocks beside the top bar, not one body laid out by FLEX or GRID")
        walk(children, here, "the page", True, faults)
        return faults
    kind, body = blocks[0]
    inner = body.get("widgets")
    if isinstance(inner, list):
        walk(inner, here, str(body.get("id", kind)), True, faults)
    return faults


def main(folder: str) -> int:
    bad = 0
    for name in USAGE_PAGES:
        faults = check_page(Path(folder) / f"{name}.yaml")
        for fault in faults:
            print(f"{name}: {fault}")
        bad += bool(faults)
    if bad:
        print(f"{bad} usage page(s) place blocks by coordinates")
        return 1
    print(f"every usage page ({len(USAGE_PAGES)}) lays its blocks out by flow")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "common/d1001"))
